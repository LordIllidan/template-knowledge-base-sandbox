"""Adapters on their own: job queue, migrations, embedding spaces, parsers, RDF ontology loading, SHACL."""

import io

import pytest
from pypdf import PdfWriter
from rdflib import RDF, URIRef

from kb.application.ports import EmbeddingSpace, RawDocument
from kb.domain.model import EntityView, ParsedDocument, Principal, RelationView
from kb.domain.ontology import local_name
from kb.domain.text import TextChunk
from kb.infrastructure.communities import LouvainDetector
from kb.infrastructure.db import Database
from kb.infrastructure.embedders import HashEmbedder
from kb.infrastructure.migrations import migrate
from kb.infrastructure.ontology_rdf import knowledge_graph, load_ontology, shacl_report
from kb.infrastructure.parsers import DefaultParser
from kb.infrastructure.postgres import PostgresStore
from kb.infrastructure.queue import MAX_ATTEMPTS, PostgresJobQueue
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration


@pytest.fixture
def database(database_url: str) -> Database:
    db = Database(database_url, max_size=2)
    db.open()
    return db


def test_migrations_are_applied_once(database: Database) -> None:
    assert migrate(database, ROOT / "migrations") == []
    database.close()


def test_queue_deduplicates_retries_with_backoff_and_parks_dead_jobs(database: Database) -> None:
    queue = PostgresJobQueue(database)
    queue.enqueue("test_job", {"n": 1}, dedupe_key="only-once")
    queue.enqueue("test_job", {"n": 2}, dedupe_key="only-once")
    with database.transaction() as connection:
        connection.execute("UPDATE job SET run_after = now() - interval '1 hour' WHERE kind <> 'test_job'")
        connection.execute("UPDATE job SET status = 'done' WHERE kind <> 'test_job'")

    job = queue.claim()
    assert job is not None
    assert (job.kind, job.payload, job.attempts) == ("test_job", {"n": 1}, 1)
    assert queue.claim() is None

    for _ in range(MAX_ATTEMPTS):
        queue.fail(job.id, "boom")
        with database.transaction() as connection:
            connection.execute("UPDATE job SET run_after = now() WHERE id = %s", (job.id,))
        retried = queue.claim()
        if retried is None:
            break
    assert queue.counts().get("dead", 0) >= 1
    assert queue.last_enqueued("test_job", "only-once") is not None
    database.close()


def test_embedding_space_cannot_change_model_under_the_same_name(database: Database) -> None:
    store = PostgresStore(database)
    store.store_chunk_embeddings(EmbeddingSpace("space-x", "model-a", 4), {})
    store.chunks_without_embedding(EmbeddingSpace("space-x", "model-a", 4), 1)

    with pytest.raises(ValueError, match="new EMBEDDING_SPACE"):
        PostgresStore(database).chunks_without_embedding(EmbeddingSpace("space-x", "model-b", 4), 1)
    database.close()


def test_hash_embedder_is_deterministic_and_normalized() -> None:
    embedder = HashEmbedder(EmbeddingSpace("h", "hash", 64))

    first, second = embedder.embed(["Pompa ciepła", "pompa  ciepla"])

    assert first == second
    assert sum(v * v for v in first) == pytest.approx(1.0)


def test_parser_converts_html_markdown_and_pdf() -> None:
    parser = DefaultParser()
    html = RawDocument(
        "https://x/a",
        "text/html",
        "<title>Tytuł</title><nav>menu</nav><h2>Sekcja</h2><p>Treść &amp; więcej</p>".encode(),
    )
    page = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(page)

    parsed_html = parser.parse(html)
    parsed_md = parser.parse(RawDocument("a.md", "text/markdown", "# Nagłówek\n\nTekst".encode()))
    parsed_pdf = parser.parse(RawDocument("a.pdf", "application/pdf", page.getvalue()))

    assert (parsed_html.title, "menu" in parsed_html.text) == ("Tytuł", False)
    assert "## Sekcja" in parsed_html.text
    assert "Treść & więcej" in parsed_html.text
    assert parsed_md.title == "Nagłówek"
    assert (parsed_pdf.title, parsed_pdf.text) == ("a.pdf", "")


def test_ontology_files_load_and_pass_lint() -> None:
    ontology = load_ontology(ROOT / "ontology")

    assert ontology.lint() == []
    assert {"Person", "Organization", "Product", "Regulation", "Location"} <= {
        local_name(iri) for iri in ontology.classes
    }
    gdpr = ontology.concept_for("General Data Protection Regulation")
    assert gdpr is not None
    assert gdpr.class_iri is not None


