"""End to end over the sample corpus: ingestion, extraction, hybrid search, graph, ACL, SHACL."""

import pytest

from kb.bootstrap import Container, make_embedder
from kb.domain.model import Principal
from kb.domain.ontology import local_name
from kb.infrastructure.ontology_rdf import knowledge_graph, shacl_report
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

EVERYONE = Principal("tester")
MANAGER = Principal("manager", frozenset({"management"}))


def documents(kb: Container, query: str, principal: Principal = EVERYONE) -> list[str]:
    return list(dict.fromkeys(hit.document_uri for hit in kb.search.hybrid(query, principal, 5)))


def test_corpus_is_chunked_embedded_and_extracted(kb: Container) -> None:
    entities, relations = kb.store.facts()

    assert {e.name for e in entities} >= {"Nordwind Sp. z o.o.", "Anna Kowalska", "Aura 12", "RODO", "Gdańsk"}
    assert {local_name(r.relation_iri) for r in relations} >= {"worksFor", "manufactures", "compliesWith"}
    assert kb.store.chunks_without_embedding(make_embedder(kb.settings).space, 10) == []


def test_names_are_normalized_to_one_entity_per_concept(kb: Container) -> None:
    entities, _ = kb.store.facts()

    nordwind = [e for e in entities if e.name.startswith("Nordwind Sp")]
    assert len(nordwind) == 1
    assert nordwind[0].concept_iri is not None


def test_hybrid_search_finds_the_document_answering_the_question(kb: Container) -> None:
    assert documents(kb, "Jak długa jest gwarancja na pompę ciepła?")[0] == "gwarancja.md"
    assert documents(kb, "Gdzie ma siedzibę Nordwind?")[0] == "o-firmie.md"


def test_ontology_synonyms_find_documents_using_another_name(kb: Container) -> None:
    assert "zgodnosc.md" in documents(kb, "GDPR")


def test_documents_outside_the_callers_groups_are_never_returned(kb: Container) -> None:
    assert "plan-2027.md" not in documents(kb, "plan rozwoju 2027 Aura 30")
    assert documents(kb, "plan rozwoju 2027 Aura 30", MANAGER)[0] == "plan-2027.md"


def test_graph_expansion_returns_facts_with_evidence(kb: Container) -> None:
    graph = kb.search.expand(EVERYONE, query="Anna Kowalska", hops=2)

    names = {e.name for e in graph.entities}
    assert {"Anna Kowalska", "Nordwind Sp. z o.o."} <= names
    assert all(r.evidence_chunk_ids for r in graph.relations)
    assert {h.document_uri for h in graph.evidence} >= {"zespol.md"}


def test_graph_hides_facts_proven_only_by_restricted_documents(kb: Container) -> None:
    everyone = {e.name for e in kb.search.expand(EVERYONE, query="Nordwind", hops=1).entities}
    manager = {e.name for e in kb.search.expand(MANAGER, query="Nordwind", hops=1).entities}

    assert "Aura 30" not in everyone
    assert "Aura 30" in manager


def test_paths_connect_a_person_with_a_product(kb: Container) -> None:
    anna = kb.store.entities_by_label("Anna Kowalska", 1)[0]
    aura = kb.store.entities_by_label("Aura 12", 1)[0]

    paths = kb.search.paths(EVERYONE, anna.id, aura.id, max_hops=3)

    assert paths
    assert len(paths[0].relations) == 2


def test_typed_traversal_follows_only_the_requested_relations(kb: Container) -> None:
    complies = f"{kb.ontology.namespace}compliesWith"

    graph = kb.search.expand(EVERYONE, query="Aura 12", hops=2, relation_iris=[complies])

    assert {local_name(r.relation_iri) for r in graph.relations} == {"compliesWith"}


def test_answer_is_grounded_in_cited_chunks(kb: Container) -> None:
    answer = kb.answering.answer("Jak długa jest gwarancja?", EVERYONE)

    assert answer.grounded
    assert answer.citations[0].document_uri == "gwarancja.md"


def test_stored_graph_conforms_to_the_shacl_shapes(kb: Container) -> None:
    entities, relations = kb.store.facts()

    conforms, report = shacl_report(ROOT / "ontology", knowledge_graph(entities, relations))

    assert conforms, report


def test_graph_projection_can_be_rebuilt_from_the_tables(kb: Container) -> None:
    before = kb.graph.neighbourhood([kb.store.entities_by_label("Anna Kowalska", 1)[0].id], 2, [])

    assert kb.graph.rebuild() == len(kb.store.facts()[1])
    after = kb.graph.neighbourhood([kb.store.entities_by_label("Anna Kowalska", 1)[0].id], 2, [])
    assert sorted(after) == sorted(before)


def test_entity_merge_rewires_tables_aliases_and_graph(kb: Container) -> None:
    ns = kb.ontology.namespace
    store = kb.store
    target, _ = store.resolve_entity("Zetex Polska Sp. z o.o.", f"{ns}Organization", None)
    duplicate, _ = store.resolve_entity("Zetex Polska Sp z oo", f"{ns}Organization", None)
    person, _ = store.resolve_entity("Ewa Testowa", f"{ns}Person", None)
    relation = store.upsert_relation(f"{ns}worksFor", person, duplicate)
    kb.graph.upsert([target, duplicate, person], store.relation_endpoints([relation]))

    kb.resolution.find_candidates()
    candidate = next(c for c in kb.resolution.candidates(limit=500) if c.entity.id == duplicate)
    outcome = kb.resolution.merge_candidate(candidate.id, "test")

    assert candidate.target.id == target
    assert outcome.moved_relation_ids == (relation,)
    assert store.resolve_entity("Zetex Polska Sp z oo", f"{ns}Organization", None) == (target, False)
    assert store.entities([duplicate]) == []
    assert relation in kb.graph.neighbourhood([target], 1, [])
    relations, entities = store.prune_orphans()  # no evidence: the test's facts go away
    kb.graph.delete(relations, entities)


def test_global_answers_come_from_visible_community_summaries(kb: Container) -> None:
    report = kb.communities.refresh()
    public = {c.id for c in kb.communities.visible(EVERYONE)}
    everything = {c.id for c in kb.communities.visible(MANAGER)}

    answer = kb.answering.answer("Jakie są główne obszary działalności firmy?", MANAGER, "auto")

    assert report.communities >= 1
    assert public <= everything
    assert answer.grounded
    assert all(c.document_uri.startswith("community:") for c in answer.citations)
