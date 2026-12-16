import pytest

from kb.application.resolution import AUTO, EntityResolutionService
from tests.unit.fakes import NS, FakeEmbedder, FakeGraph, InMemoryKnowledgeBase

ORG = f"{NS}Organization"
PERSON = f"{NS}Person"


class Setup:
    def __init__(self, auto_merge_above: float | None = None) -> None:
        self.store = InMemoryKnowledgeBase()
        self.graph = FakeGraph()
        self.service = EntityResolutionService(
            self.store, self.store, self.graph, FakeEmbedder(), name_similarity=0.6, auto_merge_above=auto_merge_above
        )

    def entity(self, name: str, class_iri: str = ORG) -> int:
        return self.store.resolve_entity(name, class_iri, None)[0]

    def relation(self, relation: str, subject: int, obj: int) -> int:
        relation_id = self.store.upsert_relation(f"{NS}{relation}", subject, obj)
        self.store.add_evidence(1, "x", [subject, obj], [relation_id])
        self.graph.upsert([subject, obj], self.store.relation_endpoints([relation_id]))
        return relation_id


def test_similar_names_of_the_same_class_become_candidates_once() -> None:
    setup = Setup()
    nordwind = setup.entity("Nordwind Sp. z o.o.")
    short = setup.entity("Nordwind Sp z oo")
    setup.entity("Nordwind Sp. z o.o.", PERSON)
    setup.entity("Baltic Energy")

    assert setup.service.find_candidates() == 1
    assert setup.service.find_candidates() == 0
    (candidate,) = setup.service.candidates()
    assert (candidate.entity.id, candidate.target.id, candidate.reason) == (short, nordwind, "similar name")


def test_merge_moves_relations_collapses_duplicates_and_keeps_the_alias() -> None:
    setup = Setup()
    nordwind = setup.entity("Nordwind")
    duplicate = setup.entity("Nordwind Sp. z o.o.")
    anna = setup.entity("Anna Kowalska", PERSON)
    jan = setup.entity("Jan Nowak", PERSON)
    kept = setup.relation("worksFor", anna, nordwind)
    collapsed = setup.relation("worksFor", anna, duplicate)
    moved = setup.relation("worksFor", jan, duplicate)

    outcome = setup.service.merge(duplicate, nordwind, "curator")

    assert (outcome.moved_relation_ids, outcome.removed_relation_ids) == ((moved,), (collapsed,))
    assert setup.store.relations[moved].object_id == nordwind
    assert set(setup.store.relations) == {kept, moved}
    assert setup.store.resolve_entity("Nordwind Sp. z o.o.", ORG, None) == (nordwind, False)
    assert duplicate not in setup.graph.entities
    assert setup.graph.relations[moved].object_id == nordwind
    assert setup.store.merge_log == [(duplicate, nordwind, "curator")]


def test_a_relation_between_merged_entities_disappears() -> None:
    setup = Setup()
    a = setup.entity("Acme")
    b = setup.entity("Acme Group")
    loop = setup.relation("partnerOf", b, a)

    outcome = setup.service.merge(b, a, "curator")

    assert outcome.removed_relation_ids == (loop,)
    assert setup.store.relations == {}


def test_rejected_candidates_are_not_proposed_again() -> None:
    setup = Setup()
    setup.entity("Nordwind")
    setup.entity("Nordwinds")
    setup.service.find_candidates()
    (candidate,) = setup.service.candidates()

    setup.service.reject(candidate.id, "curator")

    assert setup.service.candidates() == []
    assert [c.id for c in setup.service.candidates("rejected")] == [candidate.id]
    assert setup.service.find_candidates() == 0
    with pytest.raises(KeyError):
        setup.service.reject(candidate.id, "curator")
    with pytest.raises(KeyError):
        setup.service.merge_candidate(candidate.id, "curator")


def test_merging_a_candidate_and_invalid_merges() -> None:
    setup = Setup()
    target = setup.entity("Nordwind")
    entity = setup.entity("Nordwinds")
    person = setup.entity("Nordwind", PERSON)
    setup.service.find_candidates()
    (candidate,) = setup.service.candidates()

    setup.service.merge_candidate(candidate.id, "curator")

    assert entity not in setup.store.entities_by_id
    with pytest.raises(ValueError, match="itself"):
        setup.service.merge(target, target, "curator")
    with pytest.raises(ValueError, match="classes"):
        setup.service.merge(person, target, "curator")


def test_auto_merge_above_the_threshold_only() -> None:
    setup = Setup(auto_merge_above=0.9)
    keep = setup.entity("Nordwind Sp. z o.o.")
    merged = setup.entity("Nordwind Sp. z o.o")
    setup.entity("Nordwind Service")

    setup.service.find_candidates()

    assert merged not in setup.store.entities_by_id
    assert setup.store.merge_log == [(merged, keep, AUTO)]
