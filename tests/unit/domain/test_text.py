import pytest

from kb.domain.text import chunk_markdown, content_hash, normalize_label, phrase_key, search_terms


def test_normalize_label_removes_accents_case_and_extra_spaces() -> None:
    assert normalize_label("  Łódź   ŻÓŁW  SA ") == "lodz zolw sa"


def test_content_hash_ignores_whitespace_differences() -> None:
    assert content_hash("Ala  ma\nkota") == content_hash("Ala ma kota")
    assert content_hash("Ala ma kota") != content_hash("Ala ma psa")


def test_chunk_markdown_keeps_the_heading_path_of_each_chunk() -> None:
    text = "# Firma\n\nWstęp.\n\n## Produkty\n\nPompy.\n\n### Aura\n\nModel 12.\n\n## Serwis\n\n48 godzin."

    chunks = chunk_markdown(text, max_chars=200, overlap_chars=0)

    assert [(c.heading, c.content) for c in chunks] == [
        ("Firma", "Wstęp."),
        ("Firma > Produkty", "Pompy."),
        ("Firma > Produkty > Aura", "Model 12."),
        ("Firma > Serwis", "48 godzin."),
    ]
    assert [c.ordinal for c in chunks] == [0, 1, 2, 3]


def test_chunk_markdown_packs_paragraphs_up_to_the_size_limit() -> None:
    text = "\n\n".join(["a" * 40, "b" * 40, "c" * 40])

    chunks = chunk_markdown(text, max_chars=90, overlap_chars=0)

    assert [c.content for c in chunks] == ["a" * 40 + "\n\n" + "b" * 40, "c" * 40]


def test_chunk_markdown_cuts_long_paragraphs_with_overlap() -> None:
    chunks = chunk_markdown("x" * 250, max_chars=100, overlap_chars=20)

    assert [len(c.content) for c in chunks] == [100, 100, 90]


def test_chunk_markdown_gives_equal_chunks_equal_hashes() -> None:
    first = chunk_markdown("# A\n\nTekst.", 100, 0)
    second = chunk_markdown("# A\n\nTekst.\n", 100, 0)

    assert [c.content_hash for c in first] == [c.content_hash for c in second]


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (100, 100), (100, -1)])
def test_chunk_markdown_rejects_invalid_sizes(size: int, overlap: int) -> None:
    with pytest.raises(ValueError, match="chunking"):
        chunk_markdown("tekst", size, overlap)


def test_phrase_key_matches_whole_phrases_only() -> None:
    assert phrase_key("pompa ciepła") in phrase_key("Czy pompa ciepła działa?")
    assert phrase_key("pompa") not in phrase_key("pompaciepla")


def test_search_terms_keep_content_words_of_a_question() -> None:
    assert search_terms("Jak długa jest gwarancja na pompę ciepła?") == ["długa", "gwarancja", "pompę", "ciepła"]
    assert search_terms("What is the warranty?") == ["warranty"]
    assert search_terms("?!") == []
