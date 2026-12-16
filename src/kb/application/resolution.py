"""Entity resolution: the same organisation, person or product extracted under two names becomes two
entities ("Nordwind" and "Nordwind Sp. z o.o."). Candidates come from name similarity (trigrams) and
embedding similarity within one class; a curator merges or rejects them (auto-merge above a score is opt-in).
A merge re-points relations and evidence, keeps the old name as an alias (so extraction maps it to the target
from then on) and updates the graph projection."""

import logging

from kb.application.ports import Embedder, EntityResolutionStore, GraphIndex, KnowledgeStore
from kb.domain.model import MergeCandidate, MergeOutcome

log = logging.getLogger(__name__)

AUTO = "auto-merge"


class EntityResolutionService:
    def __init__(
        self,
        store: EntityResolutionStore,
        knowledge: KnowledgeStore,
        graph: GraphIndex,
        embedder: Embedder,
        *,
        name_similarity: float = 0.6,
        vector_similarity: float = 0.92,
        auto_merge_above: float | None = None,
    ) -> None:
        self._store = store
        self._knowledge = knowledge
        self._graph = graph
        self._embedder = embedder
        self._name_similarity = name_similarity
        self._vector_similarity = vector_similarity
        self._auto_merge_above = auto_merge_above

    def find_candidates(self, limit: int = 200) -> int:
        """Propose new merge candidates; returns how many were new. Auto-merges those above the threshold."""
        best: dict[tuple[int, int], tuple[float, str]] = {}
        names = self._store.similar_entity_names(self._name_similarity, limit)
        vectors = self._store.similar_entity_vectors(self._embedder.space, self._vector_similarity, limit)
        for reason, pairs in (("similar name", names), ("similar embedding", vectors)):
            for entity_id, target_id, score in pairs:
                if score > best.get((entity_id, target_id), (-1.0, ""))[0]:
                    best[(entity_id, target_id)] = (score, reason)
        added = self._store.add_merge_candidates([(e, t, s, r) for (e, t), (s, r) in best.items()])
        if self._auto_merge_above is not None:
            for candidate in self._store.merge_candidates("open", limit):
                if candidate.score >= self._auto_merge_above:
                    self.merge(candidate.entity.id, candidate.target.id, AUTO)
        log.info("entity resolution: %d new candidates", added)
        return added

    def candidates(self, status: str = "open", limit: int = 50, offset: int = 0) -> list[MergeCandidate]:
        return self._store.merge_candidates(status, limit, offset)

    def merge(self, entity_id: int, target_id: int, decided_by: str) -> MergeOutcome:
        if entity_id == target_id:
            raise ValueError("an entity cannot be merged into itself")
        outcome = self._store.merge_entities(entity_id, target_id, decided_by)
        changed = [*outcome.moved_relation_ids, *outcome.removed_relation_ids]
        self._graph.delete(changed, [entity_id])
        self._graph.upsert([target_id], self._knowledge.relation_endpoints(outcome.moved_relation_ids))
        log.info("merged entity %d into %d (%s): %s", entity_id, target_id, decided_by, outcome)
        return outcome

    def merge_candidate(self, candidate_id: int, decided_by: str) -> MergeOutcome:
        candidate = self._store.merge_candidate(candidate_id)
        if candidate is None or candidate.status != "open":
            raise KeyError(f"no open merge candidate {candidate_id}")
        return self.merge(candidate.entity.id, candidate.target.id, decided_by)

    def reject(self, candidate_id: int, decided_by: str) -> None:
        if not self._store.reject_merge_candidate(candidate_id, decided_by):
            raise KeyError(f"no open merge candidate {candidate_id}")
