"""Core values shared by the layers. Immutable and free of I/O."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True, slots=True)
class Principal:
    """Caller of the API or MCP server. Documents with an ACL are visible only to members of a listed group."""

    subject: str
    groups: frozenset[str] = frozenset()
    scopes: frozenset[str] = frozenset()
    tenant: str = "default"

    def can_see(self, acl: tuple[str, ...]) -> bool:
        return not acl or bool(self.groups.intersection(acl))


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    """A source item converted to Markdown, ready for chunking."""

    uri: str
    title: str
    text: str
    acl: tuple[str, ...] = ()
    metadata: Mapping[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True)
class ExtractedEntity:
    name: str
    class_iri: str


@dataclass(frozen=True, slots=True)
class ExtractedRelation:
    """A fact between two entities of the same extraction, referred to by name."""

    subject: str
    relation_iri: str
    object: str
    # Validity period of temporal relations (ontology: kbs:temporal), ISO dates; None = unknown/open.
    valid_from: date | None = None
    valid_to: date | None = None


@dataclass(frozen=True, slots=True)
class Extraction:
    entities: tuple[ExtractedEntity, ...] = ()
    relations: tuple[ExtractedRelation, ...] = ()


@dataclass(frozen=True, slots=True)
class Rejection:
    """A fact the ontology does not allow; kept for human review instead of entering the graph. `fact` is the
    part of the extraction that produced it, so a curator can accept it once the ontology allows it."""

    item: str
    reason: str
    fact: Extraction = Extraction()


@dataclass(frozen=True, slots=True)
class CheckedExtraction:
    entities: tuple[ExtractedEntity, ...]
    relations: tuple[ExtractedRelation, ...]
    rejections: tuple[Rejection, ...]


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: int
    document_uri: str
    title: str
    heading: str
    content: str
    score: float
    channels: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EntityView:
    id: int
    name: str
    class_iri: str
    concept_iri: str | None = None


@dataclass(frozen=True, slots=True)
class RelationView:
    id: int
    relation_iri: str
    subject_id: int
    object_id: int
    evidence_chunk_ids: tuple[int, ...] = ()
    valid_from: date | None = None
    valid_to: date | None = None

    def valid_on(self, day: date) -> bool:
        """True unless the relation is known to start after or end before `day`."""
        return (self.valid_from is None or self.valid_from <= day) and (self.valid_to is None or day <= self.valid_to)


@dataclass(frozen=True, slots=True)
class Subgraph:
    """Entities and relations reached from the seeds, with the chunks that prove each relation."""

    seeds: tuple[EntityView, ...]
    entities: tuple[EntityView, ...]
    relations: tuple[RelationView, ...]
    evidence: tuple[SearchHit, ...]


@dataclass(frozen=True, slots=True)
class Answer:
    text: str
    citations: tuple[SearchHit, ...]
    grounded: bool


@dataclass(frozen=True, slots=True)
class Judgement:
    """A judge's scores of one answer, each 0..1: agreement with the expected answer, and how much of the
    answer the cited sources support."""

    correctness: float
    groundedness: float
    reason: str = ""


@dataclass(frozen=True, slots=True)
class MergeCandidate:
    """`entity` may be the same thing as `target` (the older entity): merging moves its relations, evidence
    and name (as an alias) to `target`."""

    id: int
    entity: EntityView
    target: EntityView
    score: float
    reason: str
    status: str = "open"


@dataclass(frozen=True, slots=True)
class MergeOutcome:
    """Relations re-pointed to the target, and relations dropped because the target already had them (their
    evidence moved to the existing relation) or they would connect the target to itself."""

    moved_relation_ids: tuple[int, ...]
    removed_relation_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class RejectedFact:
    id: int
    chunk_id: int
    item: str
    reason: str
    fact: Extraction
    status: str = "open"


@dataclass(frozen=True, slots=True)
class Community:
    """Densely connected entities (one detection level) with a summary of their facts. `proofs[i]` are the
    chunks proving `relation_ids[i]`: the summary may be shown only to callers who can read at least one proof
    of every fact (it may mention any of them)."""

    id: int
    level: int
    key: str
    title: str
    summary: str
    entity_ids: tuple[int, ...]
    relation_ids: tuple[int, ...]
    proofs: tuple[tuple[int, ...], ...]

    def readable_with(self, chunk_ids: set[int]) -> bool:
        return all(any(c in chunk_ids for c in proof) for proof in self.proofs)
