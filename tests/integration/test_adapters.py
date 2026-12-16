"""Adapters for external systems without the network: language models (Claude request shape, recordings),
embeddings over HTTP, connectors, the MCP server and the CLI."""

import asyncio
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from kb.application.ports import EmbeddingSpace
from kb.application.usage import ModelUsage, UsageMeter
from kb.bootstrap import Container
from kb.cli import main
from kb.domain.model import SearchHit
from kb.infrastructure.connectors import FilesystemConnector, HttpConnector
from kb.infrastructure.embedders import OpenAICompatibleEmbedder
from kb.infrastructure.llm import (
    ClaudeCommunitySummarizer,
    ClaudeContextualizer,
    ClaudeJudge,
    ClaudeLanguageModel,
    FactListSummarizer,
    NoLanguageModel,
    RecordedLanguageModel,
    TitleContextualizer,
    extraction_schema,
    ontology_brief,
    parse_extraction,
    parse_partial_date,
)
from kb.infrastructure.ontology_rdf import load_ontology
from kb.infrastructure.rerankers import ClaudeReranker, HttpReranker
from kb.mcp_server.server import create_server
from tests.integration.conftest import ROOT

pytestmark = pytest.mark.integration

ONTOLOGY = load_ontology(ROOT / "ontology")
NS = ONTOLOGY.namespace
HIT = SearchHit(7, "g.md", "Gwarancja", "", "Gwarancja trwa 5 lat. Serwis 48 h.", 0.0, ())


class StubMessages:
    """Records the request and returns a canned Messages API response."""

    def __init__(self, text: str, stop_reason: str = "end_turn", usage: SimpleNamespace | None = None) -> None:
        self.requests: list[dict[str, Any]] = []
        self._response = SimpleNamespace(
            stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)], usage=usage
        )

    def create(self, **request: Any) -> SimpleNamespace:
        self.requests.append(request)
        return self._response


def stub_client(text: str, stop_reason: str = "end_turn", usage: SimpleNamespace | None = None) -> Any:
    messages = StubMessages(text, stop_reason, usage)
    return SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=messages))


def test_extraction_schema_allows_only_ontology_types() -> None:
    schema = extraction_schema(ONTOLOGY)

    entity_types = schema["properties"]["entities"]["items"]["properties"]["type"]["enum"]
    relation_types = schema["properties"]["relations"]["items"]["properties"]["relation"]["enum"]
    assert {"Person", "Organization", "Product"} <= set(entity_types)
    assert "worksFor (Person -> Organization, dated)" in ontology_brief(ONTOLOGY)
    assert "worksFor" in relation_types


def test_partial_dates_become_period_bounds() -> None:
    assert parse_partial_date("2019") == date(2019, 1, 1)
    assert parse_partial_date("2019", end=True) == date(2019, 12, 31)
    assert parse_partial_date("2019-02", end=True) == date(2019, 2, 28)
    assert parse_partial_date("2019-12", end=True) == date(2019, 12, 31)
    assert parse_partial_date("2019-05-14") == date(2019, 5, 14)
    assert parse_partial_date("wczoraj") is None
    assert parse_partial_date(None) is None
    data = {"relations": [{"subject": "A", "relation": "worksFor", "object": "B", "valid_from": "2020-03"}]}
    assert parse_extraction(data, ONTOLOGY).relations[0].valid_from == date(2020, 3, 1)


def test_model_output_is_mapped_back_to_iris() -> None:
    data = {
        "entities": [{"name": "Anna", "type": "Person"}, {"name": "X", "type": "Planet"}],
        "relations": [{"subject": "Anna", "relation": "worksFor", "object": "Acme"}],
    }

    extraction = parse_extraction(data, ONTOLOGY)

    assert extraction.entities[0].class_iri == f"{NS}Person"
    assert extraction.entities[1].class_iri == "Planet"
    assert extraction.relations[0].relation_iri == f"{NS}worksFor"


