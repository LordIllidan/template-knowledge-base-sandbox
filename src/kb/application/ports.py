"""Ports: what the use cases need from the outside world. Infrastructure implements them; unit tests use the
in-memory fakes in tests/unit/fakes.py."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol

from kb.domain.model import (
    Community,
    EntityView,
    Extraction,
    Judgement,
    MergeCandidate,
    MergeOutcome,
    ParsedDocument,
    Principal,
    RejectedFact,
    Rejection,
    RelationView,
    SearchHit,
)
from kb.domain.ontology import Ontology
from kb.domain.ontology_versions import OntologySnapshot
from kb.domain.text import TextChunk


@dataclass(frozen=True, slots=True)
class RawDocument:
    uri: str
    media_type: str
    content: bytes
    acl: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EmbeddingSpace:
    """One embedding model + dimension. Spaces live side by side so a model change is a blue/green switch."""

    name: str
    model: str
    dimensions: int


@dataclass(frozen=True, slots=True)
class StoredChunk:
    id: int
    ordinal: int
    content_hash: str
    context_version: str = ""


@dataclass(frozen=True, slots=True)
class ChunkText:
    id: int
    document_uri: str
    heading: str
    content: str
    context: str = ""


@dataclass(frozen=True, slots=True)
class AnswerDraft:
    text: str
    cited_chunk_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Job:
    id: int
    kind: str
    payload: Mapping[str, Any]
    attempts: int
    tenant: str = "default"


class Clock(Protocol):
    def now(self) -> datetime: ...


class Connector(Protocol):
    """Lists and loads the items of one source (files, web pages, objects)."""

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]: ...


class Parser(Protocol):
    def parse(self, raw: RawDocument) -> ParsedDocument: ...


class Embedder(Protocol):
    @property
    def space(self) -> EmbeddingSpace: ...

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class LanguageModel(Protocol):
    def extract(self, text: str, ontology: Ontology) -> Extraction:
        """Entities and relations of `text`, restricted to the classes and relations of `ontology`."""
        ...

    def answer(self, question: str, contexts: Sequence[SearchHit]) -> AnswerDraft:
        """An answer that cites the chunk ids it is based on."""
        ...


class ChunkContextualizer(Protocol):
    @property
    def version(self) -> str:
        """Identifies prompt + model: chunks contextualized by another version are redone."""
        ...

    def contexts(self, title: str, document: str, chunks: Sequence[str]) -> list[str]:
        """For each chunk, a short text situating it in the document (aligned with `chunks`)."""
        ...


class Reranker(Protocol):
    def scores(self, query: str, passages: Sequence[str]) -> list[float]:
        """Relevance of each passage to the query (higher = better), aligned with `passages`."""
        ...


class EntityResolutionStore(Protocol):
    def similar_entity_names(self, min_similarity: float, limit: int) -> list[tuple[int, int, float]]:
        """(entity_id, target_id, similarity) of same-class entities with similar names, target_id < entity_id,
        excluding pairs already proposed and entities tied to different concepts."""
        ...

    def similar_entity_vectors(
        self, space: EmbeddingSpace, min_similarity: float, limit: int
    ) -> list[tuple[int, int, float]]:
        """Like `similar_entity_names`, by the cosine similarity of the entity embeddings."""
        ...

    def add_merge_candidates(self, candidates: Sequence[tuple[int, int, float, str]]) -> int:
        """Store (entity_id, target_id, score, reason) proposals; existing pairs are kept. Returns the new ones."""
        ...

    def merge_candidates(self, status: str, limit: int, offset: int = 0) -> list[MergeCandidate]: ...

    def merge_candidate(self, candidate_id: int) -> MergeCandidate | None: ...

    def reject_merge_candidate(self, candidate_id: int, decided_by: str) -> bool: ...

    def merge_entities(
        self, entity_id: int, target_id: int, decided_by: str, *, across_classes: bool = False
    ) -> MergeOutcome:
        """Move relations, evidence, aliases and the concept of `entity_id` to `target_id`, delete it, log it.
        `across_classes` only for an ontology migration renaming the class of `entity_id` to the target's."""
        ...


