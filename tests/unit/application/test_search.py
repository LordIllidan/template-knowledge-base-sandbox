from datetime import date

import pytest

from kb.application.search import SearchService
from kb.domain.model import ParsedDocument, Principal
from kb.domain.text import TextChunk
from tests.unit.fakes import NS, FakeEmbedder, FakeGraph, FakeReranker, InMemoryKnowledgeBase, sample_ontology

EVERYONE = Principal("u")
MANAGER = Principal("m", frozenset({"management"}))


class Setup:
    def __init__(self, reranker: FakeReranker | None = None) -> None:
        self.store = InMemoryKnowledgeBase()
        self.graph = FakeGraph()
        self.embedder = FakeEmbedder()
        self.service = SearchService(
            self.store, self.store, self.graph, self.embedder, sample_ontology(), reranker, rerank_candidates=10
        )

    def document(self, uri: str, text: str, acl: tuple[str, ...] = ()) -> int:
        document_id = self.store.save_document("s", ParsedDocument(uri, uri, text, acl))
        chunk_id = self.store.apply_chunk_changes(document_id, {}, [TextChunk(0, "", text, uri)], [], uri)[0]
        self.store.store_chunk_embeddings(self.embedder.space, {chunk_id: self.embedder.embed([text])[0]})
        return chunk_id

    def fact(self, subject: str, relation: str, obj: str, chunk_id: int, classes: tuple[str, str]) -> int:
        s, _ = self.store.resolve_entity(subject, f"{NS}{classes[0]}", None)
        o, _ = self.store.resolve_entity(obj, f"{NS}{classes[1]}", None)
        r = self.store.upsert_relation(f"{NS}{relation}", s, o)
        self.store.add_evidence(chunk_id, "x", [s, o], [r])
        self.graph.upsert([s, o], self.store.relation_endpoints([r]))
        return r


def test_hybrid_search_fuses_text_and_vector_rankings() -> None:
    setup = Setup()
    setup.document("gwarancja.md", "Gwarancja na pompy ciepła trwa pięć lat.")
    setup.document("serwis.md", "Serwis przyjeżdża w 48 godzin.")

    hits = setup.service.hybrid("Jak długa jest gwarancja?", EVERYONE, k=5)

    assert hits[0].document_uri == "gwarancja.md"
    assert "text" in hits[0].channels
    assert hits[0].score > 0


def test_hybrid_search_expands_queries_with_ontology_synonyms() -> None:
    setup = Setup()
    setup.document("pompy.md", "Oferujemy pompa ciepła Aura.")

    hits = setup.service.hybrid("urządzenie grzewcze", EVERYONE, k=5)

    assert [h.document_uri for h in hits if "text" in h.channels] == ["pompy.md"]


def test_search_never_returns_documents_outside_the_callers_groups() -> None:
    setup = Setup()
    setup.document("plan.md", "Plan rozwoju na 2027 rok.", acl=("management",))

    assert setup.service.hybrid("plan rozwoju", EVERYONE) == []
    assert [h.document_uri for h in setup.service.hybrid("plan rozwoju", MANAGER)] == ["plan.md"]


def test_blank_query_returns_nothing() -> None:
    assert Setup().service.hybrid("   ", EVERYONE) == []


def test_expand_returns_neighbourhood_with_evidence() -> None:
    setup = Setup()
    chunk = setup.document("zespol.md", "Anna pracuje dla Acme. Acme produkuje Aurę.")
    setup.fact("Anna", "worksFor", "Acme", chunk, ("Person", "Organization"))
    setup.fact("Acme", "manufactures", "Aura", chunk, ("Organization", "Product"))

    one_hop = setup.service.expand(EVERYONE, query="Anna", hops=1)
    two_hops = setup.service.expand(EVERYONE, query="Anna", hops=2)

    assert [s.name for s in one_hop.seeds] == ["Anna"]
    assert len(one_hop.relations) == 1
    assert {e.name for e in two_hops.entities} == {"Anna", "Acme", "Aura"}
    assert [h.chunk_id for h in two_hops.evidence] == [chunk]


def test_expand_follows_only_requested_relation_types() -> None:
    setup = Setup()
    chunk = setup.document("a.md", "Anna pracuje dla Acme. Acme produkuje Aurę.")
    setup.fact("Anna", "worksFor", "Acme", chunk, ("Person", "Organization"))
    setup.fact("Acme", "manufactures", "Aura", chunk, ("Organization", "Product"))

    graph = setup.service.expand(EVERYONE, query="Acme", hops=1, relation_iris=[f"{NS}manufactures"])

    assert [r.relation_iri for r in graph.relations] == [f"{NS}manufactures"]