def test_claude_extraction_sends_the_ontology_schema() -> None:
    client = stub_client(json.dumps({"entities": [{"name": "Anna", "type": "Person"}], "relations": []}))
    model = ClaudeLanguageModel("claude-haiku-5-5", "claude-opus-5-5", client)

    extraction = model.extract("Anna pracuje.", ONTOLOGY)

    request = client.messages.requests[0]
    assert request["model"] == "claude-haiku-5-5"
    assert request["output_config"]["format"]["schema"] == extraction_schema(ONTOLOGY)
    assert "<fragment>" in request["messages"][0]["content"]
    assert [e.name for e in extraction.entities] == ["Anna"]


def test_claude_answer_cites_and_falls_back_on_refusal_server_side() -> None:
    client = stub_client(json.dumps({"answer": "Pięć lat.", "citations": [7]}))
    model = ClaudeLanguageModel("claude-haiku-5-5", "claude-opus-5-5", client)

    draft = model.answer("Ile trwa gwarancja?", [HIT])

    request = client.beta.messages.requests[0]
    assert (request["model"], request["fallbacks"]) == ("claude-opus-5-5", "default")
    assert '<source id="7"' in request["messages"][0]["content"]
    assert (draft.text, draft.cited_chunk_ids) == ("Pięć lat.", (7,))


def test_claude_usage_counts_cache_tokens_as_input() -> None:
    usage = UsageMeter()
    tokens = SimpleNamespace(
        input_tokens=100, cache_creation_input_tokens=50, cache_read_input_tokens=None, output_tokens=20
    )
    model = ClaudeLanguageModel("claude-haiku-5-5", "claude-opus-5-5", stub_client(json.dumps({}), usage=tokens), usage)

    model.extract("Anna pracuje.", ONTOLOGY)

    assert usage.snapshot() == {"claude-haiku-5-5": ModelUsage(1, 150, 20)}


def test_claude_judge_grades_against_reference_and_sources() -> None:
    usage = UsageMeter()
    tokens = SimpleNamespace(input_tokens=10, output_tokens=5)
    client = stub_client(json.dumps({"correctness": 1.4, "groundedness": -0.2, "reason": "ok"}), usage=tokens)
    judge = ClaudeJudge("claude-opus-5-5", client, usage)

    judgement = judge.judge("Ile trwa gwarancja?", "5 lat", "Pięć lat [7].", [HIT])

    request = client.messages.requests[0]
    assert request["model"] == "claude-opus-5-5"
    assert request["output_config"]["format"]["schema"]["required"] == ["correctness", "groundedness", "reason"]
    assert "<reference_answer>5 lat</reference_answer>" in request["messages"][0]["content"]
    assert '<source id="7"' in request["messages"][0]["content"]
    assert (judgement.correctness, judgement.groundedness, judgement.reason) == (1.0, 0.0, "ok")
    assert usage.snapshot()["claude-opus-5-5"] == ModelUsage(1, 10, 5)


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_claude_incomplete_responses_are_errors(stop_reason: str) -> None:
    model = ClaudeLanguageModel("a", "b", stub_client("{}", stop_reason))

    with pytest.raises(RuntimeError):
        model.extract("tekst", ONTOLOGY)


def test_recorded_model_replays_recordings_and_falls_back_to_the_gazetteer() -> None:
    model = RecordedLanguageModel(ROOT / "eval" / "recordings")

    recorded = model.extract("Anna Kowalska pracuje dla Nordwind Sp. z o.o. jako dyrektor ds. jakości.", ONTOLOGY)
    gazetteer = model.extract("Produkt spełnia wymagania GDPR i dyrektywy Ekoprojekt.", ONTOLOGY)

    assert len(recorded.relations) == 1
    assert sorted(e.name for e in gazetteer.entities) == ["Ekoprojekt", "RODO"]
    assert model.answer("?", [HIT]).cited_chunk_ids == (7,)
    assert model.answer("?", []).cited_chunk_ids == ()


def test_without_a_model_extraction_is_empty_and_answers_are_refused() -> None:
    assert NoLanguageModel().extract("x", ONTOLOGY).entities == ()
    with pytest.raises(RuntimeError, match="LLM_PROVIDER"):
        NoLanguageModel().answer("?", [HIT])


