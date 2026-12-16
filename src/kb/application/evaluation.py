"""Quality evaluation of the knowledge base against eval/*.yaml: retrieval (recall@k, MRR), extraction
(precision/recall of golden facts) and, with `answers=True`, answers (judged correctness and groundedness,
share of grounded answers) plus the calls and tokens it cost. `kb eval` fails when a metric misses its
threshold. CI runs it offline (hash embedder, recorded extractions); `eval-live.yml` runs it against the
configured models with the thresholds of eval/live.yaml."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from kb.application.answering import AnsweringService
from kb.application.ports import AnswerJudge, LanguageModel
from kb.application.search import SearchService
from kb.application.usage import ModelUsage, UsageMeter, usage_between
from kb.domain.evaluation import precision_recall, recall_at_k, reciprocal_rank
from kb.domain.model import Judgement, Principal
from kb.domain.ontology import Ontology, local_name


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RetrievalCase(_Strict):
    question: str
    expect_documents: tuple[str, ...] = Field(min_length=1)
    groups: tuple[str, ...] = ()
    # Reference answer for the judge (`kb eval --answers`); cases without one are not answered.
    expected_answer: str | None = None


class ExtractionCase(_Strict):
    text: str
    expect: tuple[tuple[str, str, str], ...] = Field(description="(subject, relation local name, object)")


class Thresholds(_Strict):
    k: int = 5
    recall_at_k: float = Field(ge=0, le=1)
    mrr: float = Field(ge=0, le=1)
    extraction_precision: float = Field(default=0.0, ge=0, le=1)
    extraction_recall: float = Field(default=0.0, ge=0, le=1)
    # Answers (only with answers=True); None = reported, not gated.
    answer_correctness: float | None = Field(default=None, ge=0, le=1)
    answer_groundedness: float | None = Field(default=None, ge=0, le=1)
    grounded_rate: float | None = Field(default=None, ge=0, le=1)
    # Cost of the whole run: all models' input + output tokens.
    max_total_tokens: int | None = Field(default=None, ge=1)


class EvalSuite(_Strict):
    thresholds: Thresholds
    retrieval: tuple[RetrievalCase, ...] = ()
    extraction: tuple[ExtractionCase, ...] = ()


def parse_suite(data: Any) -> EvalSuite:
    return EvalSuite.model_validate(data)


def parse_thresholds(data: Any) -> Thresholds:
    """A thresholds file (eval/live.yaml): `thresholds:` replacing those of the suite."""
    return Thresholds.model_validate(dict(data or {}).get("thresholds", {}))


@dataclass(frozen=True, slots=True)
class AnswerResult:
    question: str
    answer: str
    grounded: bool
    correctness: float
    groundedness: float
    reason: str


@dataclass(slots=True)
class EvalReport:
    metrics: dict[str, float] = field(default_factory=dict[str, float])
    failures: list[str] = field(default_factory=list[str])
    misses: list[str] = field(default_factory=list[str])
    answers: list[AnswerResult] = field(default_factory=list[AnswerResult])
    usage: dict[str, ModelUsage] = field(default_factory=dict[str, ModelUsage])

    @property
    def passed(self) -> bool:
        return not self.failures

    def to_json(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "metrics": self.metrics,
            "failures": self.failures,
            "misses": self.misses,
            "answers": [asdict(a) for a in self.answers],
            "usage": {model: {**asdict(u), "tokens": u.tokens} for model, u in self.usage.items()},
        }

    def to_markdown(self) -> str:
        lines = [
            f"## Knowledge base eval: {'passed' if self.passed else 'FAILED'}",
            "",
            "| Metric | Value |",
            "|---|---|",
        ]
        lines += [f"| {name} | {value:.3f} |" for name, value in self.metrics.items()]
        if self.usage:
            lines += ["", "| Model | Calls | Input tokens | Output tokens |", "|---|---|---|---|"]
            lines += [f"| {m} | {u.calls} | {u.input_tokens} | {u.output_tokens} |" for m, u in self.usage.items()]
        if self.failures:
            lines += ["", "### Failures", *[f"- {f}" for f in self.failures]]
        weak = [a for a in self.answers if a.correctness < 1.0 or not a.grounded]
        if weak:
            lines += ["", "### Weakest answers", "| Question | Correct | Grounded | Judge |", "|---|---|---|---|"]
            lines += [
                f"| {a.question} | {a.correctness:.2f} | {a.groundedness:.2f} | {a.reason.replace('|', '/')} |"
                for a in sorted(weak, key=lambda a: a.correctness)[:10]
            ]
        return "\n".join(lines) + "\n"


class EvaluationService:
    def __init__(
        self,
        search: SearchService,
        model: LanguageModel,
        ontology: Ontology,
        answering: AnsweringService | None = None,
        judge: AnswerJudge | None = None,
        usage: UsageMeter | None = None,
    ) -> None:
        self._search = search
        self._model = model
        self._ontology = ontology
        self._answering = answering
        self._judge = judge
        self._usage = usage

    def run(self, suite: EvalSuite, *, answers: bool = False) -> EvalReport:
        report = EvalReport()
        before = self._usage.snapshot() if self._usage else {}
        t = suite.thresholds
        if suite.retrieval:
            recalls, ranks = self._retrieval(suite.retrieval, t.k, report)
            report.metrics[f"recall@{t.k}"] = sum(recalls) / len(recalls)
            report.metrics["mrr"] = sum(ranks) / len(ranks)
            self._gate(report, f"recall@{t.k}", t.recall_at_k)
            self._gate(report, "mrr", t.mrr)
            if self._search.reranks:
                # The same cases without the reranker: shows what it adds (not gated).
                recalls, ranks = self._retrieval(suite.retrieval, t.k, EvalReport(), rerank=False)
                report.metrics[f"recall@{t.k}_without_rerank"] = sum(recalls) / len(recalls)
                report.metrics["mrr_without_rerank"] = sum(ranks) / len(ranks)
        if suite.extraction:
            precision, recall = self._extraction(suite.extraction, report)
            report.metrics["extraction_precision"] = precision
            report.metrics["extraction_recall"] = recall
            self._gate(report, "extraction_precision", t.extraction_precision)
            self._gate(report, "extraction_recall", t.extraction_recall)
        if answers:
            self._answers([c for c in suite.retrieval if c.expected_answer], report)
            for metric, threshold in [
                ("answer_correctness", t.answer_correctness),
                ("answer_groundedness", t.answer_groundedness),
                ("grounded_rate", t.grounded_rate),
            ]:
                if threshold is not None and metric in report.metrics:
                    self._gate(report, metric, threshold)
        if self._usage:
            report.usage = usage_between(before, self._usage.snapshot())
            total = sum(u.tokens for u in report.usage.values())
            report.metrics["total_tokens"] = float(total)
            if t.max_total_tokens is not None and total > t.max_total_tokens:
                report.failures.append(f"total_tokens = {total} > limit {t.max_total_tokens}")
        return report

    def _retrieval(
        self, cases: Sequence[RetrievalCase], k: int, report: EvalReport, *, rerank: bool = True
    ) -> tuple[list[float], list[float]]:
        recalls: list[float] = []
        ranks: list[float] = []
        for case in cases:
            principal = Principal("eval", frozenset(case.groups))
            found = self._search.hybrid(case.question, principal, k * 3, rerank=rerank)
            uris = list(dict.fromkeys(hit.document_uri for hit in found))
            recalls.append(recall_at_k(uris, case.expect_documents, k))
            ranks.append(reciprocal_rank(uris, case.expect_documents))
            if recalls[-1] < 1.0:
                report.misses.append(f"{case.question!r}: expected {list(case.expect_documents)}, got {uris[:k]}")
        return recalls, ranks

    def _extraction(self, cases: Sequence[ExtractionCase], report: EvalReport) -> tuple[float, float]:
        found: set[tuple[int, str, str, str]] = set()
        expected: set[tuple[int, str, str, str]] = set()
        for number, case in enumerate(cases):
            checked = self._ontology.check(self._model.extract(case.text, self._ontology))
            facts = {
                (number, r.subject.casefold(), local_name(r.relation_iri), r.object.casefold())
                for r in checked.relations
            }
            golden = {(number, s.casefold(), rel, o.casefold()) for s, rel, o in case.expect}
            found |= facts
            expected |= golden
            report.misses.extend(f"missing fact {s} {rel} {o}" for _, s, rel, o in sorted(golden - facts))
        result = precision_recall(found, expected)
        return result.precision, result.recall

    def _answers(self, cases: Sequence[RetrievalCase], report: EvalReport) -> None:
        if self._answering is None or self._judge is None:
            report.failures.append("answer evaluation needs a language model and a judge (LLM_PROVIDER=claude)")
            return
        if not cases:
            report.failures.append("answer evaluation needs retrieval cases with expected_answer")
            return
        for case in cases:
            answer = self._answering.answer(case.question, Principal("eval", frozenset(case.groups)))
            if answer.grounded:
                judgement = self._judge.judge(case.question, case.expected_answer or "", answer.text, answer.citations)
            else:
                # Withheld from users: counts as wrong and unsupported, no judge call needed.
                judgement = Judgement(0.0, 0.0, "not grounded: the answer was withheld")
            report.answers.append(
                AnswerResult(
                    case.question,
                    answer.text,
                    answer.grounded,
                    judgement.correctness,
                    judgement.groundedness,
                    judgement.reason,
                )
            )
        count = len(report.answers)
        report.metrics["answer_correctness"] = sum(a.correctness for a in report.answers) / count
        report.metrics["answer_groundedness"] = sum(a.groundedness for a in report.answers) / count
        report.metrics["grounded_rate"] = sum(a.grounded for a in report.answers) / count

    @staticmethod
    def _gate(report: EvalReport, metric: str, threshold: float) -> None:
        if report.metrics[metric] < threshold:
            report.failures.append(f"{metric} = {report.metrics[metric]:.3f} < threshold {threshold:.3f}")
