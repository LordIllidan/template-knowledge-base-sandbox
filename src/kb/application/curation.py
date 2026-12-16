"""Curation: a human reviews what automation could not decide. Rejected facts (the ontology did not allow
them) are accepted once the ontology does (a curator cannot override the ontology: change it instead, see
docs/references/ontology.md) or dismissed; merge candidates are merged or rejected. Every decision is logged
with the curator's identity."""

from dataclasses import dataclass

from kb.application.extraction import ExtractionService
from kb.application.ports import CurationStore
from kb.application.resolution import EntityResolutionService
from kb.domain.model import MergeCandidate, MergeOutcome, RejectedFact
from kb.domain.ontology import Ontology


class CurationConflictError(ValueError):
    """The decision is not possible in the current state (e.g. the ontology still rejects the fact)."""


@dataclass(frozen=True, slots=True)
class CurationQueue:
    rejected_facts: list[RejectedFact]
    merge_candidates: list[MergeCandidate]


class CurationService:
    def __init__(
        self,
        store: CurationStore,
        extraction: ExtractionService,
        resolution: EntityResolutionService,
        ontology: Ontology,
    ) -> None:
        self._store = store
        self._extraction = extraction
        self._resolution = resolution
        self._ontology = ontology

    def queue(self, limit: int = 50, offset: int = 0) -> CurationQueue:
        return CurationQueue(
            self._store.rejected_facts("open", limit, offset), self._resolution.candidates("open", limit, offset)
        )

    def rejected_facts(self, status: str = "open", limit: int = 50, offset: int = 0) -> list[RejectedFact]:
        return self._store.rejected_facts(status, limit, offset)

    def accept(self, fact_id: int, curator: str) -> tuple[int, int]:
        """Store a rejected fact the ontology now allows; (entities, relations) stored."""
        fact = self._open(fact_id)
        checked = self._ontology.check(fact.fact)
        if checked.rejections or not (checked.entities or checked.relations):
            reasons = "; ".join(r.reason for r in checked.rejections) or "nothing to store"
            raise CurationConflictError(f"the ontology still rejects this fact: {reasons}")
        stored = self._extraction.store_facts(fact.chunk_id, checked, f"curator:{curator}")
        self._decide(fact_id, "accepted", curator, {"entities": stored[0], "relations": stored[1]})
        return stored

    def dismiss(self, fact_id: int, curator: str) -> None:
        self._open(fact_id)
        self._decide(fact_id, "dismissed", curator, {})

    def merge(self, candidate_id: int, curator: str) -> MergeOutcome:
        outcome = self._resolution.merge_candidate(candidate_id, curator)
        self._store.log_curation(
            curator,
            "merge",
            f"merge_candidate:{candidate_id}",
            {"moved": list(outcome.moved_relation_ids), "removed": list(outcome.removed_relation_ids)},
        )
        return outcome

    def reject_merge(self, candidate_id: int, curator: str) -> None:
        self._resolution.reject(candidate_id, curator)
        self._store.log_curation(curator, "reject_merge", f"merge_candidate:{candidate_id}", {})

    def _open(self, fact_id: int) -> RejectedFact:
        fact = self._store.rejected_fact(fact_id)
        if fact is None or fact.status != "open":
            raise KeyError(f"no open rejected fact {fact_id}")
        return fact

    def _decide(self, fact_id: int, status: str, curator: str, detail: dict[str, int]) -> None:
        if not self._store.decide_rejected_fact(fact_id, status, curator):
            raise CurationConflictError(f"rejected fact {fact_id} was decided meanwhile")
        self._store.log_curation(curator, status, f"rejected_fact:{fact_id}", detail)
