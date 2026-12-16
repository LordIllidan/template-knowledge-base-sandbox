"""Retrieval and extraction quality measures, used by `kb eval` and its CI thresholds."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass


def recall_at_k(ranked: Sequence[str], expected: Iterable[str], k: int) -> float:
    """Share of the expected items found in the first `k` results (1.0 when nothing is expected)."""
    wanted = set(expected)
    if not wanted:
        return 1.0
    return len(wanted.intersection(ranked[:k])) / len(wanted)


def reciprocal_rank(ranked: Sequence[str], expected: Iterable[str]) -> float:
    """1 / position of the first expected item, 0.0 when none is found."""
    wanted = set(expected)
    for position, item in enumerate(ranked, start=1):
        if item in wanted:
            return 1.0 / position
    return 0.0


@dataclass(frozen=True, slots=True)
class PrecisionRecall:
    precision: float
    recall: float

    @property
    def f1(self) -> float:
        total = self.precision + self.recall
        return 0.0 if total == 0 else 2 * self.precision * self.recall / total


def precision_recall[T](found: Iterable[T], expected: Iterable[T]) -> PrecisionRecall:
    """Precision and recall of a set of extracted facts against the golden set."""
    found_set, expected_set = set(found), set(expected)
    hits = len(found_set & expected_set)
    precision = hits / len(found_set) if found_set else (1.0 if not expected_set else 0.0)
    recall = hits / len(expected_set) if expected_set else 1.0
    return PrecisionRecall(precision, recall)
