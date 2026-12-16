"""Request and response bodies of the HTTP API (the contract in docs/api/openapi.json)."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from kb.domain.model import Answer, EntityView, MergeCandidate, RejectedFact, RelationView, SearchHit, Subgraph
from kb.domain.ontology import Ontology, local_name


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchRequest(_Body):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=10, ge=1, le=50)


class ExpandRequest(_Body):
    query: str = Field(default="", max_length=2000)
    entity_ids: list[int] = Field(default_factory=list, max_length=20)
    hops: int = Field(default=2, ge=1, le=3)
    relations: list[str] = Field(default_factory=list, description="Relation IRIs to follow (empty = all)")
    limit: int = Field(default=50, ge=1, le=200)
    as_of: date | None = Field(default=None, description="Only relations valid on this day (temporal relations)")


class AnswerRequest(_Body):
    question: str = Field(min_length=1, max_length=2000)
    mode: Literal["local", "global", "auto"] = Field(
        default="auto",
        description="local: passages and facts around the question; global: summaries of graph communities "
        "(overview questions); auto: global for overview questions, local otherwise",
    )


class Hit(BaseModel):
    chunk_id: int
    document_uri: str
    title: str
    heading: str
    content: str
    score: float
    channels: list[str]

    @classmethod
    def of(cls, hit: SearchHit) -> "Hit":
        return cls(
            chunk_id=hit.chunk_id,
            document_uri=hit.document_uri,
            title=hit.title,
            heading=hit.heading,
            content=hit.content,
            score=hit.score,
            channels=list(hit.channels),
        )


class Entity(BaseModel):
    id: int
    name: str
    class_iri: str
    concept_iri: str | None

    @classmethod
    def of(cls, entity: EntityView) -> "Entity":
        return cls(id=entity.id, name=entity.name, class_iri=entity.class_iri, concept_iri=entity.concept_iri)


class Relation(BaseModel):
    id: int
    relation_iri: str
    subject_id: int
    object_id: int
    evidence_chunk_ids: list[int]
    valid_from: date | None = None
    valid_to: date | None = None

    @classmethod
    def of(cls, relation: RelationView) -> "Relation":
        return cls(
            id=relation.id,
            relation_iri=relation.relation_iri,
            subject_id=relation.subject_id,
            object_id=relation.object_id,
            evidence_chunk_ids=list(relation.evidence_chunk_ids),
            valid_from=relation.valid_from,
            valid_to=relation.valid_to,
        )


class SubgraphResponse(BaseModel):
    seeds: list[Entity]
    entities: list[Entity]
    relations: list[Relation]
    evidence: list[Hit]

    @classmethod
    def of(cls, graph: Subgraph) -> "SubgraphResponse":
        return cls(
            seeds=[Entity.of(e) for e in graph.seeds],
            entities=[Entity.of(e) for e in graph.entities],
            relations=[Relation.of(r) for r in graph.relations],
            evidence=[Hit.of(h) for h in graph.evidence],
        )


class AnswerResponse(BaseModel):
    answer: str
    grounded: bool
    citations: list[Hit]

    @classmethod
    def of(cls, answer: Answer) -> "AnswerResponse":
        return cls(answer=answer.text, grounded=answer.grounded, citations=[Hit.of(h) for h in answer.citations])


class OntologyItem(BaseModel):
    iri: str
    name: str
    label_pl: str
    label_en: str
    definition: str


class OntologyRelationItem(OntologyItem):
    domain: str
    range: str


class OntologyResponse(BaseModel):
    classes: list[OntologyItem]
    relations: list[OntologyRelationItem]

    @classmethod
    def of(cls, ontology: Ontology) -> "OntologyResponse":
        return cls(
            classes=[
                OntologyItem(
                    iri=c.iri,
                    name=local_name(c.iri),
                    label_pl=c.labels.get("pl", ""),
                    label_en=c.labels.get("en", ""),
                    definition=c.definition,
                )
                for c in ontology.classes.values()
            ],
            relations=[
                OntologyRelationItem(
                    iri=r.iri,
                    name=local_name(r.iri),
                    label_pl=r.labels.get("pl", ""),
                    label_en=r.labels.get("en", ""),
                    definition=r.definition,
                    domain=r.domain,
                    range=r.range,
                )
                for r in ontology.relations.values()
            ],
        )


class SyncAccepted(BaseModel):
    source_id: str
    status: str = "queued"


class RejectedFactItem(BaseModel):
    id: int
    chunk_id: int
    item: str
    reason: str
    status: str
    entities: list[list[str]] = Field(description="[name, class IRI] as extracted")
    relations: list[list[str]] = Field(description="[subject, relation IRI, object] as extracted")

    @classmethod
    def of(cls, fact: RejectedFact) -> "RejectedFactItem":
        return cls(
            id=fact.id,
            chunk_id=fact.chunk_id,
            item=fact.item,
            reason=fact.reason,
            status=fact.status,
            entities=[[e.name, e.class_iri] for e in fact.fact.entities],
            relations=[[r.subject, r.relation_iri, r.object] for r in fact.fact.relations],
        )


class MergeCandidateItem(BaseModel):
    id: int
    entity: Entity
    target: Entity
    score: float
    reason: str
    status: str

    @classmethod
    def of(cls, candidate: MergeCandidate) -> "MergeCandidateItem":
        return cls(
            id=candidate.id,
            entity=Entity.of(candidate.entity),
            target=Entity.of(candidate.target),
            score=candidate.score,
            reason=candidate.reason,
            status=candidate.status,
        )


class AcceptedFact(BaseModel):
    entities: int
    relations: int


class MergeResult(BaseModel):
    moved_relation_ids: list[int]
    removed_relation_ids: list[int]
