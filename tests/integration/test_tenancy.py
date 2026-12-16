"""Tenant isolation by PostgreSQL row level security: a tenant's documents, facts and jobs are invisible and
untouchable from another tenant, whatever the query; maintenance ('*') sees all but cannot create rows
without a tenant."""

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient

from kb.api.app import create_app
from kb.application.tenancy import ALL_TENANTS, tenant_scope
from kb.bootstrap import Container
from kb.domain.model import ParsedDocument, Principal
from kb.domain.text import TextChunk
from tests.integration.test_api import TOKENS, TokenTable, auth

pytestmark = pytest.mark.integration

ACME = Principal("acme-reader", frozenset(), frozenset({"kb.read"}), "acme")


@pytest.fixture
def acme_document(kb: Container) -> Iterator[int]:
    store = kb.store
    with tenant_scope("acme"):
        store.ensure_source("handbook", "filesystem")  # the same source id as the default tenant's
        document_id = store.save_document("handbook", ParsedDocument("tajne.md", "Tajne", "Projekt Kormoran.", ()))
        (chunk_id,) = store.apply_chunk_changes(
            document_id, {}, [TextChunk(0, "", "Projekt Kormoran rusza w 2028.", "h")], [], "d"
        )
        store.store_chunk_embeddings(kb.search._embedder.space, {chunk_id: kb.search._embedder.embed(["Kormoran"])[0]})
        nordwind, _ = store.resolve_entity("Nordwind", f"{kb.ontology.namespace}Organization", None)
        store.add_evidence(chunk_id, "x", [nordwind], [])
    yield chunk_id
    with tenant_scope("acme"):
        store.delete_missing_documents("handbook", set())
        store.prune_orphans()


def test_documents_and_entities_are_visible_only_in_their_tenant(kb: Container, acme_document: int) -> None:
    with tenant_scope("acme"):
        acme_hits = [h.chunk_id for h in kb.search.hybrid("Kormoran", ACME, 5)]
        acme_nordwind = kb.store.entities_by_label("Nordwind", 5)

    default_hits = [h.chunk_id for h in kb.search.hybrid("Kormoran", Principal("t"), 5)]
    default_nordwind = kb.store.entities_by_label("Nordwind", 5)

    assert acme_hits == [acme_document]
    assert acme_document not in default_hits
    assert len(acme_nordwind) == 1
    assert {e.id for e in acme_nordwind}.isdisjoint({e.id for e in default_nordwind})
    assert kb.store.chunk_texts([acme_document]) == []
    assert kb.store.hits([acme_document], Principal("t")) == []


def test_jobs_carry_their_tenant_and_maintenance_sees_every_tenant(kb: Container, acme_document: int) -> None:
    with tenant_scope("acme"):
        kb.queue.enqueue("tenancy_probe", {}, dedupe_key="probe")
    with tenant_scope(ALL_TENANTS):
        counted = kb.store.count_facts([f"{kb.ontology.namespace}Organization"])
    job = kb.queue.claim()
    while job is not None and job.kind != "tenancy_probe":
        with tenant_scope(job.tenant):
            kb.queue.complete(job.id)
        job = kb.queue.claim()

    assert job is not None
    assert job.tenant == "acme"
    with tenant_scope("acme"):
        kb.queue.complete(job.id)
    with tenant_scope("default"):
        default_count = kb.store.count_facts([f"{kb.ontology.namespace}Organization"])
    assert counted[f"{kb.ontology.namespace}Organization"] > default_count[f"{kb.ontology.namespace}Organization"]


def test_rows_cannot_be_created_without_a_tenant(kb: Container) -> None:
    with tenant_scope(ALL_TENANTS), pytest.raises(psycopg.errors.CheckViolation):
        kb.store.ensure_source("nowhere", "filesystem")


def test_the_api_serves_the_tenant_of_the_token(kb: Container, acme_document: int) -> None:
    TOKENS["acme"] = ACME
    try:
        with TestClient(create_app(kb, TokenTable())) as client:
            acme = client.post("/api/search", json={"query": "Kormoran"}, headers=auth("acme")).json()
            default = client.post("/api/search", json={"query": "Kormoran"}, headers=auth("reader")).json()
    finally:
        del TOKENS["acme"]

    assert [h["chunk_id"] for h in acme] == [acme_document]
    assert acme_document not in [h["chunk_id"] for h in default]
