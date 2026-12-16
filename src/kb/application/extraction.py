"""Knowledge extraction: chunk -> language model (restricted to the ontology) -> ontology check -> entity
resolution (SKOS concepts) -> relations with evidence -> graph projection. Rejected facts are stored for review."""

from dataclasses import dataclass

from kb.application.ports import DocumentStore, Embedder, GraphIndex, KnowledgeStore, LanguageModel
from kb.application.sources import SourcesConfig
from kb.domain.model import CheckedExtraction
from kb.domain.ontology import Ontology
from kb.domain.text import normalize_label

# Bump when the prompt, model or rules change: chunks are then re-extracted on the next run.
EXTRACTOR_VERSION = "v1"


@dataclass(frozen=True, slots=True)
class ExtractionReport:
    chunk_id: int
    skipped: bool = False
    entities: int = 0
    relations: int = 0
    rejected: int = 0


class ExtractionService:
    def __init__(
        self,
        documents: DocumentStore,
        knowledge: KnowledgeStore,
        graph: GraphIndex,
        model: LanguageModel,
        embedder: Embedder,
        ontology: Ontology,
        sources: SourcesConfig,
        model_name: str,
    ) -> None:
        self._documents = documents
        self._knowledge = knowledge
        self._graph = graph
        self._model = model
        self._embedder = embedder
        self._ontology = ontology
        self._sources = sources
        self._extractor = f"{model_name}/{EXTRACTOR_VERSION}"

    @property
    def extractor(self) -> str:
        return self._extractor

    def extract_chunk(self, chunk_id: int, profile: str = "default") -> ExtractionReport:
        if not self._sources.extraction_profiles[profile].enabled:
            return ExtractionReport(chunk_id, skipped=True)
        if self._knowledge.is_extracted(chunk_id, self._extractor):
            return ExtractionReport(chunk_id, skipped=True)
        texts = self._documents.chunk_texts([chunk_id])
        if not texts:
            return ExtractionReport(chunk_id, skipped=True)  # deleted since it was queued
        chunk = texts[0]

        scope = self._sources.ontology_for(profile, self._ontology)
        checked = scope.check(self._model.extract(f"{chunk.heading}\n\n{chunk.content}".strip(), scope))
        entities, relations = self.store_facts(chunk_id, checked, self._extractor)
        self._knowledge.save_rejections(chunk_id, self._extractor, checked.rejections)
        return ExtractionReport(chunk_id, False, entities, relations, len(checked.rejections))

    def store_facts(self, chunk_id: int, checked: CheckedExtraction, extractor: str) -> tuple[int, int]:
        """Entities (normalized to SKOS concepts), relations and their evidence in `chunk_id`, projected to the
        graph. Used by extraction and by the curator accepting a fact. Returns (entities, relations)."""
        entity_ids: dict[str, int] = {}
        created: list[int] = []
        for entity in checked.entities:
            concept = self._ontology.concept_for(entity.name, entity.class_iri)
            name = concept.pref_labels.get("pl", entity.name) if concept else entity.name
            entity_id, is_new = self._knowledge.resolve_entity(name, entity.class_iri, concept.iri if concept else None)
            entity_ids[normalize_label(entity.name)] = entity_id
            if is_new:
                created.append(entity_id)

        relation_ids = [
            self._knowledge.upsert_relation(
                fact.relation_iri,
                entity_ids[normalize_label(fact.subject)],
                entity_ids[normalize_label(fact.object)],
                fact.valid_from,
                fact.valid_to,
            )
            for fact in checked.relations
        ]
        self._knowledge.add_evidence(chunk_id, extractor, list(entity_ids.values()), relation_ids)
        self._graph.upsert(list(entity_ids.values()), self._knowledge.relation_endpoints(relation_ids))
        self._embed_entities(created)
        return len(entity_ids), len(relation_ids)

    def _embed_entities(self, entity_ids: list[int]) -> None:
        if not entity_ids:
            return
        entities = self._knowledge.entities(entity_ids)
        descriptions = [f"{e.name} ({self._ontology.label(e.class_iri)})" for e in entities]
        vectors = self._embedder.embed(descriptions)
        self._knowledge.store_entity_embeddings(
            self._embedder.space, {e.id: v for e, v in zip(entities, vectors, strict=True)}
        )
