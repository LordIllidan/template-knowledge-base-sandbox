"""OpenTelemetry wiring: API server spans, SQL spans, language model spans with token usage, metrics of the
queue and tokens, JSON logs carrying the trace id. In-memory exporters instead of a collector."""

import json
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.metrics.export import InMemoryMetricReader, NumberDataPoint
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kb.api.app import create_app
from kb.application.usage import UsageMeter
from kb.bootstrap import Container
from kb.infrastructure import telemetry
from kb.infrastructure.db import Database
from kb.infrastructure.llm import ClaudeLanguageModel
from kb.infrastructure.ontology_rdf import load_ontology
from tests.integration.conftest import ROOT
from tests.integration.test_adapters import stub_client
from tests.integration.test_api import TokenTable, auth

pytestmark = pytest.mark.integration

SPANS = InMemorySpanExporter()
METRICS = InMemoryMetricReader()


@pytest.fixture(scope="module", autouse=True)
def configured() -> None:
    assert telemetry.configure("kb-test", span_exporter=SPANS, metric_reader=METRICS)
    assert telemetry.configure("kb-test", span_exporter=SPANS)  # second call keeps the first setup


def test_api_requests_and_sql_become_spans(kb: Container, database_url: str) -> None:
    app = create_app(kb, TokenTable())
    telemetry.instrument_app(app)
    database = Database(database_url, max_size=1)
    database.open()
    SPANS.clear()

    with TestClient(app) as client:
        assert client.post("/api/search", json={"query": "gwarancja"}, headers=auth("reader")).status_code == 200
    with database.transaction() as connection:
        connection.execute("SELECT 1")
    database.close()

    names = [s.name for s in SPANS.get_finished_spans()]
    assert any(name.startswith("POST /api/search") for name in names)
    assert any(s.attributes and s.attributes.get("db.system") == "postgresql" for s in SPANS.get_finished_spans())


def test_model_calls_carry_model_and_token_usage() -> None:
    usage = SimpleNamespace(input_tokens=120, output_tokens=30)
    model = ClaudeLanguageModel("claude-haiku-5-5", "claude-opus-5-5", stub_client("{}", usage=usage))
    SPANS.clear()

    model.extract("Anna pracuje.", load_ontology(ROOT / "ontology"))

    (span,) = [s for s in SPANS.get_finished_spans() if s.name == "extract claude-haiku-5-5"]
    assert span.kind == trace.SpanKind.CLIENT
    assert span.attributes is not None
    assert (span.attributes["gen_ai.usage.input_tokens"], span.attributes["gen_ai.usage.output_tokens"]) == (120, 30)


def test_queue_and_token_metrics_are_observed() -> None:
    meter = UsageMeter()
    meter.record("claude-haiku-5-5", 10, 2)
    telemetry.register_metrics(meter, lambda: (3, 42.0))

    data = METRICS.get_metrics_data()

    assert data is not None
    points = {
        m.name: [p.value for p in m.data.data_points if isinstance(p, NumberDataPoint)]
        for rm in data.resource_metrics
        for sm in rm.scope_metrics
        for m in sm.metrics
        if m.name.startswith("kb.")
    }
    assert points["kb.queue.pending"] == [3]
    assert points["kb.queue.oldest_age"] == [42.0]
    assert sorted(points["kb.model.tokens"]) == [2, 10]


def test_json_logs_carry_the_trace_id() -> None:
    record = logging.LogRecord("kb", logging.INFO, __file__, 1, "synced %s", ("docs",), None)
    formatter = telemetry.JsonFormatter()

    with trace.get_tracer("test").start_as_current_span("work") as span:
        line = json.loads(formatter.format(record))

    assert line["message"] == "synced docs"
    assert line["trace_id"] == format(span.get_span_context().trace_id, "032x")
    assert "trace_id" not in json.loads(formatter.format(record))