class OntologyStore(Protocol):
    def latest_snapshot(self) -> OntologySnapshot | None: ...

    def save_snapshot(self, snapshot: OntologySnapshot) -> None: ...

    def count_facts(self, type_iris: Sequence[str]) -> dict[str, int]:
        """Entities per class IRI and relations per relation IRI (only the given ones)."""
        ...

    def rename_class(self, old: str, new: str) -> list[tuple[int, int]]:
        """Move entities to the new class; (entity, existing) pairs that collide with an entity of the same
        name in the new class are returned for merging."""
        ...

    def rename_relation(self, old: str, new: str) -> None:
        """Move relations to the new type; duplicates collapse with their evidence."""
        ...

    def retire_types(self, class_iris: Sequence[str], relation_iris: Sequence[str], reason: str) -> list[int]:
        """Turn the facts of removed types into rejected facts (for the curator), delete them, and return the
        chunks that proved them."""
        ...

    def forget_extractions(self, chunk_ids: Sequence[int]) -> None:
        """Mark chunks as not extracted, so the worker's backfill extracts them again."""
        ...


class RateLimiter(Protocol):
    def acquire(self, subject: str, bucket: str, capacity: int, per_second: float) -> float:
        """Take one token from the (subject, bucket) bucket refilled at `per_second` up to `capacity`: 0.0 when
        allowed, otherwise the seconds until a token is available."""
        ...


class AuditLog(Protocol):
    def record(self, subject: str, action: str, target: str, query_hash: str | None, query: str | None) -> None: ...

    def prune(self, older_than_days: int) -> int: ...


class CommunityDetector(Protocol):
    def detect(self, edges: Sequence[tuple[int, int]]) -> list[list[set[int]]]:
        """Communities of entity ids per level, finest first (at most a few levels)."""
        ...


class CommunitySummarizer(Protocol):
    @property
    def version(self) -> str: ...

    def summarize(self, facts: Sequence[str]) -> tuple[str, str]:
        """(title, summary) of a community described by its facts ("subject — relation — object")."""
        ...


class CommunityStore(Protocol):
    def all_relations(self) -> list[RelationView]: ...

    def evidence_chunks(self, relation_ids: Sequence[int]) -> dict[int, tuple[int, ...]]: ...

    def has_community(self, level: int, key: str) -> bool: ...

    def save_community(self, community: Community) -> None: ...

    def delete_communities_except(self, level: int, keys: Sequence[str]) -> None: ...

    def communities(self, level: int) -> list[Community]: ...


class CurationStore(Protocol):
    def rejected_facts(self, status: str, limit: int, offset: int = 0) -> list[RejectedFact]: ...

    def rejected_fact(self, fact_id: int) -> RejectedFact | None: ...

    def decide_rejected_fact(self, fact_id: int, status: str, curator: str) -> bool:
        """Close an open rejected fact as accepted or dismissed; False when it is not open."""
        ...

    def log_curation(self, curator: str, action: str, target: str, detail: Mapping[str, Any]) -> None: ...


class AnswerJudge(Protocol):
    def judge(self, question: str, expected: str, answer: str, sources: Sequence[SearchHit]) -> Judgement:
        """Scores of `answer` against the `expected` answer and the `sources` it cites."""
        ...


class DocumentStore(Protocol):
    def ensure_source(self, source_id: str, connector: str) -> None: ...

    def document_hash(self, source_id: str, uri: str) -> str | None:
        """Content hash of the live document, None when it does not exist (or was deleted)."""
        ...

    def save_document(self, source_id: str, document: ParsedDocument) -> int:
        """Create or update the document's metadata; its content hash is set by apply_chunk_changes."""
        ...

    def chunks_of(self, document_id: int) -> list[StoredChunk]: ...

    def apply_chunk_changes(
        self,
        document_id: int,
        keep: Mapping[int, int],
        insert: Sequence[TextChunk],
        delete: Sequence[int],
        content_hash: str,
    ) -> list[int]:
        """In one transaction: renumber kept chunks (id -> ordinal), delete removed ones, insert new ones and
        record the content hash (so a crash never leaves a document marked current with stale chunks)."""
        ...

    def delete_missing_documents(self, source_id: str, seen_uris: set[str]) -> int: ...

    def chunk_texts(self, chunk_ids: Sequence[int]) -> list[ChunkText]: ...

    def store_chunk_embeddings(self, space: EmbeddingSpace, vectors: Mapping[int, Sequence[float]]) -> None: ...

    def set_chunk_contexts(self, contexts: Mapping[int, str], version: str) -> None: ...

    def chunks_without_embedding(self, space: EmbeddingSpace, limit: int) -> list[ChunkText]: ...

    def chunks_not_extracted(self, extractor: str, limit: int) -> list[tuple[int, str]]:
        """(chunk id, source id) of live chunks without an extraction run by `extractor`."""
        ...


