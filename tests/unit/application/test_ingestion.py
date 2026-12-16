from kb.application.ingestion import EXTRACT_CHUNK, IngestionService, plan_chunk_changes
from kb.application.ports import RawDocument, StoredChunk
from kb.application.sources import Chunking, Source
from kb.domain.text import chunk_markdown
from tests.unit.fakes import (
    FakeConnector,
    FakeContextualizer,
    FakeEmbedder,
    FakeGraph,
    FakeParser,
    FakeQueue,
    InMemoryKnowledgeBase,
)

SOURCE = Source(id="docs", connector="filesystem", chunking=Chunking(max_chars=200, overlap_chars=0))


class Setup:
    def __init__(self, contextualizer: FakeContextualizer | None = None) -> None:
        self.store = InMemoryKnowledgeBase()
        self.graph = FakeGraph()
        self.embedder = FakeEmbedder()
        self.connector = FakeConnector()
        self.queue = FakeQueue()
        self.service = IngestionService(
            self.store,
            self.store,
            self.graph,
            self.embedder,
            FakeParser(),
            {"filesystem": self.connector},
            self.queue,
            contextualizer,
        )

    def publish(self, uri: str, text: str, acl: tuple[str, ...] = ()) -> None:
        self.connector.documents = [d for d in self.connector.documents if d.uri != uri]
        self.connector.documents.append(RawDocument(uri, "text/markdown", text.encode(), acl))


def test_plan_reuses_chunks_with_unchanged_content() -> None:
    existing = [StoredChunk(10, 0, "h-a"), StoredChunk(11, 1, "h-b")]
    new = chunk_markdown("# T\n\nnowy\n\n## B\n\nb", 200, 0)
    new = [new[0], type(new[0])(1, "x", "b", "h-b")]

    plan = plan_chunk_changes(existing, new)

    assert plan.keep == {11: 1}
    assert [c.content for c in plan.insert] == ["nowy"]
    assert plan.delete == [10]


def test_new_document_is_chunked_embedded_and_queued_for_extraction() -> None:
    setup = Setup()
    setup.publish("a.md", "# Tytuł\n\nPierwszy akapit.\n\n## Sekcja\n\nDrugi akapit.")

    report = setup.service.sync_source(SOURCE)

    assert (report.seen, report.changed, report.chunks_embedded, report.extractions_queued) == (1, 1, 2, 2)
    assert len(setup.store.embeddings) == 2
    assert [j["payload"]["profile"] for j in setup.queue.of_kind(EXTRACT_CHUNK)] == ["default", "default"]


def test_unchanged_document_costs_nothing() -> None:
    setup = Setup()
    setup.publish("a.md", "# Tytuł\n\nTreść.")
    setup.service.sync_source(SOURCE)
    calls = len(setup.embedder.calls)

    report = setup.service.sync_source(SOURCE)

    assert (report.unchanged, report.changed, report.chunks_embedded) == (1, 0, 0)
    assert len(setup.embedder.calls) == calls


def test_changed_document_embeds_only_changed_chunks() -> None:
    setup = Setup()
    setup.publish("a.md", "# Tytuł\n\nStały akapit.\n\n## Zmienny\n\nWersja 1.")
    setup.service.sync_source(SOURCE)
    stable = next(c.id for c in setup.store.chunks.values() if "Stały" in c.content)

    setup.publish("a.md", "# Tytuł\n\nStały akapit.\n\n## Zmienny\n\nWersja 2.")
    report = setup.service.sync_source(SOURCE)

    assert report.chunks_embedded == 1
    assert stable in setup.store.chunks
    assert sorted(c.content for c in setup.store.chunks.values()) == ["Stały akapit.", "Wersja 2."]


