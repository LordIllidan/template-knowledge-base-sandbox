"""Global questions ("what are the main topics?") need the whole graph, not the neighbourhood of a few
entities. Communities of densely connected entities are detected (two levels: fine and coarse), each is
summarized once from its facts, and global answers are written from the summaries the caller may see: a
summary is visible only if every chunk proving its facts is (summaries of restricted facts never leak)."""

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from kb.application.ports import CommunityDetector, CommunityStore, CommunitySummarizer, KnowledgeStore, SearchIndex
from kb.domain.model import Community, Principal, RelationView
from kb.domain.ontology import Ontology
from kb.domain.text import search_terms

log = logging.getLogger(__name__)

FINE, COARSE = 0, 1
MAX_FACTS = 60


@dataclass(frozen=True, slots=True)
class CommunityReport:
    communities: int = 0
    summarized: int = 0
    kept: int = 0


class CommunityService:
    def __init__(
        self,
        store: CommunityStore,
        knowledge: KnowledgeStore,
        index: SearchIndex,
        detector: CommunityDetector,
        summarizer: CommunitySummarizer,
        ontology: Ontology,
        min_size: int = 3,
    ) -> None:
        self._store = store
        self._knowledge = knowledge
        self._index = index
        self._detector = detector
        self._summarizer = summarizer
        self._ontology = ontology
        self._min_size = min_size

    def refresh(self) -> CommunityReport:
        """Detect communities and summarize the new or changed ones (unchanged ones keep their summary)."""
        relations = self._store.all_relations()
        levels = self._detector.detect([(r.subject_id, r.object_id) for r in relations])
        evidence = self._store.evidence_chunks([r.id for r in relations])
        total = summarized = kept = 0
        for level, groups in enumerate(levels[:2]):
            keys: list[str] = []
            for members in groups:
                if len(members) < self._min_size:
                    continue
                inside = [r for r in relations if r.subject_id in members and r.object_id in members]
                if not inside:
                    continue
                key = hashlib.sha256(f"{self._summarizer.version}|{sorted(r.id for r in inside)}".encode()).hexdigest()[
                    :24
                ]
                keys.append(key)
                total += 1
                if self._store.has_community(level, key):
                    kept += 1
                    continue
                names = {e.id: e.name for e in self._knowledge.entities(sorted(members))}
                facts = [self._fact(names, r) for r in inside[:MAX_FACTS]]
                title, summary = self._summarizer.summarize(facts)
                proofs = tuple(evidence.get(r.id, ()) for r in inside)
                community = Community(
                    0, level, key, title, summary, tuple(sorted(members)), tuple(r.id for r in inside), proofs
                )
                self._store.save_community(community)
                summarized += 1
            self._store.delete_communities_except(level, keys)
        report = CommunityReport(total, summarized, kept)
        log.info("communities: %s", report)
        return report

    def _fact(self, names: dict[int, str], relation: RelationView) -> str:
        subject = names.get(relation.subject_id, str(relation.subject_id))
        obj = names.get(relation.object_id, str(relation.object_id))
        return f"{subject} — {self._ontology.label(relation.relation_iri)} — {obj}"

    def visible(self, principal: Principal, level: int = COARSE) -> list[Community]:
        communities = self._store.communities(level) or self._store.communities(FINE)
        chunk_ids = sorted({c for community in communities for proof in community.proofs for c in proof})
        readable = {hit.chunk_id for hit in self._index.hits(chunk_ids, principal)}
        return [c for c in communities if c.readable_with(readable)]

    def relevant(self, question: str, principal: Principal, limit: int) -> list[Community]:
        """Visible communities, those sharing words with the question first, then the largest."""
        terms = {t.casefold() for t in search_terms(question)}

        def overlap(community: Community) -> int:
            text = f"{community.title} {community.summary}".casefold()
            return sum(term in text for term in terms)

        ranked: Sequence[Community] = sorted(
            self.visible(principal), key=lambda c: (-overlap(c), -len(c.relation_ids), c.id)
        )
        return list(ranked[:limit])
