from collections.abc import Sequence
from typing import Any

import pytest
from pydantic import ValidationError

from kb.application.answering import AnsweringService
from kb.application.evaluation import EvaluationService, parse_suite, parse_thresholds
from kb.application.ports import AnswerDraft
from kb.application.search import SearchService
from kb.application.usage import ModelUsage, UsageMeter
from kb.domain.model import Judgement, ParsedDocument, SearchHit
from kb.domain.text import TextChunk
from tests.unit.fakes import (
    FakeEmbedder,
    FakeGraph,
    FakeJudge,
    FakeLanguageModel,
    FakeReranker,
    InMemoryKnowledgeBase,
    extraction,
    sample_ontology,
)


def evaluation(
    model: FakeLanguageModel | None = None,
    judge: FakeJudge | None = None,
    usage: UsageMeter | None = None,
    reranker: FakeReranker | None = None,
) -> EvaluationService:
    store = InMemoryKnowledgeBase()
    embedder = FakeEmbedder()
    for uri, text, acl in [
        ("gwarancja.md", "Gwarancja trwa pięć lat.", ()),
        ("plan.md", "Plan rozwoju na 2027 rok.", ("management",)),
    ]:
        document_id = store.save_document("s", ParsedDocument(uri, uri, text, acl))
        chunk_id = store.apply_chunk_changes(document_id, {}, [TextChunk(0, "", text, uri)], [], uri)[0]
        store.store_chunk_embeddings(embedder.space, {chunk_id: embedder.embed([text])[0]})
    ontology = sample_ontology()
    search = SearchService(store, store, FakeGraph(), embedder, ontology, reranker)
    language_model = model or FakeLanguageModel()
    answering = AnsweringService(search, language_model)
    return EvaluationService(search, language_model, ontology, answering, judge, usage)


def test_retrieval_metrics_pass_their_thresholds() -> None:
    suite = parse_suite(
        {
            "thresholds": {"k": 2, "recall_at_k": 1.0, "mrr": 1.0},
            "retrieval": [
                {"question": "Ile trwa gwarancja?", "expect_documents": ["gwarancja.md"]},
                {"question": "Plan rozwoju?", "expect_documents": ["plan.md"], "groups": ["management"]},
            ],
        }
    )

    report = evaluation().run(suite)

    assert report.passed
    assert report.metrics == {"recall@2": 1.0, "mrr": 1.0}


def test_retrieval_below_threshold_fails_and_lists_the_miss() -> None:
    suite = parse_suite(
        {
            "thresholds": {"k": 2, "recall_at_k": 1.0, "mrr": 0.5},
            "retrieval": [{"question": "Plan rozwoju?", "expect_documents": ["plan.md"]}],
        }
    )

    report = evaluation().run(suite)

    assert not report.passed
    assert report.failures[0].startswith("recall@2 = 0.000")
    assert "plan.md" in report.misses[0]


def test_extraction_precision_and_recall_against_golden_facts() -> None:
    model = FakeLanguageModel(
        {"Anna": extraction([("Anna", "Person"), ("Acme", "Organization")], [("Anna", "worksFor", "Acme")])}
    )
    suite = parse_suite(
        {
            "thresholds": {"recall_at_k": 0, "mrr": 0, "extraction_precision": 1.0, "extraction_recall": 0.6},
            "extraction": [
                {"text": "Anna pracuje dla Acme.", "expect": [["Anna", "worksFor", "Acme"]]},
                {"text": "Beta produkuje Aurę.", "expect": [["Beta", "manufactures", "Aura"]]},
            ],
        }
    )

    report = evaluation(model).run(suite)

    assert report.metrics == {"extraction_precision": 1.0, "extraction_recall": 0.5}
    assert report.failures == ["extraction_recall = 0.500 < threshold 0.600"]
    assert report.misses == ["missing fact beta manufactures aura"]


def test_cases_without_expected_documents_are_rejected() -> None:
    with pytest.raises(ValidationError):
        parse_suite(
            {"thresholds": {"recall_at_k": 1, "mrr": 1}, "retrieval": [{"question": "?", "expect_documents": []}]}
        )