def test_removed_document_takes_its_chunks_and_facts_with_it() -> None:
    setup = Setup()
    setup.publish("a.md", "# A\n\nTreść.")
    setup.service.sync_source(SOURCE)
    chunk_id = next(iter(setup.store.chunks))
    entity_id, _ = setup.store.resolve_entity("Acme", "cls", None)
    setup.store.add_evidence(chunk_id, "x", [entity_id], [])
    setup.graph.upsert([entity_id], [])

    setup.publish("other.md", "# Inny\n\nTreść.")
    setup.connector.documents = [d for d in setup.connector.documents if d.uri != "a.md"]
    report = setup.service.sync_source(SOURCE)

    assert report.deleted == 1
    assert all(c.document_id != 1 for c in setup.store.chunks.values())
    assert setup.store.entities_by_id == {}
    assert entity_id not in setup.graph.entities


def test_broken_document_does_not_stop_the_source() -> None:
    setup = Setup()
    setup.publish("bad.md", "# BROKEN")
    setup.publish("good.md", "# Dobry\n\nTreść.")

    report = setup.service.sync_source(SOURCE)

    assert (report.failed, report.changed) == (1, 1)


def test_source_acl_applies_to_documents_without_their_own() -> None:
    setup = Setup()
    setup.publish("a.md", "# A\n\nTreść.")

    setup.service.sync_source(Source(id="docs", connector="filesystem", acl=("management",)))

    assert next(iter(setup.store.documents.values())).acl == ("management",)


def test_backfill_embeds_chunks_missing_in_the_current_space() -> None:
    setup = Setup()
    setup.publish("a.md", "# A\n\nJeden.\n\n## B\n\nDwa.")
    setup.service.sync_source(SOURCE)
    setup.store.embeddings.clear()

    assert setup.service.backfill_embeddings() == 2
    assert setup.service.backfill_embeddings() == 0


def test_empty_listing_deletes_nothing() -> None:
    setup = Setup()
    setup.publish("a.md", "# A\n\nTreść.")
    setup.service.sync_source(SOURCE)

    setup.connector.documents = []
    report = setup.service.sync_source(SOURCE)

    assert report.deleted == 0
    assert len(setup.store.chunks) == 1


CONTEXTUAL = SOURCE.model_copy(update={"contextualize": True})


def test_contextualized_chunks_store_and_embed_their_context() -> None:
    contextualizer = FakeContextualizer()
    setup = Setup(contextualizer)
    setup.publish("a.md", "# Gwarancja\n\nPięć lat.")

    report = setup.service.sync_source(CONTEXTUAL)

    chunk = next(iter(setup.store.chunks.values()))
    assert (chunk.context, chunk.context_version) == ("kontekst Gwarancja fake-v1", "fake-v1")
    assert setup.embedder.calls[-1] == [f"kontekst Gwarancja fake-v1\n{chunk.heading}\nPięć lat."]
    assert report.chunks_contextualized == 1
    assert setup.service.sync_source(CONTEXTUAL).unchanged == 1
    assert len(contextualizer.calls) == 1


def test_a_new_contextualizer_version_redoes_kept_chunks_only_once() -> None:
    contextualizer = FakeContextualizer()
    setup = Setup(contextualizer)
    setup.publish("a.md", "# A\n\nPierwszy.\n\n## B\n\nDrugi.")
    setup.service.sync_source(CONTEXTUAL)

    contextualizer.version = "fake-v2"
    report = setup.service.sync_source(CONTEXTUAL)

    assert (report.changed, report.chunks_contextualized, report.extractions_queued) == (1, 2, 0)
    assert {c.context_version for c in setup.store.chunks.values()} == {"fake-v2"}
    assert setup.service.sync_source(CONTEXTUAL).unchanged == 1


def test_sources_without_contextualize_skip_the_contextualizer() -> None:
    contextualizer = FakeContextualizer()
    setup = Setup(contextualizer)
    setup.publish("a.md", "# A\n\nTreść.")

    setup.service.sync_source(SOURCE)

    assert contextualizer.calls == []
    assert next(iter(setup.store.chunks.values())).context == ""
