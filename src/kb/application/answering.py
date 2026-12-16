"""RAG answers: context from hybrid search and the knowledge graph, an answer that must cite that context.
An answer citing nothing, or citing chunks it was not given, is not returned as grounded."""

import re
from typing import Literal

from kb.application.communities import CommunityService
from kb.application.ports import LanguageModel
from kb.application.search import SearchService
from kb.domain.model import Answer, Principal, SearchHit
from kb.domain.text import normalize_label

NO_EVIDENCE = "Nie znalazłem w bazie wiedzy źródeł, które pozwalają odpowiedzieć na to pytanie."
TEXT_CONTEXT = 8
GRAPH_CONTEXT = 4
GLOBAL_CONTEXT = 12
# Words that ask about the whole base rather than about something specific (mode "auto").
GLOBAL_MARKERS = frozenset(
    {
        "glowne",
        "glownych",
        "tematy",
        "tematow",
        "obszary",
        "podsumuj",
        "podsumowanie",
        "przeglad",
        "ogolnie",
        "main",
        "themes",
        "topics",
        "overview",
        "summarize",
        "summary",
        "overall",
    }
)

Mode = Literal["local", "global", "auto"]


class AnsweringService:
    def __init__(
        self, search: SearchService, model: LanguageModel, communities: CommunityService | None = None
    ) -> None:
        self._search = search
        self._model = model
        self._communities = communities

    def mode_for(self, question: str, mode: Mode) -> Literal["local", "global"]:
        if mode != "auto":
            return mode
        words = set(re.findall(r"\w+", normalize_label(question)))
        return "global" if self._communities is not None and words & GLOBAL_MARKERS else "local"

    def answer(self, question: str, principal: Principal, mode: Mode = "local") -> Answer:
        if self.mode_for(question, mode) == "global":
            return self._grounded(question, self.global_context(question, principal))
        return self._grounded(question, self.context(question, principal))

    def global_context(self, question: str, principal: Principal) -> list[SearchHit]:
        """Summaries of the communities the caller may see, as citable sources `community:<id>` (negative
        ids, so they never collide with chunks)."""
        if self._communities is None:
            return []
        return [
            SearchHit(-c.id, f"community:{c.id}", c.title, "", c.summary, 0.0, ("community",))
            for c in self._communities.relevant(question, principal, GLOBAL_CONTEXT)
        ]

    def _grounded(self, question: str, contexts: list[SearchHit]) -> Answer:
        if not contexts:
            return Answer(NO_EVIDENCE, (), grounded=False)
        draft = self._model.answer(question, contexts)
        by_id = {hit.chunk_id: hit for hit in contexts}
        cited = tuple(by_id[i] for i in dict.fromkeys(draft.cited_chunk_ids) if i in by_id)
        invented = [i for i in draft.cited_chunk_ids if i not in by_id]
        if not cited or invented:
            return Answer(NO_EVIDENCE, cited, grounded=False)
        return Answer(draft.text, cited, grounded=True)

    def context(self, question: str, principal: Principal) -> list[SearchHit]:
        """Top text hits plus the chunks proving relations around the question's entities, deduplicated."""
        hits = self._search.hybrid(question, principal, TEXT_CONTEXT)
        graph = self._search.expand(principal, query=question, hops=1, limit=GRAPH_CONTEXT * 3)
        seen = {hit.chunk_id for hit in hits}
        for hit in graph.evidence:
            if hit.chunk_id not in seen and len(hits) < TEXT_CONTEXT + GRAPH_CONTEXT:
                seen.add(hit.chunk_id)
                hits.append(hit)
        return hits
