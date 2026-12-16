"""Reciprocal rank fusion: merges rankings from search channels whose scores are not comparable."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

DEFAULT_K = 60


@dataclass(frozen=True, slots=True)
class FusedResult:
    item: int
    score: float
    channels: tuple[str, ...]


def reciprocal_rank_fusion(rankings: Mapping[str, Sequence[int]], k: int = DEFAULT_K) -> list[FusedResult]:
    """Score = sum over channels of 1 / (k + rank); ties keep the order of the first channel that ranked it.

    Full-text rank (ts_rank) and cosine distance live on different scales, so the ranks are fused instead of
    the scores (Cormack et al., 2009). `k` damps the weight of the top positions.
    """
    if k <= 0:
        raise ValueError("k must be positive")
    scores: dict[int, float] = {}
    channels: dict[int, list[str]] = {}
    for channel, ranking in rankings.items():
        for rank, item in enumerate(dict.fromkeys(ranking), start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
            channels.setdefault(item, []).append(channel)
    ordered = sorted(scores, key=lambda item: -scores[item])
    return [FusedResult(item, scores[item], tuple(channels[item])) for item in ordered]
