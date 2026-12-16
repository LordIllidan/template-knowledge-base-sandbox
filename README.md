# kb-example

Example knowledge base (RAG + knowledge graph). Knowledge base for RAG and knowledge graphs on one PostgreSQL 18 database:
pgvector (semantic search), full-text search and Apache AGE (graph traversals in Cypher), driven by the
domain ontology in `ontology/` (OWL classes and relations, SKOS vocabularies, SHACL shapes).

## Start

```sh
just setup        # uv, dependencies, git hooks
just db           # PostgreSQL 18 + pgvector + Apache AGE in Docker (docker/postgres), migrations
just sync         # ingest sources.yaml (sample corpus in eval/corpus) and extract facts
just dev          # API on http://localhost:5100 (docs: /docs)
```

`just dev` runs offline: the hash embedder (lexical vectors, for development and CI only) and recorded or
gazetteer extraction. `just up` runs the image (API + worker) with OpenAI embeddings
(`text-embedding-3-small`, 1536 dimensions; export `OPENAI_API_KEY`); add `LLM_PROVIDER=claude` and
`ANTHROPIC_API_KEY` for extraction and answers by Claude. Any OpenAI-compatible endpoint works the same way
(Azure OpenAI, Ollama, vLLM, TEI): set `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`.

## How it fits together

| Part | Where | What it does |
|---|---|---|
| Ontology | `ontology/core.ttl`, `concepts.ttl`, `shapes.ttl` | classes and relations extraction may produce; synonyms and hierarchies for normalization and query expansion; SHACL rules for the stored graph |
| Sources | `sources.yaml` | connectors (`filesystem`, `http`, `git`), schedule, chunking, extraction profile (ontology subset) and ACL per source; Markdown, text, HTML, PDF, DOCX, PPTX, XLSX |
| Ingestion | `kb worker` / `kb sync` | fetch -> Markdown -> hash -> chunks -> embeddings -> extraction jobs; unchanged documents are skipped, changed ones re-processed per chunk, removed ones take their facts with them |
| Extraction | `kb.application.extraction` | language model restricted to the ontology (JSON schema enums) -> domain/range check -> SKOS normalization -> relations with evidence; rejected facts stored for review |
| Storage | `migrations/` | tables are the truth (documents, chunks, entities, relations, evidence); AGE graph `knowledge` is a projection (`kb graph-rebuild`) |
| Retrieval | `POST /api/search`, `/api/graph/expand`, `GET /api/graph/paths`, `POST /api/answer` | hybrid search (full-text + vector, RRF), graph neighbourhood with evidence, paths between entities, grounded answers with citations; ACL in every query |
| Agents | `kb mcp` | MCP server with `search`, `expand_entity`, `path_between`, `answer`, `ontology` tools |
| Quality | `just check`, `just eval`, `just eval-live` | lint, types, unit + architecture + integration tests, ontology lint, retrieval/extraction thresholds; live eval with the real models: judged answers (correctness, groundedness) and token cost (`eval-live.yml`, weekly) |

Configuration (environment): `DATABASE_URL`, `EMBEDDING_PROVIDER` / `EMBEDDING_SPACE` / `EMBEDDING_MODEL` /
`EMBEDDING_DIMENSIONS` / `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_SEND_DIMENSIONS` /
`EMBEDDING_BATCH_SIZE`, `GIT_TOKEN` / `GIT_USERNAME`, `RERANK_PROVIDER` / `RERANK_MODEL` / `RERANK_STYLE` /
`RERANK_BASE_URL` / `RERANK_API_KEY` / `RERANK_CANDIDATES`, `LLM_PROVIDER` / `LLM_EXTRACTION_MODEL` /
`LLM_ANSWER_MODEL`, `AUTH_ISSUER` / `AUTH_AUDIENCE` / `AUTH_JWKS_URL` / `AUTH_GROUPS_CLAIM`, `PORT`.
A new embedding model gets a new `EMBEDDING_SPACE` name: it is indexed side by side (`kb worker` backfills)
and searched once you switch the variable.

After the first push, a repo admin runs `just protect` once: GitHub then blocks merges with red checks
and pushes to main (docs/references/quality-gates.md, Enforcement).

## Deploy

Kubernetes manifests (kustomize) in `deploy/`: `overlays/dev` with its own PostgreSQL, `overlays/prod` with an
external one; `just deploy-check` validates them. Runbook (deploy, secrets, migrations, scaling, backup and
restore, RPO/RTO): [docs/references/operations.md](docs/references/operations.md). Where PostgreSQL with
Apache AGE can run: [docs/decisions/0002-postgres-hosting.md](docs/decisions/0002-postgres-hosting.md).

## Quality

`just check` runs every gate locally (same as CI). Docs: [AGENTS.md](AGENTS.md),
[ARCHITECTURE.md](ARCHITECTURE.md), [docs/references/](docs/references/).

## Generated from

Copier template `knowledge-base` (`copier update --trust` pulls template improvements).