def test_shacl_reports_facts_that_break_the_shapes() -> None:
    ontology = load_ontology(ROOT / "ontology")
    ns = ontology.namespace
    entities = [
        EntityView(1, "Nordwind", f"{ns}Organization"),
        EntityView(2, "Gdańsk", f"{ns}Location"),
        EntityView(3, "Berlin", f"{ns}Location"),
    ]
    relations = [
        RelationView(1, f"{ns}headquarteredIn", 1, 2),
        RelationView(2, f"{ns}headquarteredIn", 1, 3),
    ]

    graph = knowledge_graph(entities, relations)
    conforms, report = shacl_report(ROOT / "ontology", graph)

    assert (URIRef("urn:kb:entity:1"), RDF.type, URIRef(f"{ns}Organization")) in graph
    assert not conforms
    assert "najwyżej jedną siedzibę" in report


def test_chunk_context_is_searchable_but_kept_apart_from_the_content(database: Database) -> None:
    store = PostgresStore(database)
    store.ensure_source("ctx", "filesystem")
    document_id = store.save_document("ctx", ParsedDocument("ctx.md", "Ctx", "Treść bez kontekstu.", ()))
    (chunk_id,) = store.apply_chunk_changes(document_id, {}, [TextChunk(0, "", "Treść bez kontekstu.", "h")], [], "d")

    store.set_chunk_contexts({chunk_id: "Regulamin reklamacji kotłowni"}, "test:v1")

    assert chunk_id in store.text_search(["kotłowni"], Principal("u"), 10)
    assert store.chunk_texts([chunk_id])[0].context == "Regulamin reklamacji kotłowni"
    assert store.chunks_of(document_id)[0].context_version == "test:v1"
    assert store.hits([chunk_id], Principal("u"))[0].content == "Treść bez kontekstu."
    assert store.delete_missing_documents("ctx", set()) == 1  # the database is shared by the session
    database.close()


def test_ontology_migration_moves_and_retires_stored_facts(database: Database) -> None:
    store = PostgresStore(database)
    store.ensure_source("onto", "filesystem")
    document_id = store.save_document("onto", ParsedDocument("onto.md", "Onto", "Fakty.", ()))
    (chunk_id,) = store.apply_chunk_changes(document_id, {}, [TextChunk(0, "", "Fakty.", "h")], [], "d")
    old, new, gone = "https://t.example/o#OldKind", "https://t.example/o#NewKind", "https://t.example/o#GoneKind"
    a, _ = store.resolve_entity("Alfa", old, None)
    clash, _ = store.resolve_entity("Beta", old, None)
    existing, _ = store.resolve_entity("Beta", new, None)
    c, _ = store.resolve_entity("Gamma", gone, None)
    kept = store.upsert_relation("https://t.example/o#rel", a, clash)
    doomed = store.upsert_relation("https://t.example/o#rel", a, c)
    store.add_evidence(chunk_id, "x", [a, clash, existing, c], [kept, doomed])

    assert store.count_facts([old, gone, "https://t.example/o#rel"]) == {old: 2, gone: 1, "https://t.example/o#rel": 2}
    assert store.rename_class(old, new) == [(clash, existing)]
    store.merge_entities(clash, existing, "test", across_classes=True)
    store.rename_relation("https://t.example/o#rel", "https://t.example/o#rel2")
    assert store.retire_types([gone], [], "type removed from the ontology: GoneKind") == [chunk_id]
    store.forget_extractions([chunk_id])

    assert {e.class_iri for e in store.entities([a, existing])} == {new}
    assert [r.relation_iri for r in store.relation_endpoints([kept])] == ["https://t.example/o#rel2"]
    assert store.relation_endpoints([doomed]) == []
    retired = [f for f in store.rejected_facts("open", 500) if f.chunk_id == chunk_id]
    assert [f.item for f in retired] == ["relation 'Alfa' rel2 'Gamma'", "entity 'Gamma'"]
    assert store.delete_missing_documents("onto", set()) == 1
    assert set(store.prune_orphans()[1]) >= {a, existing}
    database.close()


def test_louvain_detector_is_deterministic_and_returns_levels() -> None:
    clique = [(1, 2), (2, 3), (1, 3)]
    other = [(10, 11), (11, 12), (10, 12)]
    detector = LouvainDetector()

    levels = detector.detect([*clique, *other, (3, 10), (5, 5)])

    assert levels == detector.detect([*clique, *other, (3, 10), (5, 5)])
    assert {frozenset(c) for c in levels[0]} == {frozenset({1, 2, 3}), frozenset({10, 11, 12})}
    assert detector.detect([]) == []
