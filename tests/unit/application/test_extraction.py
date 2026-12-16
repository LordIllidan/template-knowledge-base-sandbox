from kb.application.extraction import ExtractionService
from kb.application.sources import ExtractionProfile, SourcesConfig
from kb.domain.model import Extraction, ParsedDocument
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
    def __init__(self, profiles: dict[str, ExtractionProfile] | None = None) -> None:
        self.store = InMemoryKnowledgeBase()
        self.graph = FakeGraph()
        self.model = FakeLanguageModel()
        sources = SourcesConfig(extraction_profiles=profiles or {"default": ExtractionProfile()})
        self.service = ExtractionService(
            self.store, self.store, self.graph, self.model, FakeEmbedder(), sample_ontology(), sources, "fake"
        )

    def chunk(self, text: str) -> int:
        document_id = self.store.save_document("s", ParsedDocument(text, "t", text))
        return self.store.apply_chunk_changes(document_id, {}, [TextChunk(0, "", text, text)], [], "h")[0]

    def respond(self, needle: str, result: Extraction) -> None:
        self.model.extractions[needle] = result


def test_facts_are_stored_with_evidence_and_projected_to_the_graph() -> None:
    setup = Setup()
    chunk_id = setup.chunk("Anna pracuje dla Acme.")
    setup.respond("Anna", extraction([("Anna", "Person"), ("Acme", "Organization")], [("Anna", "worksFor", "Acme")]))

    report = setup.service.extract_chunk(chunk_id)

    assert (report.entities, report.relations, report.rejected) == (2, 1, 0)
    relation = next(iter(setup.store.relations.values()))
    assert relation.relation_iri == f"{NS}worksFor"
    assert relation.id in setup.graph.relations
    assert {e.chunk_id for e in setup.store.evidence} == {chunk_id}


def test_names_are_normalized_to_skos_concepts() -> None:
    setup = Setup()
    first = setup.chunk("Produkt X jest zgodny z GDPR.")
    second = setup.chunk("Produkt Y spełnia RODO.")
    setup.respond("GDPR", extraction([("GDPR", "Regulation")]))
    setup.respond("RODO", extraction([("rodo", "Regulation")]))

    setup.service.extract_chunk(first)
    setup.service.extract_chunk(second)

    regulations = list(setup.store.entities_by_id.values())
    assert [(e.name, e.concept_iri) for e in regulations] == [("RODO", f"{NS}GDPR")]


def test_rejected_facts_are_kept_for_review_not_stored() -> None:
    setup = Setup()
    chunk_id = setup.chunk("Acme zatrudnia Annę.")
    setup.respond("Acme", extraction([("Anna", "Person"), ("Acme", "Organization")], [("Acme", "worksFor", "Anna")]))

    report = setup.service.extract_chunk(chunk_id)

    assert report.rejected == 1
    assert setup.store.relations == {}
    assert setup.store.rejections[0][0] == chunk_id


def test_extracted_chunks_are_not_sent_to_the_model_again() -> None:
    setup = Setup()
    chunk_id = setup.chunk("Tekst.")
    setup.service.extract_chunk(chunk_id)

    report = setup.service.extract_chunk(chunk_id)

    assert report.skipped
    assert len(setup.model.extracted) == 1


def test_deleted_chunks_and_disabled_profiles_are_skipped() -> None:
    setup = Setup({"default": ExtractionProfile(), "off": ExtractionProfile(enabled=False)})
    chunk_id = setup.chunk("Tekst.")

    assert setup.service.extract_chunk(999).skipped
    assert setup.service.extract_chunk(chunk_id, "off").skipped
    assert setup.model.extracted == []


def test_profile_limits_what_the_model_may_extract() -> None:
    setup = Setup({"default": ExtractionProfile(classes=("Person", "Organization", "Agent"), relations=("worksFor",))})
    chunk_id = setup.chunk("Acme produkuje Aurę.")
    setup.respond(
        "Acme", extraction([("Acme", "Organization"), ("Aura", "Product")], [("Acme", "manufactures", "Aura")])
    )

    report = setup.service.extract_chunk(chunk_id)

    assert (report.entities, report.relations, report.rejected) == (1, 0, 2)


def test_extractor_names_model_and_version() -> None:
    assert Setup().service.extractor == "fake/v1"