def test_openai_compatible_embedder_orders_vectors_and_checks_dimensions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer key"
        return httpx.Response(
            200, json={"data": [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}]}
        )

    client = httpx.Client(base_url="http://embed", transport=httpx.MockTransport(handler))
    embedder = OpenAICompatibleEmbedder(EmbeddingSpace("s", "m", 2), "http://embed", "key", client)
    wrong = OpenAICompatibleEmbedder(EmbeddingSpace("s", "m", 3), "http://embed", "key", client)

    assert embedder.embed(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert embedder.embed([]) == []
    with pytest.raises(ValueError, match="dimension"):
        wrong.embed(["a", "b"])


def test_connectors_stay_inside_their_boundaries(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("# A", "utf-8")
    files = FilesystemConnector(tmp_path)
    web = HttpConnector(
        httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, text="<p>x</p>", headers={"content-type": "text/html; charset=utf-8"})
            )
        )
    )

    assert [d.uri for d in files.fetch({"path": "docs"})] == ["a.md"]
    with pytest.raises(ValueError, match="outside"):
        list(files.fetch({"path": "../.."}))
    with pytest.raises(FileNotFoundError):
        list(files.fetch({"path": "missing"}))
    assert [d.media_type for d in web.fetch({"urls": ["https://example.org/a"]})] == ["text/html"]
    with pytest.raises(ValueError, match="http"):
        list(web.fetch({"urls": ["file:///etc/passwd"]}))


def test_mcp_tools_answer_from_the_knowledge_base(kb: Container) -> None:
    server = create_server(kb)

    async def call(name: str, arguments: dict[str, Any]) -> str:
        return json.dumps((await server.call_tool(name, arguments)).model_dump(), ensure_ascii=False)

    assert "gwarancja.md" in asyncio.run(call("search", {"query": "gwarancja pompy ciepła"}))
    assert "Anna Kowalska" in asyncio.run(call("expand_entity", {"query": "Anna Kowalska", "hops": 1}))
    assert '"grounded": true' in asyncio.run(call("answer", {"question": "Ile trwa gwarancja?"}))
    assert "worksFor" in asyncio.run(call("ontology", {}))
    assert "[]" in asyncio.run(call("path_between", {"from_entity_id": -1, "to_entity_id": -2}))
    queue = asyncio.run(call("curation_queue", {"limit": 5}))
    assert '"rejected_facts"' in queue
    assert '"merge_candidates"' in queue


