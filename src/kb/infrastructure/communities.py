"""Community detection with networkx (Louvain, fixed seed: the same graph gives the same communities)."""

from collections.abc import Sequence

import networkx as nx


class LouvainDetector:
    def __init__(self, resolution: float = 1.0, seed: int = 7) -> None:
        self._resolution = resolution
        self._seed = seed

    def detect(self, edges: Sequence[tuple[int, int]]) -> list[list[set[int]]]:
        """Finest and coarsest Louvain levels (one level when they coincide); [] for an empty graph."""
        graph: nx.Graph[int] = nx.Graph()
        graph.add_edges_from((a, b) for a, b in edges if a != b)
        if graph.number_of_edges() == 0:
            return []
        levels = [
            [set(c) for c in level]
            for level in nx.community.louvain_partitions(graph, resolution=self._resolution, seed=self._seed)
        ]
        finest, coarsest = levels[0], levels[-1]
        ordered = sorted(finest, key=min), sorted(coarsest, key=min)
        return [ordered[0]] if len(levels) == 1 else [ordered[0], ordered[1]]
