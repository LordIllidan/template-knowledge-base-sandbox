"""In-memory implementations of the ports for unit tests. Behaviour mirrors the PostgreSQL adapters closely
enough for the use cases (ACL filtering, evidence-based pruning, chunk reuse); the integration tests check
the real adapters."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from kb.application.ports import AnswerDraft, ChunkText, EmbeddingSpace, Job, RawDocument, StoredChunk
from kb.application.tenancy import current_tenant
from kb.domain.model import (
    Community,
    EntityView,
    ExtractedEntity,
    ExtractedRelation,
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
from kb.domain.ontology import Concept, Ontology, OntologyClass, OntologyRelation
from kb.domain.ontology_versions import OntologySnapshot
from kb.domain.text import TextChunk, normalize_label, phrase_key

NS = "https://example.org/test#"


def sample_ontology() -> Ontology:
    def labels(pl: str, en: str) -> dict[str, str]:
        return {"pl": pl, "en": en}

    classes = {
        f"{NS}Agent": OntologyClass(f"{NS}Agent", labels("Podmiot", "Agent"), "Osoba albo organizacja."),
        f"{NS}Organization": OntologyClass(
            f"{NS}Organization", labels("Organizacja", "Organization"), "Firma.", (f"{NS}Agent",)
        ),
        f"{NS}Person": OntologyClass(f"{NS}Person", labels("Osoba", "Person"), "Człowiek.", (f"{NS}Agent",)),
        f"{NS}Product": OntologyClass(f"{NS}Product", labels("Produkt", "Product"), "Wyrób."),
        f"{NS}Regulation": OntologyClass(f"{NS}Regulation", labels("Regulacja", "Regulation"), "Akt prawny."),
    }
    relations = {
        f"{NS}worksFor": OntologyRelation(
            f"{NS}worksFor", labels("pracuje dla", "works for"), f"{NS}Person", f"{NS}Organization", "Zatrudnienie."
        ),
        f"{NS}manufactures": OntologyRelation(
            f"{NS}manufactures", labels("produkuje", "manufactures"), f"{NS}Organization", f"{NS}Product", "Produkcja."
        ),
        f"{NS}compliesWith": OntologyRelation(
            f"{NS}compliesWith",
            labels("jest zgodny z", "complies with"),
            f"{NS}Product",
            f"{NS}Regulation",
            "Zgodność.",
        ),
        f"{NS}partnerOf": OntologyRelation(
            f"{NS}partnerOf",
            labels("jest partnerem", "partner of"),
            f"{NS}Organization",
            f"{NS}Organization",
            "Partnerstwo.",
            symmetric=True,
        ),
    }
    concepts = {
        f"{NS}GDPR": Concept(
            f"{NS}GDPR",
            f"{NS}Regulations",
            {"pl": "RODO", "en": "GDPR"},
            ("General Data Protection Regulation",),
            class_iri=f"{NS}Regulation",
        ),
        f"{NS}Heating": Concept(f"{NS}Heating", f"{NS}Categories", {"pl": "urządzenie grzewcze"}, ("ogrzewanie",)),
        f"{NS}HeatPump": Concept(f"{NS}HeatPump", f"{NS}Categories", {"pl": "pompa ciepła"}, (), (f"{NS}Heating",)),
    }
    return Ontology(NS, classes, relations, concepts)


class FakeClock:
    def __init__(self, start: datetime = datetime(2026, 1, 1, tzinfo=UTC)) -> None:
        self.current = start

    def now(self) -> datetime:
        return self.current

    def advance(self, minutes: int) -> None:
        self.current += timedelta(minutes=minutes)


class FakeConnector:
    def __init__(self, documents: Sequence[RawDocument] = ()) -> None:
        self.documents = list(documents)

    def fetch(self, options: Mapping[str, Any]) -> Iterator[RawDocument]:
        yield from self.documents


class FakeParser:
    """Markdown in, Markdown out; the first line is the title."""

    def parse(self, raw: RawDocument) -> ParsedDocument:
        text = raw.content.decode()
        if "BROKEN" in text:
            raise ValueError("unparseable")
        return ParsedDocument(raw.uri, text.splitlines()[0].lstrip("# "), text, raw.acl)


class FakeEmbedder:
    """Bag of words over a fixed vocabulary, so similarity is predictable in tests."""

    def __init__(self) -> None:
        self.space = EmbeddingSpace("fake", "fake", 8)
        self.calls: list[list[str]] = []

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[float(sum(ord(c) for c in normalize_label(t)) % (i + 7)) for i in range(8)] for t in texts]


@dataclass
class FakeLanguageModel:
    extractions: dict[str, Extraction] = field(default_factory=dict[str, Extraction])
    draft: AnswerDraft | None = None
    extracted: list[str] = field(default_factory=list[str])

    def extract(self, text: str, ontology: Ontology) -> Extraction:
        self.extracted.append(text)
        for needle, extraction in self.extractions.items():
            if needle in text:
                return extraction
        return Extraction()

    def answer(self, question: str, contexts: Sequence[SearchHit]) -> AnswerDraft:
        if self.draft is not None:
            return self.draft
        return AnswerDraft(contexts[0].content, (contexts[0].chunk_id,)) if contexts else AnswerDraft("?", ())


@dataclass
class FakeContextualizer:
    version: str = "fake-v1"
    calls: list[list[str]] = field(default_factory=list[list[str]])

    def contexts(self, title: str, document: str, chunks: Sequence[str]) -> list[str]:
        self.calls.append(list(chunks))
        return [f"kontekst {title} {self.version}" for _ in chunks]


@dataclass
class FakeReranker:
    """Scores passages by how many of the `favourite` words they contain; records what it was shown."""

    favourite: tuple[str, ...] = ()
    seen: list[str] = field(default_factory=list[str])

    def scores(self, query: str, passages: Sequence[str]) -> list[float]:
        self.seen.extend(passages)
        return [float(sum(word in p for word in self.favourite)) for p in passages]


@dataclass
class FakeJudge:
    """Correct when the answer contains the expected text; grounded when it cites anything."""

    judged: list[str] = field(default_factory=list[str])

    def judge(self, question: str, expected: str, answer: str, sources: Sequence[SearchHit]) -> Judgement:
        self.judged.append(question)
        correct = 1.0 if expected.casefold() in answer.casefold() else 0.0
        return Judgement(correct, 1.0 if sources else 0.0, "contains the reference" if correct else "differs")


@dataclass
class _Document:
    id: int
    source_id: str
    uri: str
    title: str
    acl: tuple[str, ...]
    content_hash: str = ""
    deleted: bool = False


@dataclass
class _Chunk:
    id: int
    document_id: int
    ordinal: int
    heading: str
    content: str
    content_hash: str
    context: str = ""
    context_version: str = ""


@dataclass
class _Evidence:
    chunk_id: int
    extractor: str
    entity_id: int | None = None
    relation_id: int | None = None


class InMemoryKnowledgeBase:
    """DocumentStore + KnowledgeStore + SearchIndex."""

    def __init__(self) -> None:
        self.sources: dict[str, str] = {}
        self.documents: dict[int, _Document] = {}
        self.chunks: dict[int, _Chunk] = {}
        self.embeddings: dict[tuple[str, int], list[float]] = {}
        self.entity_embeddings: dict[tuple[str, int], list[float]] = {}
        self.entities_by_id: dict[int, EntityView] = {}
        self.relations: dict[int, RelationView] = {}
        self.evidence: list[_Evidence] = []
        self.aliases: dict[tuple[str, str], int] = {}
        self.merge_proposals: dict[int, MergeCandidate] = {}
        self.merge_log: list[tuple[int, int, str]] = []
        self.curation_log: list[tuple[str, str, str]] = []
        self.snapshots: list[OntologySnapshot] = []
        self.saved_communities: dict[int, Community] = {}
        self.forgotten: list[int] = []
        self.rejected: dict[int, RejectedFact] = {}
        self.runs: set[tuple[int, str]] = set()
        self.rejections: list[tuple[int, Rejection]] = []
        self._ids = 0

    def _next(self) -> int:
        self._ids += 1
        return self._ids

    def _visible(self, chunk: _Chunk, principal: Principal) -> bool:
        document = self.documents[chunk.document_id]
        return not document.deleted and principal.can_see(document.acl)

    # DocumentStore
    def ensure_source(self, source_id: str, connector: str) -> None:
        self.sources[source_id] = connector

    def document_hash(self, source_id: str, uri: str) -> str | None:
        for d in self.documents.values():
            if (d.source_id, d.uri) == (source_id, uri) and not d.deleted:
                return d.content_hash
        return None

    def save_document(self, source_id: str, document: ParsedDocument) -> int:
        for d in self.documents.values():
            if (d.source_id, d.uri) == (source_id, document.uri):
                d.title, d.acl, d.deleted = document.title, document.acl, False
                return d.id
        new = _Document(self._next(), source_id, document.uri, document.title, document.acl)
        self.documents[new.id] = new
        return new.id

    def chunks_of(self, document_id: int) -> list[StoredChunk]:
        rows = sorted((c for c in self.chunks.values() if c.document_id == document_id), key=lambda c: c.ordinal)
        return [StoredChunk(c.id, c.ordinal, c.content_hash, c.context_version) for c in rows]

    def apply_chunk_changes(
        self,
        document_id: int,
        keep: Mapping[int, int],
        insert: Sequence[TextChunk],
        delete: Sequence[int],
        content_hash: str,
    ) -> list[int]:
        for chunk_id in delete:
            self._delete_chunk(chunk_id)
        for chunk_id, ordinal in keep.items():
            self.chunks[chunk_id].ordinal = ordinal
        ids = []
        for chunk in insert:
            new = _Chunk(self._next(), document_id, chunk.ordinal, chunk.heading, chunk.content, chunk.content_hash)
            self.chunks[new.id] = new
            ids.append(new.id)
        self.documents[document_id].content_hash = content_hash
        return ids

    def _delete_chunk(self, chunk_id: int) -> None:
        self.chunks.pop(chunk_id, None)
        self.evidence = [e for e in self.evidence if e.chunk_id != chunk_id]
        self.embeddings = {k: v for k, v in self.embeddings.items() if k[1] != chunk_id}

    def delete_missing_documents(self, source_id: str, seen_uris: set[str]) -> int:
        gone = [
            d for d in self.documents.values() if d.source_id == source_id and not d.deleted and d.uri not in seen_uris
        ]
        for d in gone:
            d.deleted, d.content_hash = True, ""
            for chunk in [c for c in self.chunks.values() if c.document_id == d.id]:
                self._delete_chunk(chunk.id)
        return len(gone)

    def chunk_texts(self, chunk_ids: Sequence[int]) -> list[ChunkText]:
        return [
            ChunkText(c.id, self.documents[c.document_id].uri, c.heading, c.content, c.context)
            for i in chunk_ids
            if (c := self.chunks.get(i)) is not None
        ]

    def set_chunk_contexts(self, contexts: Mapping[int, str], version: str) -> None:
        for chunk_id, context in contexts.items():
            self.chunks[chunk_id].context = context
            self.chunks[chunk_id].context_version = version

    def store_chunk_embeddings(self, space: EmbeddingSpace, vectors: Mapping[int, Sequence[float]]) -> None:
        for chunk_id, vector in vectors.items():
            self.embeddings[(space.name, chunk_id)] = list(vector)

    def chunks_without_embedding(self, space: EmbeddingSpace, limit: int) -> list[ChunkText]:
        missing = [i for i in sorted(self.chunks) if (space.name, i) not in self.embeddings]
        return self.chunk_texts(missing[:limit])

    def chunks_not_extracted(self, extractor: str, limit: int) -> list[tuple[int, str]]:
        missing = [c for c in sorted(self.chunks.values(), key=lambda c: c.id) if (c.id, extractor) not in self.runs]
        return [(c.id, self.documents[c.document_id].source_id) for c in missing[:limit]]

    # KnowledgeStore
    def is_extracted(self, chunk_id: int, extractor: str) -> bool:
        return (chunk_id, extractor) in self.runs

    def resolve_entity(self, name: str, class_iri: str, concept_iri: str | None) -> tuple[int, bool]:
        alias = self.aliases.get((class_iri, normalize_label(name)))
        if alias is not None:
            return alias, False
        for entity in self.entities_by_id.values():
            same_concept = concept_iri is not None and entity.concept_iri == concept_iri
            if entity.class_iri == class_iri and (
                same_concept or normalize_label(entity.name) == normalize_label(name)
            ):
                return entity.id, False
        new = EntityView(self._next(), name, class_iri, concept_iri)
        self.entities_by_id[new.id] = new
        return new.id, True

    def upsert_relation(
        self,
        relation_iri: str,
        subject_id: int,
        object_id: int,
        valid_from: date | None = None,
        valid_to: date | None = None,
    ) -> int:
        for r in self.relations.values():
            if (r.relation_iri, r.subject_id, r.object_id) == (relation_iri, subject_id, object_id):
                self.relations[r.id] = replace(
                    r, valid_from=valid_from or r.valid_from, valid_to=valid_to or r.valid_to
                )
                return r.id
        new = RelationView(self._next(), relation_iri, subject_id, object_id, (), valid_from, valid_to)
        self.relations[new.id] = new
        return new.id

    def add_evidence(
        self, chunk_id: int, extractor: str, entity_ids: Sequence[int], relation_ids: Sequence[int]
    ) -> None:
        self.evidence += [_Evidence(chunk_id, extractor, entity_id=i) for i in entity_ids]
        self.evidence += [_Evidence(chunk_id, extractor, relation_id=i) for i in relation_ids]
        self.runs.add((chunk_id, extractor))

    def save_rejections(self, chunk_id: int, extractor: str, rejections: Sequence[Rejection]) -> None:
        self.rejections += [(chunk_id, r) for r in rejections]
        for r in rejections:
            fact_id = self._next()
            self.rejected[fact_id] = RejectedFact(fact_id, chunk_id, r.item, r.reason, r.fact)

    # CommunityStore
    def all_relations(self) -> list[RelationView]:
        return list(self.relations.values())

    def evidence_chunks(self, relation_ids: Sequence[int]) -> dict[int, tuple[int, ...]]:
        found: dict[int, set[int]] = {}
        for e in self.evidence:
            if e.relation_id is not None and e.relation_id in relation_ids:
                found.setdefault(e.relation_id, set()).add(e.chunk_id)
        return {i: tuple(sorted(c)) for i, c in found.items()}

    def has_community(self, level: int, key: str) -> bool:
        return any((c.level, c.key) == (level, key) for c in self.saved_communities.values())

    def save_community(self, community: Community) -> None:
        if not self.has_community(community.level, community.key):
            community_id = self._next()
            self.saved_communities[community_id] = replace(community, id=community_id)

    def delete_communities_except(self, level: int, keys: Sequence[str]) -> None:
        self.saved_communities = {i: c for i, c in self.saved_communities.items() if c.level != level or c.key in keys}

    def communities(self, level: int) -> list[Community]:
        return [c for c in self.saved_communities.values() if c.level == level]

    # OntologyStore
    def latest_snapshot(self) -> OntologySnapshot | None:
        return self.snapshots[-1] if self.snapshots else None

    def save_snapshot(self, snapshot: OntologySnapshot) -> None:
        self.snapshots.append(snapshot)

    def count_facts(self, type_iris: Sequence[str]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for iri in [e.class_iri for e in self.entities_by_id.values()] + [
            r.relation_iri for r in self.relations.values()
        ]:
            if iri in type_iris:
                counts[iri] = counts.get(iri, 0) + 1
        return counts

    def rename_class(self, old: str, new: str) -> list[tuple[int, int]]:
        existing = {normalize_label(e.name): e.id for e in self.entities_by_id.values() if e.class_iri == new}
        collisions = []
        for entity in [e for e in self.entities_by_id.values() if e.class_iri == old]:
            target = existing.get(normalize_label(entity.name))
            if target is None:
                self.entities_by_id[entity.id] = replace(entity, class_iri=new)
            else:
                collisions.append((entity.id, target))
        return collisions

    def rename_relation(self, old: str, new: str) -> None:
        for relation in [r for r in self.relations.values() if r.relation_iri == old]:
            self.relations[relation.id] = replace(relation, relation_iri=new)

    def retire_types(self, class_iris: Sequence[str], relation_iris: Sequence[str], reason: str) -> list[int]:
        doomed_entities = {e.id for e in self.entities_by_id.values() if e.class_iri in class_iris}
        doomed = {
            r.id
            for r in self.relations.values()
            if r.relation_iri in relation_iris or {r.subject_id, r.object_id} & doomed_entities
        }
        chunks = sorted(
            {e.chunk_id for e in self.evidence if e.relation_id in doomed or e.entity_id in doomed_entities}
        )
        for chunk_id in chunks:
            self.save_rejections(chunk_id, "ontology-migrate", [Rejection("retired", reason)])
        self.relations = {i: r for i, r in self.relations.items() if i not in doomed}
        self.entities_by_id = {i: e for i, e in self.entities_by_id.items() if i not in doomed_entities}
        return chunks

    def forget_extractions(self, chunk_ids: Sequence[int]) -> None:
        self.forgotten += list(chunk_ids)
        self.runs = {(c, x) for c, x in self.runs if c not in chunk_ids}

    # CurationStore
    def rejected_facts(self, status: str, limit: int, offset: int = 0) -> list[RejectedFact]:
        return [f for f in self.rejected.values() if f.status == status][offset : offset + limit]

    def rejected_fact(self, fact_id: int) -> RejectedFact | None:
        return self.rejected.get(fact_id)

    def decide_rejected_fact(self, fact_id: int, status: str, curator: str) -> bool:
        fact = self.rejected.get(fact_id)
        if fact is None or fact.status != "open":
            return False
        self.rejected[fact_id] = replace(fact, status=status)
        return True

    def log_curation(self, curator: str, action: str, target: str, detail: Mapping[str, Any]) -> None:
        self.curation_log.append((curator, action, target))

    def prune_orphans(self) -> tuple[list[int], list[int]]:
        proven_relations = {e.relation_id for e in self.evidence}
        relations = [i for i in self.relations if i not in proven_relations]
        for i in relations:
            del self.relations[i]
        proven_entities = {e.entity_id for e in self.evidence}
        linked = {i for r in self.relations.values() for i in (r.subject_id, r.object_id)}
        entities = [i for i in self.entities_by_id if i not in proven_entities and i not in linked]
        for i in entities:
            del self.entities_by_id[i]
        return relations, entities

    def relation_endpoints(self, relation_ids: Sequence[int]) -> list[RelationView]:
        return [self.relations[i] for i in relation_ids if i in self.relations]

    def store_entity_embeddings(self, space: EmbeddingSpace, vectors: Mapping[int, Sequence[float]]) -> None:
        for entity_id, vector in vectors.items():
            self.entity_embeddings[(space.name, entity_id)] = list(vector)

    # EntityResolutionStore
    def similar_entity_names(self, min_similarity: float, limit: int) -> list[tuple[int, int, float]]:
        pairs = []
        for a in self.entities_by_id.values():
            for b in self.entities_by_id.values():
                if b.id >= a.id or a.class_iri != b.class_iri or self._proposed(a.id, b.id):
                    continue
                if a.concept_iri and b.concept_iri and a.concept_iri != b.concept_iri:
                    continue
                score = SequenceMatcher(None, normalize_label(a.name), normalize_label(b.name)).ratio()
                if score >= min_similarity:
                    pairs.append((a.id, b.id, score))
        return sorted(pairs, key=lambda p: -p[2])[:limit]

    def similar_entity_vectors(
        self, space: EmbeddingSpace, min_similarity: float, limit: int
    ) -> list[tuple[int, int, float]]:
        return []

    def _proposed(self, entity_id: int, target_id: int) -> bool:
        return any((c.entity.id, c.target.id) == (entity_id, target_id) for c in self.merge_proposals.values())

    def add_merge_candidates(self, candidates: Sequence[tuple[int, int, float, str]]) -> int:
        added = 0
        for entity_id, target_id, score, reason in candidates:
            if not self._proposed(entity_id, target_id):
                candidate_id = self._next()
                entity, target = self.entities_by_id[entity_id], self.entities_by_id[target_id]
                self.merge_proposals[candidate_id] = MergeCandidate(candidate_id, entity, target, score, reason)
                added += 1
        return added

    def merge_candidates(self, status: str, limit: int, offset: int = 0) -> list[MergeCandidate]:
        found = [c for c in self.merge_proposals.values() if c.status == status]
        return sorted(found, key=lambda c: (-c.score, c.id))[offset : offset + limit]

    def merge_candidate(self, candidate_id: int) -> MergeCandidate | None:
        return self.merge_proposals.get(candidate_id)

    def reject_merge_candidate(self, candidate_id: int, decided_by: str) -> bool:
        candidate = self.merge_proposals.get(candidate_id)
        if candidate is None or candidate.status != "open":
            return False
        self.merge_proposals[candidate_id] = replace(candidate, status="rejected")
        return True

    def merge_entities(
        self, entity_id: int, target_id: int, decided_by: str, *, across_classes: bool = False
    ) -> MergeOutcome:
        merged, target = self.entities_by_id[entity_id], self.entities_by_id[target_id]
        if merged.class_iri != target.class_iri and not across_classes:
            raise ValueError("entities of different classes cannot be merged")
        moved: list[int] = []
        removed: list[int] = []
        for relation in [r for r in self.relations.values() if entity_id in (r.subject_id, r.object_id)]:
            subject = target_id if relation.subject_id == entity_id else relation.subject_id
            obj = target_id if relation.object_id == entity_id else relation.object_id
            duplicate = next(
                (
                    r.id
                    for r in self.relations.values()
                    if (r.relation_iri, r.subject_id, r.object_id) == (relation.relation_iri, subject, obj)
                ),
                None,
            )
            if subject == obj or duplicate is not None:
                for evidence in self.evidence:
                    if evidence.relation_id == relation.id and duplicate is not None:
                        evidence.relation_id = duplicate
                del self.relations[relation.id]
                removed.append(relation.id)
            else:
                self.relations[relation.id] = replace(relation, subject_id=subject, object_id=obj)
                moved.append(relation.id)
        for evidence in self.evidence:
            if evidence.entity_id == entity_id:
                evidence.entity_id = target_id
        self.aliases = {k: target_id if v == entity_id else v for k, v in self.aliases.items()}
        self.aliases[(target.class_iri, normalize_label(merged.name))] = target_id
        del self.entities_by_id[entity_id]
        self.merge_proposals = {
            i: c for i, c in self.merge_proposals.items() if entity_id not in (c.entity.id, c.target.id)
        }
        self.merge_log.append((entity_id, target_id, decided_by))
        return MergeOutcome(tuple(moved), tuple(removed))

    def entities(self, entity_ids: Sequence[int]) -> list[EntityView]:
        return [self.entities_by_id[i] for i in dict.fromkeys(entity_ids) if i in self.entities_by_id]

    def entities_by_label(self, label: str, limit: int) -> list[EntityView]:
        words = set(normalize_label(label).split())
        return [e for e in self.entities_by_id.values() if words & set(normalize_label(e.name).split())][:limit]

    # SearchIndex
    def text_search(self, terms: Sequence[str], principal: Principal, limit: int) -> list[int]:
        def matches(chunk: _Chunk) -> int:
            text = phrase_key(f"{chunk.heading} {chunk.content}")
            return sum(phrase_key(term) in text for term in terms)

        scored = [(matches(c), c.id) for c in self.chunks.values() if self._visible(c, principal)]
        return [i for score, i in sorted(scored, key=lambda s: (-s[0], s[1])) if score > 0][:limit]

    def vector_search(
        self, space: EmbeddingSpace, vector: Sequence[float], principal: Principal, limit: int
    ) -> list[int]:
        def distance(chunk_id: int) -> float:
            return sum((a - b) ** 2 for a, b in zip(self.embeddings[(space.name, chunk_id)], vector, strict=True))

        candidates = [
            i for (name, i) in self.embeddings if name == space.name and self._visible(self.chunks[i], principal)
        ]
        return sorted(candidates, key=distance)[:limit]

    def entity_vector_search(self, space: EmbeddingSpace, vector: Sequence[float], limit: int) -> list[int]:
        return []

    def hits(self, chunk_ids: Sequence[int], principal: Principal) -> list[SearchHit]:
        result = []
        for i in dict.fromkeys(chunk_ids):
            chunk = self.chunks.get(i)
            if chunk is not None and self._visible(chunk, principal):
                document = self.documents[chunk.document_id]
                result.append(SearchHit(chunk.id, document.uri, document.title, chunk.heading, chunk.content, 0.0, ()))
        return result

    def visible_entities(self, entity_ids: Sequence[int], principal: Principal) -> list[int]:
        proven = {
            e.entity_id
            for e in self.evidence
            if e.entity_id is not None and self._visible(self.chunks[e.chunk_id], principal)
        }
        return [i for i in dict.fromkeys(entity_ids) if i in proven]

    def visible_relations(self, relation_ids: Sequence[int], principal: Principal) -> list[RelationView]:
        result = []
        for i in dict.fromkeys(relation_ids):
            relation = self.relations.get(i)
            chunks = sorted(
                {
                    e.chunk_id
                    for e in self.evidence
                    if e.relation_id == i and self._visible(self.chunks[e.chunk_id], principal)
                }
            )
            if relation is not None and chunks:
                result.append(replace(relation, evidence_chunk_ids=tuple(chunks)))
        return result


class FakeGraph:
    """Undirected breadth-first traversal over the projected relations."""

    def __init__(self) -> None:
        self.entities: set[int] = set()
        self.relations: dict[int, RelationView] = {}

    def upsert(self, entity_ids: Sequence[int], relations: Sequence[RelationView]) -> None:
        self.entities.update(entity_ids)
        self.relations.update({r.id: r for r in relations})

    def delete(self, relation_ids: Sequence[int], entity_ids: Sequence[int]) -> None:
        for i in relation_ids:
            self.relations.pop(i, None)
        self.entities.difference_update(entity_ids)

    def neighbourhood(self, seed_ids: Sequence[int], hops: int, relation_iris: Sequence[str]) -> list[int]:
        allowed = [r for r in self.relations.values() if not relation_iris or r.relation_iri in relation_iris]
        frontier, seen, found = set(seed_ids), set(seed_ids), list[int]()
        for _ in range(hops):
            step = [r for r in allowed if (r.subject_id in frontier or r.object_id in frontier) and r.id not in found]
            found += [r.id for r in step]
            frontier = {i for r in step for i in (r.subject_id, r.object_id)} - seen
            seen |= frontier
        return found

    def paths(self, from_id: int, to_id: int, max_hops: int, limit: int) -> list[list[int]]:
        paths: list[list[int]] = []

        def walk(node: int, path: list[int], visited: set[int]) -> None:
            if node == to_id and path:
                paths.append(path)
                return
            if len(path) == max_hops:
                return
            for r in self.relations.values():
                if r.id in path:
                    continue
                other = r.object_id if r.subject_id == node else r.subject_id if r.object_id == node else None
                if other is not None and other not in visited:
                    walk(other, [*path, r.id], visited | {other})

        walk(from_id, [], {from_id})
        return paths[:limit]

    def rebuild(self) -> int:
        return len(self.relations)


class FakeQueue:
    def __init__(self, clock: FakeClock | None = None) -> None:
        self.clock = clock or FakeClock()
        self.jobs: list[dict[str, Any]] = []

    def enqueue(self, kind: str, payload: Mapping[str, Any], dedupe_key: str | None = None) -> None:
        active = [j for j in self.jobs if j["status"] in {"queued", "running"} and j["tenant"] == current_tenant()]
        if dedupe_key is not None and any((j["kind"], j["key"]) == (kind, dedupe_key) for j in active):
            return
        self.jobs.append(
            {
                "id": len(self.jobs) + 1,
                "kind": kind,
                "payload": dict(payload),
                "key": dedupe_key,
                "status": "queued",
                "tenant": current_tenant(),
                "attempts": 0,
                "at": self.clock.now(),
                "error": None,
            }
        )

    def claim(self) -> Job | None:
        for job in self.jobs:
            if job["status"] == "queued":
                job["status"] = "running"
                job["attempts"] += 1
                return Job(job["id"], job["kind"], job["payload"], job["attempts"], job["tenant"])
        return None

    def complete(self, job_id: int) -> None:
        self.jobs[job_id - 1]["status"] = "done"

    def fail(self, job_id: int, error: str) -> None:
        self.jobs[job_id - 1].update(status="failed", error=error)

    def stats(self) -> tuple[int, float]:
        return len([j for j in self.jobs if j["status"] == "queued"]), 0.0

    def last_enqueued(self, kind: str, dedupe_key: str) -> datetime | None:
        times = [
            j["at"] for j in self.jobs if (j["kind"], j["key"], j["tenant"]) == (kind, dedupe_key, current_tenant())
        ]
        return max(times) if times else None

    def of_kind(self, kind: str) -> list[dict[str, Any]]:
        return [j for j in self.jobs if j["kind"] == kind]


def extraction(entities: Sequence[tuple[str, str]], relations: Sequence[tuple[str, str, str]] = ()) -> Extraction:
    """Shorthand with local names: extraction([("Anna", "Person")], [("Anna", "worksFor", "Acme")])."""
    return Extraction(
        tuple(ExtractedEntity(name, f"{NS}{cls}") for name, cls in entities),
        tuple(ExtractedRelation(s, f"{NS}{rel}", o) for s, rel, o in relations),
    )


class ComponentDetector:
    """Connected components as the only level (communities without Louvain)."""

    def detect(self, edges: Sequence[tuple[int, int]]) -> list[list[set[int]]]:
        groups: list[set[int]] = []
        for a, b in edges:
            joined = [g for g in groups if a in g or b in g]
            merged = {a, b}.union(*joined)
            groups = [g for g in groups if g not in joined] + [merged]
        return [sorted(groups, key=min)] if groups else []


class FakeLimiter:
    """Allows `capacity` requests per (subject, bucket), then asks to wait a fixed time; no clock."""

    def __init__(self) -> None:
        self.used: dict[tuple[str, str], int] = {}

    def acquire(self, subject: str, bucket: str, capacity: int, per_second: float) -> float:
        count = self.used.get((subject, bucket), 0)
        if count >= capacity:
            return 1 / per_second
        self.used[(subject, bucket)] = count + 1
        return 0.0


class FakeAudit:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str, str | None, str | None]] = []

    def record(self, subject: str, action: str, target: str, query_hash: str | None, query: str | None) -> None:
        self.events.append((subject, action, target, query_hash, query))

    def prune(self, older_than_days: int) -> int:
        return 0
