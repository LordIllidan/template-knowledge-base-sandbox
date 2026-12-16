from dataclasses import replace

import pytest

from kb.application.curation import CurationConflictError, CurationService
from kb.application.extraction import ExtractionService
from kb.application.resolution import EntityResolutionService
from kb.application.sources import SourcesConfig
from kb.domain.model import ParsedDocument
from kb.domain.ontology import Ontology
from kb.domain.text import TextChunk
from tests.unit.fakes import (
    NS,
    FakeEmbedder,
    FakeGraph,
    FakeLanguageModel,
    InMemoryKnowledgeBase,
    extraction,
    sample_ontology,
)


class Setup:
    def __init__(self, ontology: Ontology | None = None) -> None:
        self.store = InMemoryKnowledgeBase()
        self.graph = FakeGraph()
        self.model = FakeLanguageModel()
        ontology = ontology or sample_ontology()
        self.extraction = ExtractionService(
            self.store, self.store, self.graph, self.model, FakeEmbedder(), ontology, SourcesConfig(), "fake"
        )
        self.resolution = EntityResolutionService(self.store, self.store, self.graph, FakeEmbedder())
        self.curation = CurationService(self.store, self.extraction, self.resolution, ontology)

    def extract_wrong_direction(self) -> int:
        """`worksFor` from an organization to a person: the sample ontology rejects it."""
        document_id = self.store.save_document("s", ParsedDocument("a.md", "a", "Acme zatrudnia Annę."))
        chunk_id = self.store.apply_chunk_changes(
            document_id, {}, [TextChunk(0, "", "Acme zatrudnia Annę.", "h")], [], "h"
        )[0]
        self.model.extractions["Acme"] = extraction(
            [("Anna", "Person"), ("Acme", "Organization")], [("Acme", "worksFor", "Anna")]
        )
        self.extraction.extract_chunk(chunk_id)
        (fact,) = self.curation.rejected_facts()
        return fact.id


def test_rejected_facts_keep_the_extraction_that_produced_them() -> None:
    setup = Setup()
    fact_id = setup.extract_wrong_direction()

    fact = setup.store.rejected[fact_id]
    assert [(e.name, e.class_iri) for e in fact.fact.entities] == [
        ("Acme", f"{NS}Organization"),
        ("Anna", f"{NS}Person"),
    ]
    assert [(r.subject, r.object) for r in fact.fact.relations] == [("Acme", "Anna")]
    assert "worksFor goes from Person to Organization" in fact.reason


def test_a_curator_cannot_accept_what_the_ontology_still_rejects() -> None:
    setup = Setup()
    fact_id = setup.extract_wrong_direction()

    with pytest.raises(CurationConflictError, match="still rejects"):
        setup.curation.accept(fact_id, "ewa")

    assert setup.store.rejected[fact_id].status == "open"
    assert setup.store.curation_log == []


def test_accepting_after_the_ontology_changed_stores_the_fact_with_curator_evidence() -> None:
    ontology = sample_ontology()
    works_for = ontology.relations[f"{NS}worksFor"]
    relations = {**ontology.relations, works_for.iri: replace(works_for, symmetric=True)}
    changed = Ontology(ontology.namespace, ontology.classes, relations, ontology.concepts)
    setup = Setup()
    fact_id = setup.extract_wrong_direction()
    setup.curation = CurationService(setup.store, setup.extraction, setup.resolution, changed)

    assert setup.curation.accept(fact_id, "ewa") == (2, 1)

    relation = next(iter(setup.store.relations.values()))
    assert relation.relation_iri == f"{NS}worksFor"
    assert {e.extractor for e in setup.store.evidence} == {"fake/v1", "curator:ewa"}
    assert setup.store.rejected[fact_id].status == "accepted"
    assert setup.store.curation_log == [("ewa", "accepted", f"rejected_fact:{fact_id}")]
    with pytest.raises(KeyError):
        setup.curation.accept(fact_id, "ewa")


def test_dismissed_facts_leave_the_queue() -> None:
    setup = Setup()
    fact_id = setup.extract_wrong_direction()

    setup.curation.dismiss(fact_id, "ewa")

    assert setup.curation.queue().rejected_facts == []
    assert [f.id for f in setup.curation.rejected_facts("dismissed")] == [fact_id]
    with pytest.raises(KeyError):
        setup.curation.dismiss(fact_id, "ewa")


def test_merge_decisions_are_logged_with_the_curator() -> None:
    setup = Setup()
    setup.store.resolve_entity("Nordwind", f"{NS}Organization", None)
    setup.store.resolve_entity("Nordwinds", f"{NS}Organization", None)
    setup.store.resolve_entity("Acme", f"{NS}Organization", None)
    setup.store.resolve_entity("Acmes", f"{NS}Organization", None)
    setup.resolution.find_candidates()
    first, second = setup.curation.queue().merge_candidates

    setup.curation.merge(first.id, "ewa")
    setup.curation.reject_merge(second.id, "ewa")

    assert [action for _, action, _ in setup.store.curation_log] == ["merge", "reject_merge"]
    assert setup.curation.queue().merge_candidates == []
