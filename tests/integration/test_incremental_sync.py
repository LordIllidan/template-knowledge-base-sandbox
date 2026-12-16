"""Updates: unchanged documents are skipped, changed ones re-processed per chunk, removed ones take their
facts (and graph edges) with them."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from kb.application.sources import Chunking, Source
from kb.bootstrap import Container, build
from kb.domain.model import Principal
from kb.infrastructure.ontology_rdf import load_ontology
from tests.integration.conftest import ScriptedModel, settings_for

pytestmark = pytest.mark.integration

READER = Principal("t")


@pytest.fixture
def isolated(database_url: str, tmp_path: Path) -> Iterator[tuple[Container, Path]]:
    """A container whose filesystem sources live in a temporary directory."""
    settings = settings_for(database_url, ingest_root=tmp_path)
    model = ScriptedModel(load_ontology(settings.ontology_dir).namespace)
    container = build(settings, (model, "scripted"))
    yield container, tmp_path
    container.close()


def test_document_lifecycle_follows_the_source(isolated: tuple[Container, Path]) -> None:
    container, root = isolated
    (root / "lifecycle").mkdir()
    page = root / "lifecycle" / "zebra.md"
    (root / "lifecycle" / "keep.md").write_text("# Stały\n\nDokument, który zostaje.", "utf-8")
    source = Source(
        id="lifecycle", connector="filesystem", options={"path": "lifecycle"}, chunking=Chunking(max_chars=300)
    )

    page.write_text("# Zebra\n\nZebrafalanga stała treść.\n\n## Zmienna\n\nZebrafalanga wersja pierwsza.", "utf-8")
    first = container.ingestion.sync_source(source)
    assert (first.changed, first.chunks_embedded) == (2, 3)

    unchanged = container.ingestion.sync_source(source)
    assert (unchanged.unchanged, unchanged.chunks_embedded) == (2, 0)

    page.write_text("# Zebra\n\nZebrafalanga stała treść.\n\n## Zmienna\n\nZebrafalanga wersja druga.", "utf-8")
    changed = container.ingestion.sync_source(source)
    assert (changed.changed, changed.chunks_embedded) == (1, 1)
    contents = sorted(
        h.content for h in container.search.hybrid("Zebrafalanga", READER, 10) if "Zebrafalanga" in h.content
    )
    assert contents == ["Zebrafalanga stała treść.", "Zebrafalanga wersja druga."]

    page.unlink()
    removed = container.ingestion.sync_source(source)
    assert removed.deleted == 1
    assert not [h for h in container.search.hybrid("Zebrafalanga", READER, 10) if "Zebrafalanga" in h.content]


def test_removed_document_prunes_the_facts_only_it_proved(isolated: tuple[Container, Path]) -> None:
    container, root = isolated
    (root / "staff").mkdir()
    page = root / "staff" / "kadry.md"
    (root / "staff" / "keep.md").write_text("# Stały\n\nDokument, który zostaje.", "utf-8")
    source = Source(id="staff", connector="filesystem", options={"path": "staff"})
    page.write_text("# Kadry\n\nZenon Zebrowski pracuje dla Nordwind Sp. z o.o. od 2020 roku.", "utf-8")
    container.ingestion.sync_source(source)
    while container.worker.run_once():
        pass
    zenon = container.store.entities_by_label("Zenon Zebrowski", 1)
    assert zenon
    assert container.graph.neighbourhood([zenon[0].id], 1, [])

    page.unlink()
    report = container.ingestion.sync_source(source)

    assert report.pruned_relations >= 1
    assert container.store.entities_by_label("Zenon Zebrowski", 1) == []
    assert container.graph.neighbourhood([zenon[0].id], 1, []) == []
