"""Ingestion adapters without the network: Office formats to Markdown, the Git connector against a local
repository, and the embeddings client's batching and retries."""

import io
import json
from collections.abc import Callable
from pathlib import Path

import docx
import httpx
import openpyxl
import pptx
import pytest
from dulwich import porcelain

from kb.application.ports import EmbeddingSpace, RawDocument
from kb.application.usage import ModelUsage, UsageMeter
from kb.infrastructure.connectors import GitConnector, media_type_of
from kb.infrastructure.embedders import OpenAICompatibleEmbedder
from kb.infrastructure.parsers import DOCX, MAX_SHEET_ROWS, PPTX, XLSX, DefaultParser, markdown_table

pytestmark = pytest.mark.integration


def office_bytes(document: docx.document.Document | pptx.presentation.Presentation | openpyxl.Workbook) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_docx_keeps_headings_lists_and_tables() -> None:
    document = docx.Document()
    document.core_properties.title = "Polityka serwisu"
    document.add_heading("Gwarancja", level=1)
    document.add_paragraph("Gwarancja trwa 5 lat.")
    document.add_paragraph("pompy ciepła", style="List Bullet")
    document.add_paragraph("kotły", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    for cell, value in zip(table._cells, ["Model", "Czas | reakcji", "HP-9", "48 h"], strict=True):
        cell.text = value

    parsed = DefaultParser().parse(RawDocument("p.docx", DOCX, office_bytes(document)))

    assert parsed.title == "Polityka serwisu"
    assert "# Gwarancja\n\nGwarancja trwa 5 lat." in parsed.text
    assert "- pompy ciepła\n- kotły" in parsed.text
    assert "| Model | Czas \\| reakcji |\n| --- | --- |\n| HP-9 | 48 h |" in parsed.text


def test_pptx_gives_one_section_per_slide_with_notes() -> None:
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    assert slide.shapes.title is not None
    slide.shapes.title.text = "Oferta 2027"
    slide.placeholders[1].text_frame.text = "Nowa pompa HP-9"
    slide.notes_slide.notes_text_frame.text = "Premiera w marcu"
    presentation.slides.add_slide(presentation.slide_layouts[6])

    parsed = DefaultParser().parse(RawDocument("deck.pptx", PPTX, office_bytes(presentation)))

    assert parsed.title == "deck.pptx"
    assert "## Slajd 1: Oferta 2027\n\nNowa pompa HP-9\n\nNotatki: Premiera w marcu" in parsed.text
    assert "## Slajd 2" in parsed.text


def test_xlsx_gives_a_table_per_sheet_and_caps_rows() -> None:
    workbook = openpyxl.Workbook()
    prices = workbook.active
    assert prices is not None
    prices.title = "Cennik"
    prices.append(["Model", "Cena"])
    prices.append(["HP-9", 12900])
    big = workbook.create_sheet("Log")
    for number in range(MAX_SHEET_ROWS + 50):
        big.append([number])
    workbook.create_sheet("Pusty")

    parsed = DefaultParser().parse(RawDocument("c.xlsx", XLSX, office_bytes(workbook)))

    assert "## Arkusz Cennik\n\n| Model | Cena |\n| --- | --- |\n| HP-9 | 12900 |" in parsed.text
    assert f"| {MAX_SHEET_ROWS - 1} |" in parsed.text
    assert f"| {MAX_SHEET_ROWS} |" not in parsed.text
    assert "Pusty" not in parsed.text


def test_markdown_table_pads_rows_and_drops_empty_ones() -> None:
    assert markdown_table([["a", "b"], [None, None], ["c"]]) == "| a | b |\n| --- | --- |\n| c |  |"
    assert markdown_table([[None]]) == ""


def test_media_types_are_known_for_office_files() -> None:
    assert media_type_of("Raport.DOCX") == DOCX
    assert media_type_of("notes.md") == "text/markdown"
    assert media_type_of("LICENSE") == "text/plain"
    assert media_type_of("logo.png") is None
    assert media_type_of("archive.zip") is None
    assert media_type_of("data.unknownext") is None


def make_repository(path: Path) -> None:
    (path / "docs" / "nested").mkdir(parents=True)
    (path / "docs" / "a.md").write_bytes(b"# A\n\nPierwszy.")
    (path / "docs" / "nested" / "b.md").write_bytes(b"# B")
    (path / "README.md").write_bytes(b"# Repo")
    (path / "docs" / "logo.png").write_bytes(b"\x89PNG")
    repo = porcelain.init(str(path))
    porcelain.add(repo, [str(p) for p in path.rglob("*") if p.is_file() and ".git" not in p.parts])
    porcelain.commit(repo, message=b"docs", author=b"T <t@example.invalid>", committer=b"T <t@example.invalid>")
    porcelain.branch_create(repo, "main")
    repo.close()


def test_git_connector_reads_a_path_of_the_repository(tmp_path: Path) -> None:
    make_repository(tmp_path / "origin")
    connector = GitConnector(allow_local=True)

    documents = list(connector.fetch({"url": str(tmp_path / "origin"), "ref": "main", "path": "docs", "glob": "**/*"}))
    everything = list(connector.fetch({"url": str(tmp_path / "origin"), "ref": "main"}))

    assert [(d.uri, d.media_type, d.content) for d in documents] == [
        ("a.md", "text/markdown", b"# A\n\nPierwszy."),
        ("nested/b.md", "text/markdown", b"# B"),
    ]
    assert sorted(d.uri for d in everything) == ["README.md", "docs/a.md", "docs/nested/b.md"]
    with pytest.raises(FileNotFoundError):
        list(connector.fetch({"url": str(tmp_path / "origin"), "ref": "main", "path": "missing"}))
    with pytest.raises(ValueError, match="outside"):
        list(connector.fetch({"url": str(tmp_path / "origin"), "ref": "main", "path": "../.."}))


def test_git_connector_accepts_only_https_by_default(tmp_path: Path) -> None:
    connector = GitConnector()

    for url in [str(tmp_path), "file:///etc", "http://git.example/r.git", "ssh://git@git.example/r.git"]:
        with pytest.raises(ValueError, match="https"):
            list(connector.fetch({"url": url}))


def embedder(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    batch_size: int = 128,
    send_dimensions: bool = False,
    max_attempts: int = 5,
    usage: UsageMeter | None = None,
) -> tuple[OpenAICompatibleEmbedder, list[float]]:
    sleeps: list[float] = []
    client = httpx.Client(base_url="https://embed", transport=httpx.MockTransport(handler))
    model = OpenAICompatibleEmbedder(
        EmbeddingSpace("s", "m", 2),
        "https://embed",
        "key",
        client,
        batch_size=batch_size,
        send_dimensions=send_dimensions,
        max_attempts=max_attempts,
        sleep=sleeps.append,
        usage=usage,
    )
    return model, sleeps


def test_embedder_sends_batches_and_requested_dimensions() -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        bodies.append(payload)
        data = [{"index": i, "embedding": [i, 1]} for i in range(len(payload["input"]))]
        return httpx.Response(200, json={"data": data} if data else {"data": []})

    model, _ = embedder(handler, batch_size=2, send_dimensions=True)

    vectors = model.embed(["a", "b", "c"])

    assert vectors == [[0.0, 1.0], [1.0, 1.0], [0.0, 1.0]]
    assert [b["input"] for b in bodies] == [["a", "b"], ["c"]]
    assert {b["dimensions"] for b in bodies} == {2}
    assert model.embed([]) == []


def test_embedder_retries_rate_limits_and_server_errors() -> None:
    statuses = iter([429, 503, 200])

    def handler(_: httpx.Request) -> httpx.Response:
        status = next(statuses)
        if status == 429:
            return httpx.Response(429, headers={"retry-after": "7"})
        if status == 503:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 0]}], "usage": {"prompt_tokens": 3}})

    usage = UsageMeter()
    model, sleeps = embedder(handler, usage=usage)

    assert model.embed(["a"]) == [[1.0, 0.0]]
    assert usage.snapshot() == {"m": ModelUsage(1, 3, 0)}
    assert sleeps == [7.0, 2.0]


def test_embedder_gives_up_after_the_last_attempt_and_on_client_errors() -> None:
    model, sleeps = embedder(lambda _: httpx.Response(500), max_attempts=3)
    rejected, no_sleep = embedder(lambda _: httpx.Response(401))
    short, _ = embedder(lambda _: httpx.Response(200, json={"data": []}))

    with pytest.raises(httpx.HTTPStatusError):
        model.embed(["a"])
    with pytest.raises(httpx.HTTPStatusError):
        rejected.embed(["a"])
    with pytest.raises(ValueError, match="0 vectors for 1"):
        short.embed(["a"])
    assert (sleeps, no_sleep) == ([1.0, 2.0], [])
