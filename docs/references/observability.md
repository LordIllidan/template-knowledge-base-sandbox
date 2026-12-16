# Observability

OpenTelemetry (`src/kb/infrastructure/telemetry.py`) in the long-running processes (`kb serve`, `kb worker`,
`kb mcp`). Set `OTEL_EXPORTER_OTLP_ENDPOINT` (an OpenTelemetry Collector, e.g. `http://otel-collector:4318`) to
export over OTLP/HTTP; `OTEL_SERVICE_NAME` names the service. Without an endpoint nothing is exported.

## Traces

| Span | From | Attributes worth filtering on |
|---|---|---|
| `POST /api/search`, ... | FastAPI instrumentation (health checks excluded) | `http.route`, `http.response.status_code` |
| SQL statements | psycopg instrumentation | `db.system=postgresql`, `db.statement` |
| outgoing HTTP | httpx instrumentation (embeddings, rerank APIs, http connector) | `server.address` |
| `<purpose> <model>` | every Claude call (`extract`, `answer`, `judge`, `contextualize`, `summarize`, `rerank`) | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `kb.purpose` |

Input tokens include prompt-cache writes and reads.

## Metrics

| Metric | Meaning | Alert idea |
|---|---|---|
| `http.server.request.duration` | API latency per route (FastAPI instrumentation) | p95 of `/api/search` over budget |
| `kb.model.tokens` | tokens per model and type (input/output), cumulative | spend per day above budget |
| `kb.queue.pending` | jobs waiting (syncs, extraction, maintenance) | growing for an hour: add workers |
| `kb.queue.oldest_age` | seconds the oldest waiting job has waited: how far ingestion lags | above the sources' schedule |

## Logs

`LOG_FORMAT=json` (default in the image deployment and `compose.yaml`) writes one JSON object per line with
`trace_id` and `span_id` of the current span, so a log line leads to its trace. `LOG_LEVEL` sets the level.