def test_expand_hides_relations_and_entities_known_only_from_invisible_documents() -> None:
    setup = Setup()
    chunk = setup.document("tajne.md", "Anna pracuje dla Acme.", acl=("management",))
    setup.fact("Anna", "worksFor", "Acme", chunk, ("Person", "Organization"))
    anna = setup.store.entities_by_label("Anna", 1)[0].id

    hidden = setup.service.expand(EVERYONE, query="Anna")
    by_id = setup.service.expand(EVERYONE, entity_ids=[anna])

    assert (hidden.seeds, hidden.entities, hidden.relations) == ((), (), ())
    assert by_id.seeds == ()
    assert len(setup.service.expand(MANAGER, query="Anna").relations) == 1
    assert setup.service.paths(EVERYONE, anna, anna + 1) == []


@pytest.mark.parametrize(("hops", "relations"), [(0, []), (4, []), (1, ["https://example.org/test#owns"])])
def test_expand_rejects_invalid_requests(hops: int, relations: list[str]) -> None:
    with pytest.raises(ValueError, match=r"hops|unknown relation"):
        Setup().service.expand(EVERYONE, query="x", hops=hops, relation_iris=relations)


def test_paths_connect_two_entities_shortest_first() -> None:
    setup = Setup()
    chunk = setup.document("a.md", "Anna pracuje dla Acme. Acme produkuje Aurę.")
    setup.fact("Anna", "worksFor", "Acme", chunk, ("Person", "Organization"))
    setup.fact("Acme", "manufactures", "Aura", chunk, ("Organization", "Product"))
    anna = setup.store.entities_by_label("Anna", 1)[0].id
    aura = setup.store.entities_by_label("Aura", 1)[0].id

    paths = setup.service.paths(EVERYONE, anna, aura)

    assert [len(p.relations) for p in paths] == [2]
    with pytest.raises(ValueError, match="max_hops"):
        setup.service.paths(EVERYONE, anna, aura, max_hops=9)


def test_reranker_reorders_the_fused_candidates() -> None:
    reranker = FakeReranker(favourite=("sprężarkę",))
    setup = Setup(reranker)
    setup.document("gwarancja.md", "Gwarancja na pompy ciepła trwa pięć lat.")
    setup.document("sprezarka.md", "Gwarancja na sprężarkę trwa siedem lat.")

    fused = setup.service.hybrid("gwarancja pompy", EVERYONE, k=2, rerank=False)
    reranked = setup.service.hybrid("gwarancja pompy", EVERYONE, k=1)

    assert fused[0].document_uri == "gwarancja.md"
    assert [h.document_uri for h in reranked] == ["sprezarka.md"]
    assert reranked[0].score == 1.0
    assert reranked[0].channels[-1] == "rerank"
    assert setup.service.reranks


def test_reranker_sees_only_chunks_the_caller_may_read() -> None:
    reranker = FakeReranker(favourite=("plan",))
    setup = Setup(reranker)
    setup.document("plan.md", "Plan rozwoju na 2027 rok.", acl=("management",))
    setup.document("publiczny.md", "Publiczny plan wydarzeń.")

    hits = setup.service.hybrid("plan", EVERYONE)

    assert [h.document_uri for h in hits] == ["publiczny.md"]
    assert all("2027" not in passage for passage in reranker.seen)


def test_as_of_keeps_only_relations_valid_that_day() -> None:
    setup = Setup()
    chunk = setup.document("zespol.md", "Anna pracowała w Acme w latach 2019-2021, od 2023 w Beta.")
    s, _ = setup.store.resolve_entity("Anna", f"{NS}Person", None)
    acme, _ = setup.store.resolve_entity("Acme", f"{NS}Organization", None)
    beta, _ = setup.store.resolve_entity("Beta", f"{NS}Organization", None)
    past = setup.store.upsert_relation(f"{NS}worksFor", s, acme, date(2019, 1, 1), date(2021, 12, 31))
    now = setup.store.upsert_relation(f"{NS}worksFor", s, beta, date(2023, 1, 1))
    setup.store.add_evidence(chunk, "x", [s, acme, beta], [past, now])
    setup.graph.upsert([s, acme, beta], setup.store.relation_endpoints([past, now]))

    in_2020 = setup.service.expand(EVERYONE, entity_ids=[s], hops=1, as_of=date(2020, 6, 1))
    in_2024 = setup.service.paths(EVERYONE, s, beta, as_of=date(2024, 1, 1))
    always = setup.service.expand(EVERYONE, entity_ids=[s], hops=1)

    assert [r.id for r in in_2020.relations] == [past]
    assert [[r.id for r in g.relations] for g in in_2024] == [[now]]
    assert {r.id for r in always.relations} == {past, now}
