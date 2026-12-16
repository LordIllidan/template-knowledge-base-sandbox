"""Retrieval: hybrid search (full-text + vector, fused by rank, optionally reranked), graph expansion around
the entities of a question, and paths between two entities. Every result respects the caller's ACL."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import date

from kb.application.ports import Embedder, GraphIndex, KnowledgeStore, Reranker, SearchIndex
from kb.domain.fusion import reciprocal_rank_fusion
from kb.domain.model import EntityView, Principal, SearchHit, Subgraph
from kb.domain.ontology import Ontology
from kb.domain.text import search_terms

MAX_HOPS = 3
CANDIDATES = 50


class SearchService:
    def __init__(
        self,
        index: SearchIndex,
        knowledge: KnowledgeStore,
        graph: GraphIndex,
        embedder: Embedder,
        ontology: Ontology,
        reranker: Reranker | None = None,
        rerank_candidates: int = 30,
    ) -> None:
        self._index = index
        self._knowledge = knowledge
        self._graph = graph
        self._embedder = embedder
        self._ontology = ontology
        self._reranker = reranker
        self._rerank_candidates = rerank_candidates

    @property
    def reranks(self) -> bool:
        return self._reranker is not None

    def hybrid(self, query: str, principal: Principal, k: int = 10, *, rerank: bool = True) -> list[SearchHit]:
        """Full-text (with SKOS synonyms and narrower concepts) and vector rankings fused with RRF; with a
        reranker, the top `rerank_candidates` (only chunks the caller may see) are reordered by it."""
        query = query.strip()
        if not query:
            return []
        expansion = self._ontology.expansion_terms(query)
        text_ranking = self._index.text_search([*search_terms(query), *expansion], principal, CANDIDATES)
        vector = self._embedder.embed([query])[0]
        vector_ranking = self._index.vector_search(self._embedder.space, vector, principal, CANDIDATES)
        reranking = rerank and self._reranker is not None
        fused = reciprocal_rank_fusion({"text": text_ranking, "vector": vector_ranking})
        fused = fused[: max(k, self._rerank_candidates) if reranking else k]
        hits = {hit.chunk_id: hit for hit in self._index.hits([r.item for r in fused], principal)}
        ranked = [
            SearchHit(h.chunk_id, h.document_uri, h.title, h.heading, h.content, r.score, r.channels)
            for r in fused
            if (h := hits.get(r.item)) is not None
        ]
        if not reranking or self._reranker is None or not ranked:
            return ranked[:k]
        scores = self._reranker.scores(query, [f"{h.title}\n{h.heading}\n{h.content}" for h in ranked])
        order = sorted(range(len(ranked)), key=lambda i: -scores[i])  # stable: ties keep the fused order
        return [replace(ranked[i], score=scores[i], channels=(*ranked[i].channels, "rerank")) for i in order[:k]]

    def seed_entities(self, query: str, principal: Principal, limit: int = 5) -> list[EntityView]:
        """Entities a question is about (that the caller may know of): matching names and concept labels
        first, then the nearest descriptions."""
        by_label = self._knowledge.entities_by_label(query, limit * 2)
        vector = self._embedder.embed([query])[0]
        by_vector = self._index.entity_vector_search(self._embedder.space, vector, limit * 2)
        candidates = list(dict.fromkeys([e.id for e in by_label] + by_vector))
        return self._knowledge.entities(self._index.visible_entities(candidates, principal)[:limit])

    def expand(
        self,
        principal: Principal,
        query: str = "",
        entity_ids: Sequence[int] = (),
        hops: int = 2,
        relation_iris: Sequence[str] = (),
        limit: int = 50,
        as_of: date | None = None,
    ) -> Subgraph:
        """The neighbourhood of the seed entities, limited to relations whose evidence the caller can see."""
        if not 1 <= hops <= MAX_HOPS:
            raise ValueError(f"hops must be between 1 and {MAX_HOPS}")
        unknown = [iri for iri in relation_iris if iri not in self._ontology.relations]
        if unknown:
            raise ValueError(f"unknown relation types: {', '.join(unknown)}")
        if entity_ids:
            seeds = self._knowledge.entities(self._index.visible_entities(list(entity_ids), principal))
        else:
            seeds = self.seed_entities(query, principal)
        relation_ids = self._graph.neighbourhood([s.id for s in seeds], hops, relation_iris)
        return self._subgraph(seeds, relation_ids, principal, as_of, limit)

    def paths(
        self, principal: Principal, from_id: int, to_id: int, max_hops: int = MAX_HOPS, as_of: date | None = None
    ) -> list[Subgraph]:
        """Ways two entities are connected, shortest first, each proven by visible chunks."""
        if not 1 <= max_hops <= MAX_HOPS:
            raise ValueError(f"max_hops must be between 1 and {MAX_HOPS}")
        seeds = self._knowledge.entities(self._index.visible_entities([from_id, to_id], principal))
        if len(seeds) < 2:
            return []
        result: list[Subgraph] = []
        for path in sorted(self._graph.paths(from_id, to_id, max_hops, limit=10), key=len):
            subgraph = self._subgraph(seeds, path, principal, as_of)
            if len(subgraph.relations) == len(path):
                result.append(subgraph)
        return result

    def _subgraph(
        self,
        seeds: Sequence[EntityView],
        relation_ids: Sequence[int],
        principal: Principal,
        as_of: date | None = None,
        limit: int | None = None,
    ) -> Subgraph:
        """Relations the caller may see (and, with `as_of`, valid on that day), up to `limit`."""
        relations = self._index.visible_relations(relation_ids, principal)
        if as_of is not None:
            relations = [r for r in relations if r.valid_on(as_of)]
        relations = relations[:limit] if limit is not None else relations
        entity_ids = list(
            dict.fromkeys([s.id for s in seeds] + [i for r in relations for i in (r.subject_id, r.object_id)])
        )
        chunk_ids = list(dict.fromkeys(c for r in relations for c in r.evidence_chunk_ids))
        return Subgraph(
            tuple(seeds),
            tuple(self._knowledge.entities(entity_ids)),
            tuple(relations),
            tuple(self._index.hits(chunk_ids, principal)),
        )
