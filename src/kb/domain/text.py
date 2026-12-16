"""Text handling with no I/O: label normalization, content hashes and Markdown chunking."""

import hashlib
import re
import unicodedata
from dataclasses import dataclass

_WHITESPACE = re.compile(r"\s+")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def normalize_label(label: str) -> str:
    """Comparable form of a name: no accents, case-folded, single spaces ("Łódź  SA" -> "lodz sa")."""
    decomposed = unicodedata.normalize("NFKD", label.replace("ł", "l").replace("Ł", "L"))
    without_marks = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _WHITESPACE.sub(" ", without_marks).strip().casefold()


# Function words that would match almost every chunk (full-text search in PostgreSQL has no IDF).
STOPWORDS = frozenset(
    normalize_label(word)
    for word in [
        "a",
        "aby",
        "albo",
        "ale",
        "ani",
        "bo",
        "by",
        "być",
        "był",
        "była",
        "było",
        "co",
        "czy",
        "dla",
        "do",
        "gdzie",
        "i",
        "ich",
        "ile",
        "im",
        "jak",
        "jaka",
        "jaki",
        "jakie",
        "jakich",
        "jest",
        "ją",
        "je",
        "jego",
        "jej",
        "już",
        "ku",
        "lub",
        "ma",
        "mają",
        "mi",
        "może",
        "na",
        "nad",
        "nie",
        "niż",
        "o",
        "od",
        "oraz",
        "po",
        "pod",
        "przez",
        "przy",
        "się",
        "są",
        "ta",
        "tak",
        "te",
        "tego",
        "tej",
        "ten",
        "to",
        "tu",
        "w",
        "we",
        "z",
        "za",
        "ze",
        "że",
        "który",
        "która",
        "które",
        "których",
        "kto",
        "czym",
        "czego",
        "the",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
    ]
)


def search_terms(query: str) -> list[str]:
    """Content words of a question, in order and without duplicates ("Jak długa jest gwarancja?" ->
    ["długa", "gwarancja"])."""
    words = re.findall(r"\w+", query.casefold())
    return list(dict.fromkeys(w for w in words if len(w) > 1 and normalize_label(w) not in STOPWORDS))


def phrase_key(text: str) -> str:
    """Normalized words padded with spaces, for whole-phrase containment: phrase_key("pompa ciepła") is in
    phrase_key("Czy pompa ciepła działa?"), while "pompa" is not in "pompaciepla"."""
    return f" {' '.join(re.findall(r'\w+', normalize_label(text)))} "


def content_hash(text: str) -> str:
    """Stable hash of normalized text: unchanged content is never re-embedded or re-extracted."""
    canonical = _WHITESPACE.sub(" ", text).strip()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class TextChunk:
    ordinal: int
    heading: str
    content: str
    content_hash: str


def chunk_markdown(text: str, max_chars: int, overlap_chars: int) -> list[TextChunk]:
    """Split Markdown at headings, then at paragraph boundaries up to `max_chars`.

    Each chunk keeps the heading path it belongs to ("Produkty > Hamulce"), so a hit can be shown in context
    and the heading words count in full-text search. Paragraphs longer than `max_chars` are cut with
    `overlap_chars` of overlap so a sentence at the cut is not lost.
    """
    if max_chars <= 0 or not 0 <= overlap_chars < max_chars:
        raise ValueError("chunking needs max_chars > 0 and 0 <= overlap_chars < max_chars")

    sections: list[tuple[str, list[str]]] = [("", [])]
    path: list[str] = []
    for line in text.splitlines():
        match = _HEADING.match(line)
        if match:
            level = len(match.group(1))
            path = [*path[: level - 1], match.group(2)]
            sections.append((" > ".join(path), []))
        else:
            sections[-1][1].append(line)

    chunks: list[TextChunk] = []
    for heading, lines in sections:
        paragraphs = [p.strip() for p in "\n".join(lines).split("\n\n") if p.strip()]
        for piece in _pack(paragraphs, max_chars, overlap_chars):
            chunks.append(TextChunk(len(chunks), heading, piece, content_hash(f"{heading}\n{piece}")))
    return chunks


def _pack(paragraphs: list[str], max_chars: int, overlap_chars: int) -> list[str]:
    pieces: list[str] = []
    current = ""
    for paragraph in paragraphs:
        for part in _split_long(paragraph, max_chars, overlap_chars):
            if current and len(current) + 2 + len(part) > max_chars:
                pieces.append(current)
                current = part
            else:
                current = f"{current}\n\n{part}" if current else part
    if current:
        pieces.append(current)
    return pieces


def _split_long(paragraph: str, max_chars: int, overlap_chars: int) -> list[str]:
    if len(paragraph) <= max_chars:
        return [paragraph]
    step = max_chars - overlap_chars
    return [paragraph[start : start + max_chars] for start in range(0, len(paragraph) - overlap_chars, step)]


def embedding_text(heading: str, content: str, context: str = "") -> str:
    """What a chunk is embedded as: its context (contextual chunks), heading path and content."""
    return "\n".join(part for part in (context.strip(), heading.strip(), content.strip()) if part)