class KnowledgeStore(Protocol):
    def is_extracted(self, chunk_id: int, extractor: str) -> bool: ...

    def resolve_entity(self, name: str, class_iri: str, concept_iri: str | None) -> tuple[int, bool]:
        """Id of the matching entity (same class and normalized name or concept), creating it if needed;
        the flag says whether it was created."""
        ...

    def upsert_relation(
        self,
        relation_iri: str,
        subject_id: int,
        object_id: int,
        valid_from: date | None = None,
        valid_to: date | None = None,
    ) -> int: ...

    def add_evidence(
        self, chunk_id: int, extractor: str, entity_ids: Sequence[int], relation_ids: Sequence[int]
    ) -> None: ...

    def save_rejections(self, chunk_id: int, extractor: str, rejections: Sequence[Rejection]) -> None: ...

    def prune_orphans(self) -> tuple[list[int], list[int]]:
        """Delete relations and entities no chunk proves any more; returns (relation ids, entity ids)."""
        ...

    def relation_endpoints(self, relation_ids: Sequence[int]) -> list[RelationView]: ...

    def store_entity_embeddings(self, space: EmbeddingSpace, vectors: Mapping[int, Sequence[float]]) -> None: ...

    def entities(self, entity_ids: Sequence[int]) -> list[EntityView]: ...

    def entities_by_label(self, label: str, limit: int) -> list[EntityView]:
        """Entities whose normalized name or concept label is similar to `label` (trigram)."""
        ...


class SearchIndex(Protocol):
    def text_search(self, terms: Sequence[str], principal: Principal, limit: int) -> list[int]:
        """Chunks containing any of the terms (a multi-word term as a phrase), best first."""
        ...

    def vector_search(
        self, space: EmbeddingSpace, vector: Sequence[float], principal: Principal, limit: int
    ) -> list[int]: ...

    def entity_vector_search(self, space: EmbeddingSpace, vector: Sequence[float], limit: int) -> list[int]: ...

    def hits(self, chunk_ids: Sequence[int], principal: Principal) -> list[SearchHit]:
        """Chunks as hits in the given order, without the ones the principal may not see."""
        ...

    def visible_relations(self, relation_ids: Sequence[int], principal: Principal) -> list[RelationView]:
        """Relations with the chunks that prove them; a relation without visible evidence is left out."""
        ...

    def visible_entities(self, entity_ids: Sequence[int], principal: Principal) -> list[int]:
        """The entities (in the given order) that at least one chunk visible to the principal proves: the
        name of an entity known only from restricted documents is itself restricted."""
        ...


class GraphIndex(Protocol):
    """Projection of entities and relations to the property graph (Apache AGE) for traversals."""

    def upsert(self, entity_ids: Sequence[int], relations: Sequence[RelationView]) -> None: ...

    def delete(self, relation_ids: Sequence[int], entity_ids: Sequence[int]) -> None: ...

    def neighbourhood(self, seed_ids: Sequence[int], hops: int, relation_iris: Sequence[str]) -> list[int]:
        """Relation ids on paths of up to `hops` edges from the seeds (only the given types, if any)."""
        ...

    def paths(self, from_id: int, to_id: int, max_hops: int, limit: int) -> list[list[int]]: ...

    def rebuild(self) -> int: ...


class JobQueue(Protocol):
    def enqueue(self, kind: str, payload: Mapping[str, Any], dedupe_key: str | None = None) -> None: ...

    def claim(self) -> Job | None: ...

    def complete(self, job_id: int) -> None: ...

    def fail(self, job_id: int, error: str) -> None: ...

    def last_enqueued(self, kind: str, dedupe_key: str) -> datetime | None: ...

    def stats(self) -> tuple[int, float]:
        """(jobs waiting, age in seconds of the oldest waiting job; 0 when none)."""
        ...