ANSWER_SUITE: dict[str, Any] = {
    "thresholds": {
        "k": 2,
        "recall_at_k": 0,
        "mrr": 0,
        "answer_correctness": 0.5,
        "answer_groundedness": 1.0,
        "grounded_rate": 1.0,
    },
    "retrieval": [
        {"question": "Ile trwa gwarancja?", "expect_documents": ["gwarancja.md"], "expected_answer": "pięć lat"},
        {
            "question": "Plan rozwoju?",
            "expect_documents": ["plan.md"],
            "groups": ["management"],
            "expected_answer": "2030",
        },
        {"question": "Bez odpowiedzi wzorcowej?", "expect_documents": ["gwarancja.md"]},
    ],
}


def test_answers_are_judged_and_gated_with_their_cost() -> None:
    judge = FakeJudge()
    usage = UsageMeter()
    usage.record("before", 1)
    service = evaluation(judge=judge, usage=usage)

    report = service.run(parse_suite(ANSWER_SUITE), answers=True)

    assert judge.judged == ["Ile trwa gwarancja?", "Plan rozwoju?"]
    assert report.metrics["answer_correctness"] == 0.5
    assert (report.metrics["answer_groundedness"], report.metrics["grounded_rate"]) == (1.0, 1.0)
    assert report.metrics["total_tokens"] == 0.0
    assert report.usage == {}
    assert report.passed
    assert "| Plan rozwoju? | 0.00 | 1.00 | differs |" in report.to_markdown()
    assert report.to_json()["answers"][0]["correctness"] == 1.0


def test_ungrounded_answers_count_as_wrong_without_asking_the_judge() -> None:
    judge = FakeJudge()
    model = FakeLanguageModel(draft=AnswerDraft("Zmyślone.", (999,)))

    report = evaluation(model, judge).run(parse_suite(ANSWER_SUITE), answers=True)

    assert judge.judged == []
    assert report.metrics["grounded_rate"] == 0.0
    assert "grounded_rate = 0.000 < threshold 1.000" in report.failures
    assert report.answers[0].reason.startswith("not grounded")


def test_answer_evaluation_without_a_judge_or_reference_answers_fails() -> None:
    no_judge = evaluation().run(parse_suite(ANSWER_SUITE), answers=True)
    no_reference = evaluation(judge=FakeJudge()).run(
        parse_suite({"thresholds": {"recall_at_k": 0, "mrr": 0}, "retrieval": [ANSWER_SUITE["retrieval"][2]]}),
        answers=True,
    )

    assert no_judge.failures == ["answer evaluation needs a language model and a judge (LLM_PROVIDER=claude)"]
    assert no_reference.failures == ["answer evaluation needs retrieval cases with expected_answer"]


def test_token_budget_and_thresholds_file_gate_the_run() -> None:
    usage = UsageMeter()

    class CountingJudge(FakeJudge):
        def judge(self, question: str, expected: str, answer: str, sources: Sequence[SearchHit]) -> Judgement:
            usage.record("judge", 600, 100)
            return super().judge(question, expected, answer, sources)

    thresholds = parse_thresholds({"thresholds": {"recall_at_k": 0, "mrr": 0, "max_total_tokens": 1000}})
    suite = parse_suite(ANSWER_SUITE).model_copy(update={"thresholds": thresholds})

    report = evaluation(judge=CountingJudge(), usage=usage).run(suite, answers=True)

    assert report.usage == {"judge": ModelUsage(2, 1200, 200)}
    assert report.failures == ["total_tokens = 1400 > limit 1000"]
    assert "| judge | 2 | 1200 | 200 |" in report.to_markdown()


def test_with_a_reranker_the_report_shows_retrieval_without_it() -> None:
    suite = parse_suite(
        {
            "thresholds": {"k": 1, "recall_at_k": 0, "mrr": 0},
            "retrieval": [{"question": "Ile trwa gwarancja?", "expect_documents": ["gwarancja.md"]}],
        }
    )

    report = evaluation(reranker=FakeReranker(favourite=("Plan",))).run(suite)

    assert set(report.metrics) == {"recall@1", "mrr", "recall@1_without_rerank", "mrr_without_rerank"}
    assert report.metrics["recall@1_without_rerank"] == 1.0
