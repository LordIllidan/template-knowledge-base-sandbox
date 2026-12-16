from kb.application.answering import NO_EVIDENCE, AnsweringService
from kb.application.ports import AnswerDraft
from kb.application.search import SearchService
from kb.domain.model import ParsedDocument, Principal
from kb.domain.text import TextChunk
from tests.unit.fakes import FakeEmbedder, FakeGraph, FakeLanguageModel, InMemoryKnowledgeBase, sample_ontology

USER = Principal("u")


def service(model: FakeLanguageModel, documents: dict[str, str]) -> tuple[AnsweringService, dict[str, int]]:
    store = InMemoryKnowledgeBase()
    embedder = FakeEmbedder()
    ids = {}
    for uri, text in documents.items():
        document_id = store.save_document("s", ParsedDocument(uri, uri, text))
        ids[uri] = store.apply_chunk_changes(document_id, {}, [TextChunk(0, "", text, uri)], [], uri)[0]
        store.store_chunk_embeddings(embedder.space, {ids[uri]: embedder.embed([text])[0]})
    search = SearchService(store, store, FakeGraph(), embedder, sample_ontology())
    return AnsweringService(search, model), ids


def test_answer_cites_the_sources_it_was_given() -> None:
    answering, ids = service(FakeLanguageModel(), {"g.md": "Gwarancja trwa pięć lat."})

    answer = answering.answer("Ile trwa gwarancja?", USER)

    assert answer.grounded
    assert [c.chunk_id for c in answer.citations] == [ids["g.md"]]


def test_answer_without_sources_says_so_without_calling_the_model() -> None:
    model = FakeLanguageModel(draft=AnswerDraft("zmyślone", (1,)))
    answering, _ = service(model, {})

    answer = answering.answer("Ile trwa gwarancja?", USER)

    assert (answer.text, answer.grounded) == (NO_EVIDENCE, False)


def test_answer_citing_nothing_is_not_grounded() -> None:
    answering, _ = service(FakeLanguageModel(draft=AnswerDraft("Pięć lat.", ())), {"g.md": "Gwarancja trwa pięć lat."})

    answer = answering.answer("Ile trwa gwarancja?", USER)

    assert (answer.text, answer.grounded) == (NO_EVIDENCE, False)


def test_answer_citing_invented_sources_is_not_grounded() -> None:
    answering, ids = service(
        FakeLanguageModel(draft=AnswerDraft("Pięć lat.", (999,))), {"g.md": "Gwarancja trwa pięć lat."}
    )

    answer = answering.answer("Ile trwa gwarancja?", USER)

    assert not answer.grounded
    assert ids["g.md"] not in [c.chunk_id for c in answer.citations]
