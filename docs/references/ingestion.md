# Ingestion: feeding and updating the knowledge base

## Sources (`sources.yaml`)

| Field | Meaning |
|---|---|
| `id` | stable identifier (kebab-case); documents are unique per source and URI |
| `connector` | `filesystem` (`path` under `INGEST_ROOT`, `glob`), `http` (`urls`) or `git` (`url`, `ref`, `path`, `glob`); options are validated per connector; add more in `infrastructure/connectors.py` |
| `schedule_minutes` | the worker queues a sync when this much time passed since the last one (none = manual) |
| `chunking` | `max_chars`, `overlap_chars`; chunks follow Markdown headings and keep the heading path |
| `extraction_profile` | subset of the ontology for this source (`extraction_profiles`), or `enabled: false` |
| `acl` | groups that may see the documents; empty = everyone with `kb.read` |

The file is validated at startup and by `just ontology` (profiles against the ontology).

## Connectors and formats

| Connector | Reads | Boundary | Credentials |
|---|---|---|---|
| `filesystem` | files under `path` matching `glob` (default `**/*.md`) | `INGEST_ROOT`; symlinks skipped | none |
| `http` | the listed `urls` | http(s) only, no redirects | none |
| `confluence` | pages of space `space` at `url` (Confluence Cloud REST v2), as HTML with the title | https only | `CONFLUENCE_USER` (e-mail) + `CONFLUENCE_TOKEN` (API token) |
| `s3` | objects of `bucket` under `prefix` matching `glob` (default `**/*`); `endpoint` for MinIO/Ceph/R2, `region` | the bucket and prefix | standard AWS chain (`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`, role, profile), read-only policy |
| `sharepoint` | files of library `drive` (default Documents) of `site` (`host:/sites/name`) under `path`, folders recursively | the library and folder | Entra app, client credentials: `SHAREPOINT_TENANT_ID`, `SHAREPOINT_CLIENT_ID`, `SHAREPOINT_CLIENT_SECRET` (Sites.Selected) |
| `git` | files of `ref` (branch or tag) under `path` matching `glob` | https only; shallow bare clone per sync into a temporary directory, blobs read from the commit (no checkout: no symlinks, submodules or line-ending conversion) | `GIT_TOKEN` (+ `GIT_USERNAME`, default `x-access-token` for GitHub; `oauth2` for GitLab) as HTTP basic auth, read-only |

Every file is converted to Markdown before chunking (`infrastructure/parsers.py`), by media type from the
file extension (`media_type_of`) or the HTTP `Content-Type`:

| Format | Becomes |
|---|---|
| Markdown, text | as is |
| HTML | headings, paragraphs, lists; scripts, navigation and footers dropped |
| PDF | text layer, `## Strona N` per page (scans need OCR: plug in a converter such as docling behind `Parser`) |
| Word `.docx` | headings (`Title`, `Heading N`), paragraphs, lists, tables as Markdown tables, in document order |
| PowerPoint `.pptx` | `## Slajd N: title` per slide, text boxes, tables, speaker notes |
| Excel `.xlsx` | `## Arkusz name` per sheet as a Markdown table (cell values, first row as header), first 2000 rows |

Files above 20 MB are skipped. Permissions of the source systems are not mapped to document ACLs: set the
source's `acl`, and split a system into several sources when parts of it have different readers.

Scanned PDFs (no text layer) are sent to a self-hosted docling-serve (`OCR_URL`, path `OCR_CONVERT_PATH`,
default `/v1/convert/file`: check it against your docling-serve version); without it they become empty
documents.

## Webhooks

A source with `webhook: true` accepts `POST /api/sources/<id>/webhook` from the source system: GitHub and
Atlassian sign the body (`X-Hub-Signature-256`, HMAC-SHA256 with `WEBHOOK_SECRET`), GitLab sends the secret
(`X-Gitlab-Token`). A valid request queues a sync at once (rate limited as `webhook:<id>`, audited); the
schedule stays as a fallback for missed events. Invalid signature: 401; other sources: 404.

## Contextual chunks

A chunk alone often lacks what it is about ("the warranty lasts 5 years" — of which product?). With
`contextualize: true` on a source, every new chunk gets one or two sentences situating it in its document,
written by `LLM_CONTEXT_MODEL` (Claude, `LLM_PROVIDER=claude`) with the document as a cached prompt prefix, or
offline the document title. The context is embedded and full-text indexed (weight C) with the chunk, never
shown or cited. Its `context_version` (model + prompt version) is part of the document hash: a new version
re-contextualizes and re-embeds each chunk once, without re-extracting facts.

## Embeddings

| Provider | Settings | Use |
|---|---|---|
| `hash` (default) | `EMBEDDING_SPACE=hash-256` | development, CI, eval baselines: deterministic, lexical only |
| `openai` | `EMBEDDING_BASE_URL=https://api.openai.com/v1`, `EMBEDDING_MODEL=text-embedding-3-small`, `EMBEDDING_DIMENSIONS=1536`, `EMBEDDING_SPACE=openai-3-small-1536`, `EMBEDDING_API_KEY` | production default (`compose.yaml`, profile `app`); any OpenAI-compatible endpoint (Azure OpenAI, Ollama, vLLM, TEI) |

Requests go in batches of `EMBEDDING_BATCH_SIZE` (default 128); rate limits (429) and server errors are
retried with exponential backoff, honouring `Retry-After`. `EMBEDDING_SEND_DIMENSIONS=true` asks
`text-embedding-3-*` for shorter vectors (e.g. 512): smaller index, a little less recall; it is a new
embedding space. Every vector's dimension is checked against the space.

## Update semantics

| Event | What happens |
|---|---|
| Unchanged item | one hash comparison (title, text and ACL); nothing else |
| Changed item | chunks diffed by content hash: unchanged chunks keep their embeddings and facts; new chunks are embedded and queued for extraction; removed chunks delete their evidence |
| Removed item | document tombstoned, its chunks deleted; relations and entities no remaining chunk proves are pruned from the tables and the AGE graph |
| Empty listing | **nothing is deleted** (an outage or a wrong path looks the same); delete explicitly |
| Missing source directory, HTTP error | the sync fails, nothing changes; the job is retried with backoff |
| New embedding model | new `EMBEDDING_SPACE`: the worker backfills vectors; switch when complete |
| New extraction prompt/model/rules | bump `EXTRACTOR_VERSION`: the worker re-queues chunks without a run of the new version |

All steps are idempotent: a retried job repeats work without duplicating facts (unique constraints,
`ON CONFLICT`, evidence keyed by chunk and extractor).

## Running it

- `just sync [source...]` — now, in the foreground (local work, backfills).
- `kb worker` — production: scheduled syncs, extraction jobs, backfills; scale by running more workers
  (jobs are claimed with `SKIP LOCKED`).
- `POST /api/sources/{id}/sync` (scope `kb.admin`) — queue a sync, e.g. from a webhook of the source system.

## Adding a source kind (skill `add-source`)

Implement `Connector.fetch(options) -> Iterator[RawDocument]` in `infrastructure/connectors.py`: stay inside
the configured boundary (paths, hosts), raise on errors instead of returning nothing, set `acl` if the
source knows permissions, and register it in `bootstrap.py` and the `connector` literal of `Source`.
Integration-test it against a local fake server or directory, never the real system.