def test_cli_checks_ontology_runs_eval_and_rebuilds_the_graph(
    kb: Container, database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("LLM_PROVIDER", "recorded")

    assert main(["ontology", "lint"]) == 0
    assert main(["migrate"]) == 0
    assert main(["eval"]) == 0, capsys.readouterr().out
    assert main(["ontology", "validate"]) == 0
    assert main(["graph-rebuild"]) == 0
    assert main(["worker", "--once"]) == 0
    assert "recall@" in capsys.readouterr().out
    assert main(["ontology", "fingerprint"]) == 0
    assert main(["ontology", "migrate"]) == 0
    assert main(["ontology", "diff"]) == 0
    assert main(["communities"]) == 0
    assert main(["entities", "find"]) == 0
    assert main(["entities", "list", "--status", "rejected"]) == 0
    assert "new candidates:" in capsys.readouterr().out
    assert main(["entities", "merge", "999999"]) == 1
    assert main(["entities", "reject", "999999"]) == 1
    assert "no open merge candidate" in capsys.readouterr().err


def test_http_reranker_speaks_the_cohere_and_tei_shapes() -> None:
    requests: list[dict[str, Any]] = []

    def cohere(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, json={"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]}
        )

    def tei(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=[{"index": 0, "score": 0.7}, {"index": 5, "score": 1.0}])

    usage = UsageMeter()
    hosted = HttpReranker(
        "https://r",
        "key",
        "rerank-2",
        client=httpx.Client(base_url="https://r", transport=httpx.MockTransport(cohere)),
        usage=usage,
    )
    local = HttpReranker(
        "https://r", "", "bge", "tei", client=httpx.Client(base_url="https://r", transport=httpx.MockTransport(tei))
    )

    assert hosted.scores("q", ["a", "b"]) == [0.1, 0.9]
    assert local.scores("q", ["a", "b"]) == [0.7, 0.0]
    assert hosted.scores("q", []) == []
    assert requests[0] == {"model": "rerank-2", "query": "q", "documents": ["a", "b"]}
    assert requests[1] == {"query": "q", "texts": ["a", "b"]}
    assert usage.snapshot() == {"rerank-2": ModelUsage(1, 0, 0)}


def test_http_reranker_retries_then_fails() -> None:
    sleeps: list[float] = []
    statuses = iter([503, 200])

    def flaky(_: httpx.Request) -> httpx.Response:
        status = next(statuses)
        return httpx.Response(status, json={"data": [{"index": 0, "relevance_score": 0.5}]} if status == 200 else None)

    client = httpx.Client(base_url="https://r", transport=httpx.MockTransport(flaky))
    broken = httpx.Client(base_url="https://r", transport=httpx.MockTransport(lambda _: httpx.Response(401)))

    assert HttpReranker("https://r", "k", "m", client=client, sleep=sleeps.append).scores("q", ["a"]) == [0.5]
    assert sleeps == [1.0]
    with pytest.raises(httpx.HTTPStatusError):
        HttpReranker("https://r", "k", "m", client=broken).scores("q", ["a"])


def test_claude_reranker_scores_numbered_passages() -> None:
    client = stub_client(
        json.dumps({"scores": [{"id": 1, "score": 0.8}, {"id": 0, "score": 1.7}, {"id": 9, "score": 1}]})
    )
    reranker = ClaudeReranker("claude-haiku-5-5", client)

    scores = reranker.scores("gwarancja", ["pierwszy", "drugi"])

    request = client.messages.requests[0]
    assert request["model"] == "claude-haiku-5-5"
    assert '<passage id="1">\ndrugi\n</passage>' in request["messages"][0]["content"]
    assert scores == [1.0, 0.8]
    assert reranker.scores("q", []) == []


def test_claude_contextualizer_caches_the_document_prefix() -> None:
    client = stub_client("Fragment polityki gwarancyjnej Nordwind o czasie reakcji serwisu.")
    contextualizer = ClaudeContextualizer("claude-haiku-5-5", client)

    contexts = contextualizer.contexts("Gwarancja", "# Gwarancja\n\nCała treść.", ["Serwis w 48 h.", "Pięć lat."])

    first, second = client.messages.requests
    assert first["messages"][0]["content"][0] == second["messages"][0]["content"][0]
    assert first["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert "Serwis w 48 h." in first["messages"][0]["content"][1]["text"]
    assert contexts == ["Fragment polityki gwarancyjnej Nordwind o czasie reakcji serwisu."] * 2
    assert contextualizer.version == "claude:claude-haiku-5-5:v1"
    assert ClaudeContextualizer("m", stub_client("x", "refusal")).contexts("t", "d", ["c"]) == [""]
    assert TitleContextualizer().contexts("Gwarancja", "d", ["a"]) == ["Dokument: Gwarancja"]


def test_community_summarizers_give_a_title_and_a_summary() -> None:
    client = stub_client(json.dumps({"title": "Nordwind i pompy", "summary": "Nordwind produkuje pompy."}))
    summarizer = ClaudeCommunitySummarizer("claude-haiku-5-5", client)

    assert summarizer.summarize(["Nordwind — produkuje — Aura 12"]) == ("Nordwind i pompy", "Nordwind produkuje pompy.")
    assert "<facts>" in client.messages.requests[0]["messages"][0]["content"]
    assert summarizer.version == "claude:claude-haiku-5-5:v1"
    assert FactListSummarizer().summarize(["A — x — B", "A — y — C"]) == ("A, B, C", "A — x — B. A — y — C.")
