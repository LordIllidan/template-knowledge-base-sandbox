"""OpenTelemetry: traces of HTTP requests, SQL, outgoing HTTP and language model calls; metrics of model tokens
and of the job queue; JSON logs that carry the trace id. Spans and metrics are exported over OTLP/HTTP when
OTEL_EXPORTER_OTLP_ENDPOINT is set (an OpenTelemetry Collector, Grafana, Honeycomb, Azure Monitor, ...);
without it the instrumentation stays inert and costs next to nothing."""

import json
import logging
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.metrics import CallbackOptions, Observation
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter

from kb.application.usage import UsageMeter

_TRACER = trace.get_tracer("kb")
_state = {"configured": False}  # providers can be set once per process


def configure(
    service_name: str,
    endpoint: str = "",
    *,
    span_exporter: SpanExporter | None = None,
    metric_reader: MetricReader | None = None,
) -> bool:
    """Install tracer and meter providers (once per process) and instrument psycopg and httpx. Exporters:
    OTLP/HTTP at `endpoint`, or the given ones (tests). Returns False when there is nothing to export to."""
    if _state["configured"] or not (endpoint or span_exporter or metric_reader):
        return _state["configured"]
    resource = Resource.create({"service.name": service_name})
    tracer_provider = TracerProvider(resource=resource)
    if span_exporter is not None:
        tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
    else:
        tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces")))
    readers = [metric_reader] if metric_reader is not None else []
    if endpoint and metric_reader is None:
        readers.append(PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics")))
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=readers))
    # The instrumentation packages ship without full type hints.
    PsycopgInstrumentor().instrument(enable_commenter=False)  # type: ignore[no-untyped-call]
    HTTPXClientInstrumentor().instrument()  # type: ignore[no-untyped-call]
    _state["configured"] = True
    return True


def instrument_app(app: Any) -> None:
    """Server spans and the http.server.request.duration metric for every API request."""
    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz")


@contextmanager
def model_call(purpose: str, model: str) -> Iterator[trace.Span]:
    """A span for one language model call (GenAI semantic conventions); usage is added by `record_tokens`."""
    with _TRACER.start_as_current_span(
        f"{purpose} {model}",
        kind=trace.SpanKind.CLIENT,
        attributes={
            "gen_ai.system": "anthropic",
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": model,
            "kb.purpose": purpose,
        },
    ) as span:
        yield span


def record_tokens(input_tokens: int, output_tokens: int, response_model: str) -> None:
    span = trace.get_current_span()
    span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
    span.set_attribute("gen_ai.response.model", response_model)


def register_metrics(usage: UsageMeter, queue_stats: Callable[[], tuple[int, float]]) -> None:
    """Observable metrics read when exported: tokens per model (from the UsageMeter) and the job queue."""
    meter = metrics.get_meter("kb")

    def tokens(_: CallbackOptions) -> Iterable[Observation]:
        for model, used in usage.snapshot().items():
            yield Observation(used.input_tokens, {"gen_ai.request.model": model, "gen_ai.token.type": "input"})
            yield Observation(used.output_tokens, {"gen_ai.request.model": model, "gen_ai.token.type": "output"})

    def pending(_: CallbackOptions) -> Iterable[Observation]:
        yield Observation(queue_stats()[0])

    def oldest(_: CallbackOptions) -> Iterable[Observation]:
        yield Observation(queue_stats()[1])

    meter.create_observable_counter("kb.model.tokens", [tokens], unit="{token}", description="Tokens by model")
    meter.create_observable_gauge("kb.queue.pending", [pending], unit="{job}", description="Jobs waiting")
    meter.create_observable_gauge(
        "kb.queue.oldest_age", [oldest], unit="s", description="Age of the oldest waiting job (sync and extraction lag)"
    )


class JsonFormatter(logging.Formatter):
    """One JSON object per line with the trace and span id of the current span (log <-> trace correlation)."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        context = trace.get_current_span().get_span_context()
        if context.is_valid:  # nosemgrep: is-function-without-parentheses -- a property, not a method
            entry["trace_id"] = format(context.trace_id, "032x")
            entry["span_id"] = format(context.span_id, "016x")
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)
