from collections.abc import Sequence

from kb.application.answering import AnsweringService
from kb.application.communities import CommunityService
from kb.application.search import SearchService
from kb.domain.model import ParsedDocument, Principal
from kb.domain.text import TextChunk
from tests.unit.fakes import (
    NS,
    ComponentDetector,
    FakeEmbedder,
    FakeGraph,
    FakeLanguageModel,
    InMemoryKnowledgeBase,
    sample_ontology,
)

EVERYONE = Principal("u")
MANAGER = Principal("m", frozenset({"management"}))


class Summarizer:
    version = "test:v1"

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def summarize(self, facts: Sequence[str]) -> tuple[str, str]:
        self.calls.append(list(facts))
        return f"Grupa {len(self.calls)}", " ".join(facts)


class Setup:
    def __init__(self) -> None:
        self.store = InMemoryKnowledgeBase()
        self.summarizer = Summarizer()
        ontology = sample_ontology()
        self.service = CommunityService(
            self.store, self.store, self.store, ComponentDetector(), self.summarizer, ontology, min_size=3
        )
        search = SearchService(self.store, self.store, FakeGraph(), FakeEmbedder(), ontology)
        self.answering = AnsweringService(search, FakeLanguageModel(), self.service)

    def chunk(self, text: str, acl: tuple[str, ...] = ()) -> int:
        document_id = self.store.save_document("s", ParsedDocument(text, text, text, acl))
        return self.store.apply_chunk_changes(document_id, {}, [TextChunk(0, "", text, text)], [], text)[0]

    def fact(self, subject: str, relation: str, obj: str, chunk_id: int) -> None:
        classes = {"worksFor": ("Person", "Organization"), "manufactures": ("Organization", "Product")}[relation]
        s, _ = self.store.resolve_entity(subject, f"{NS}{classes[0]}", None)
        o, _ = self.store.resolve_entity(obj, f"{NS}{classes[1]}", None)
        r = self.store.upsert_relation(f"{NS}{relation}", s, o)
        self.store.add_evidence(chunk_id, "x", [s, o], [r])


def nordwind(setup: Setup, acl: tuple[str, ...] = ()) -> None:
    chunk = setup.chunk("Nordwind: zespół i produkty.", acl)
    setup.fact("Anna", "worksFor", "Nordwind", chunk)
    setup.fact("Nordwind", "manufactures", "Aura 12", chunk)


def test_communities_are_summarized_once_per_set_of_facts() -> None:
    setup = Setup()
    nordwind(setup)
    small = setup.chunk("Jan.")
    setup.fact("Jan", "worksFor", "Beta", small)

    first = setup.service.refresh()
    second = setup.service.refresh()

    assert (first.communities, first.summarized) == (1, 1)
    assert (second.summarized, second.kept) == (0, 1)
    (community,) = setup.service.visible(EVERYONE)
    assert "Anna — pracuje dla — Nordwind" in community.summary


def test_a_new_fact_resummarizes_and_replaces_the_community() -> None:
    setup = Setup()
    nordwind(setup)
    setup.service.refresh()

    setup.fact("Ewa", "worksFor", "Nordwind", setup.chunk("Ewa."))
    report = setup.service.refresh()

    assert report.summarized == 1
    assert len(setup.store.saved_communities) == 1
    assert "Ewa" in setup.service.visible(EVERYONE)[0].summary


def test_summaries_of_restricted_facts_are_visible_only_to_their_readers() -> None:
    setup = Setup()
    nordwind(setup, acl=("management",))
    setup.service.refresh()

    assert setup.service.visible(EVERYONE) == []
    assert len(setup.service.visible(MANAGER)) == 1


def test_overview_questions_are_answered_from_community_summaries() -> None:
    setup = Setup()
    nordwind(setup)
    setup.service.refresh()
    (community,) = setup.service.visible(EVERYONE)

    answer = setup.answering.answer("Jakie są główne obszary działalności?", EVERYONE, "auto")
    specific = setup.answering.mode_for("Ile trwa gwarancja?", "auto")

    assert answer.grounded
    assert [c.document_uri for c in answer.citations] == [f"community:{community.id}"]
    assert specific == "local"
    assert not Setup().answering.answer("Podsumuj bazę", EVERYONE, "global").grounded
