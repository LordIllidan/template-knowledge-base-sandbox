"""Conversion of source formats to Markdown. Built in: Markdown, plain text, HTML, PDF (text layer), Word
(.docx), PowerPoint (.pptx) and Excel (.xlsx). Headings, lists and tables survive as Markdown, so chunking
keeps sections together. For scanned PDFs (OCR) plug in a richer converter (e.g. docling) behind `Parser`."""

import io
import re
from collections.abc import Callable, Iterable, Sequence
from html.parser import HTMLParser
from typing import Any, ClassVar

import docx
import httpx
import openpyxl
import pptx
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from kb.application.ports import RawDocument
from kb.domain.model import ParsedDocument

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# Spreadsheets can be huge and mostly numbers; the first rows of each sheet carry what is worth searching.
MAX_SHEET_ROWS = 2000

_FRONT_TITLE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_HEADING_STYLE = re.compile(r"^(?:Heading|Nagłówek)\s*(\d)$", re.IGNORECASE)


class _HtmlToMarkdown(HTMLParser):
    _BLOCK: ClassVar[frozenset[str]] = frozenset(
        {"p", "div", "section", "article", "li", "tr", "br", "table", "ul", "ol"}
    )
    _SKIP: ClassVar[frozenset[str]] = frozenset({"script", "style", "nav", "footer", "header", "noscript", "svg"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in self._BLOCK:
            self.parts.append("\n\n" if tag != "li" else "\n- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif re.fullmatch(r"h[1-6]", tag):
            self.parts.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data.strip()
        elif not self._skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def _title(text: str, fallback: str) -> str:
    match = _FRONT_TITLE.search(text)
    return match.group(1).strip() if match else fallback


def _cell(value: object) -> str:
    return re.sub(r"\s+", " ", "" if value is None else str(value)).strip().replace("|", "\\|")


def markdown_table(rows: Iterable[Sequence[object]]) -> str:
    """Rows as a Markdown table, the first row as the header. Empty rows are dropped."""
    cells = [[_cell(value) for value in row] for row in rows]
    cells = [row for row in cells if any(row)]
    if not cells:
        return ""
    width = max(len(row) for row in cells)
    cells = [row + [""] * (width - len(row)) for row in cells]
    lines = ["| " + " | ".join(cells[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(row) + " |" for row in cells[1:]]
    return "\n".join(lines)


def _join(blocks: Iterable[str]) -> str:
    return "\n\n".join(block.strip() for block in blocks if block.strip())


def _docx_paragraph(paragraph: Paragraph) -> str:
    text = paragraph.text.strip()
    style = paragraph.style.name if paragraph.style is not None and paragraph.style.name else ""
    if not text:
        return ""
    if style == "Title":
        return f"# {text}"
    if heading := _HEADING_STYLE.match(style):
        return "#" * min(int(heading.group(1)), 6) + f" {text}"
    if style.startswith(("List", "Lista")):
        return f"- {text}"
    return text


def _parse_docx(content: bytes, name: str) -> tuple[str, str]:
    document = docx.Document(io.BytesIO(content))
    blocks: list[str] = []
    for item in document.iter_inner_content():
        if isinstance(item, DocxTable):
            blocks.append(markdown_table([cell.text for cell in row.cells] for row in item.rows))
        else:
            blocks.append(_docx_paragraph(item))
    # Consecutive list items stay one block.
    text = re.sub(r"(?m)^(- .*)\n\n(?=- )", r"\1\n", _join(blocks))
    return document.core_properties.title or _title(text, name), text


def _shape_text(shape: Any) -> str:
    if getattr(shape, "has_table", False):
        return markdown_table([cell.text for cell in row.cells] for row in shape.table.rows)
    if getattr(shape, "has_text_frame", False):
        return "\n".join(p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip())
    return ""


def _parse_pptx(content: bytes, name: str) -> tuple[str, str]:
    presentation = pptx.Presentation(io.BytesIO(content))
    slides = []
    for number, slide in enumerate(presentation.slides, 1):
        title_shape = slide.shapes.title
        title = title_shape.text_frame.text.strip() if title_shape is not None else ""
        title_id = title_shape.shape_id if title_shape is not None else None
        body = [_shape_text(shape) for shape in slide.shapes if shape.shape_id != title_id]
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            body.append(f"Notatki: {notes}" if notes else "")
        heading = f"## Slajd {number}" + (f": {title}" if title else "")
        slides.append(_join([heading, *body]))
    return presentation.core_properties.title or name, _join(slides)


def _parse_xlsx(content: bytes, name: str) -> tuple[str, str]:
    workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        sheets = []
        for sheet in workbook.worksheets:
            rows = [row for _, row in zip(range(MAX_SHEET_ROWS), sheet.iter_rows(values_only=True), strict=False)]
            table = markdown_table(rows)
            if table:
                sheets.append(f"## Arkusz {sheet.title}\n\n{table}")
        return workbook.properties.title or name, _join(sheets)
    finally:
        workbook.close()


def _parse_pdf(content: bytes, name: str) -> tuple[str, str]:
    reader = PdfReader(io.BytesIO(content))
    pages = [page.extract_text() or "" for page in reader.pages]
    text = _join(f"## Strona {number}\n\n{page.strip()}" for number, page in enumerate(pages, 1) if page.strip())
    title = str(reader.metadata.title) if reader.metadata and reader.metadata.title else name
    return title, text


class DoclingServeOcr:
    """Markdown of a scanned document from a docling-serve instance (OCR, layout, tables). Self-hosted, so
    documents stay inside the deployment."""

    def __init__(self, base_url: str, convert_path: str = "/v1/convert/file", client: httpx.Client | None = None):
        self._url = base_url.rstrip("/") + convert_path
        self._client = client or httpx.Client(timeout=600.0)

    def __call__(self, content: bytes, name: str) -> str:
        response = self._client.post(
            self._url,
            files={"files": (name, content, "application/pdf")},
            data={"to_formats": "md", "do_ocr": "true"},
        )
        response.raise_for_status()
        return str(response.json()["document"]["md_content"]).strip()


_BINARY: dict[str, Callable[[bytes, str], tuple[str, str]]] = {
    "application/pdf": _parse_pdf,
    DOCX: _parse_docx,
    PPTX: _parse_pptx,
    XLSX: _parse_xlsx,
}


class DefaultParser:
    """`ocr`: called for PDFs without a text layer (scans); without it they become empty documents."""

    def __init__(self, ocr: Callable[[bytes, str], str] | None = None) -> None:
        self._ocr = ocr

    def parse(self, raw: RawDocument) -> ParsedDocument:
        name = raw.uri.rstrip("/").rsplit("/", 1)[-1] or raw.uri
        if converter := _BINARY.get(raw.media_type):
            title, text = converter(raw.content, name)
            if not text and raw.media_type == "application/pdf" and self._ocr is not None:
                text = self._ocr(raw.content, name)
            return ParsedDocument(raw.uri, title, text, raw.acl)
        decoded = raw.content.decode("utf-8", errors="replace")
        if raw.media_type in {"text/html", "application/xhtml+xml"}:
            parser = _HtmlToMarkdown()
            parser.feed(decoded)
            text = re.sub(r"\n{3,}", "\n\n", "".join(parser.parts)).strip()
            return ParsedDocument(raw.uri, parser.title or _title(text, name), text, raw.acl)
        return ParsedDocument(raw.uri, _title(decoded, name), decoded.strip(), raw.acl)
