# Uniform task interface shared by ALL repos in the system (system wrapper calls these).
# Requires: just, uv (Python 3.13 is installed by uv), Docker (database, integration tests).
# Agents: `just check` is the single pass/fail signal. Run it before saying "done".

port := env("PORT", "5100")
db_url := "postgresql://kb:kb-local-only@localhost:5432/kb_example"
# Offline defaults for local work: lexical hash embeddings, recorded/gazetteer extraction, dev auth.
local_env := "DATABASE_URL=" + db_url + " DATABASE_ROLE=kb_app LLM_PROVIDER=${LLM_PROVIDER:-recorded} AUTH_DEV_SUBJECT=${AUTH_DEV_SUBJECT:-dev}"
live_env := "DATABASE_URL=" + db_url + " DATABASE_ROLE=kb_app LLM_PROVIDER=claude EMBEDDING_PROVIDER=openai EMBEDDING_BASE_URL=https://api.openai.com/v1 EMBEDDING_MODEL=${EMBEDDING_MODEL:-text-embedding-3-small} EMBEDDING_SPACE=${EMBEDDING_SPACE:-openai-3-small-1536} EMBEDDING_DIMENSIONS=${EMBEDDING_DIMENSIONS:-1536} EMBEDDING_API_KEY=${OPENAI_API_KEY:?export OPENAI_API_KEY}"
# Kubernetes manifest checks (deploy-check), pinned by digest. kustomize v5.8.3, kubeconform v0.8.0
kustomize_image := "registry.k8s.io/kustomize/kustomize@sha256:429eda4a1c76a7de458d0c4ca3ded9b5d764899ff6bdaeccc1d98b1b6ee873e4"
kubeconform_image := "ghcr.io/yannh/kubeconform@sha256:faffaf43f95aa6425306e1ab8d6fcad72acb9049158f38e574c085ea1ec0f64e"
kubernetes_version := "1.34.0"

# List recipes
default:
    @just --list

# Python, dependencies (uv.lock), git hooks (lefthook, if installed)
setup:
    uv sync --locked
    sh -c 'if command -v lefthook >/dev/null 2>&1; then lefthook install; else echo "lefthook not installed: git hooks skipped (https://lefthook.dev)"; fi'

# PostgreSQL 18 + pgvector + Apache AGE (docker/postgres) and migrations
db:
    docker compose up -d --wait db
    {{local_env}} uv run kb migrate

# Database, API (http://localhost:5100) and worker from the image, OpenAI embeddings (OPENAI_API_KEY)
up:
    docker compose --profile app up -d --build --wait

db-down:
    docker compose --profile app down

# Ingest every source of sources.yaml now and run the extraction jobs (local database)
sync *sources: db
    {{local_env}} uv run kb sync {{sources}}

# API on http://localhost:{{port}} (docs: /docs). PORT=5101 just dev for parallel worktrees
dev: db
    {{local_env}} PORT={{port}} uv run kb serve

# Background worker: scheduled syncs, extraction jobs, backfills
worker: db
    {{local_env}} uv run kb worker

# MCP server on stdio (register in an agent: command `just mcp`; MCP_GROUPS=<acl groups>)
mcp:
    {{local_env}} uv run kb mcp

# Retrieval/extraction quality against eval/retrieval.yaml on the local database (after `just sync`)
eval:
    {{local_env}} uv run kb eval

# Live eval: OpenAI embeddings + Claude (extraction, answers, judge) on the local database, thresholds of
# eval/live.yaml; costs money (OPENAI_API_KEY, ANTHROPIC_API_KEY). Report: eval-report.json
eval-live: db
    {{live_env}} uv run kb sync
    {{live_env}} uv run kb eval --answers --thresholds eval/live.yaml --report eval-report.json ${GITHUB_STEP_SUMMARY:+--summary "$GITHUB_STEP_SUMMARY"}

# SHACL validation of the stored knowledge graph (ontology/shapes.ttl)
validate: db
    {{local_env}} uv run kb ontology validate

# Format all Python files
fmt:
    uv run ruff check --fix-only -q .
    uv run ruff format .

# Format one file (used by the agent PostToolUse hook)
fmt-file file:
    uv run ruff format -q "{{file}}"

# Check formatting without changing files
fmt-check:
    uv run ruff format --check .

# Lint (ruff), strict types (mypy), unused/missing dependencies (deptry)
lint:
    uv run ruff check .
    uv run mypy src tests
    uv run deptry src

# Ontology completeness (labels, definitions, domain/range, SKOS) and sources.yaml against the ontology
ontology:
    uv run kb ontology lint

# Write the OpenAPI document generated from code to docs/api/openapi.json (the committed contract)
openapi:
    sh -c 'uv run kb openapi > docs/api/openapi.json'

# Unit tests (domain, use cases with in-memory fakes; no I/O)
test-unit:
    uv run pytest tests/unit -q

# Architecture of the code and of the tests
arch:
    uv run pytest tests/architecture -q

# Integration tests: PostgreSQL 18 + pgvector + AGE (Testcontainers), API, MCP, CLI, eval thresholds
test-integration:
    uv run pytest tests/integration -q

# All tests with coverage (threshold in pyproject.toml; raise it as the code grows, never lower it)
test:
    uv run pytest --cov --cov-report=term --cov-report=html:coverage -q

# Fails when the build changed the committed API contract (docs/api/openapi.json): commit it consciously.
contract-check:
    sh -c 'if git rev-parse --git-dir >/dev/null 2>&1; then git diff --exit-code -- docs/api || { echo "docs/api/openapi.json changed: review the API change (breaking?) and commit it."; exit 1; }; else echo "not a git repo: contract drift check skipped"; fi'

# Fast gate for the agent Stop hook: format + lint + types + ontology + OpenAPI + unit + architecture tests
check-fast: fmt-check lint ontology openapi test-unit arch

# Full local gate = what CI runs (except the security workflow and the image job)
check: fmt-check lint ontology openapi test contract-check

# Mutation testing of domain and application (slow; CI runs it weekly)
mutation:
    uv run mutmut run
    uv run mutmut results

# Kubernetes manifests: kustomize build of deploy/overlays/* + kubeconform (Docker; docs/references/operations.md)
deploy-check:
    #!/usr/bin/env bash
    set -euo pipefail
    export MSYS_NO_PATHCONV=1  # Git Bash on Windows: pass container paths through unchanged
    here="$(pwd -W 2>/dev/null || pwd)"
    for overlay in deploy/overlays/*/; do
      overlay="$(basename "$overlay")"
      echo "deploy/overlays/$overlay"
      docker run --rm -v "$here/deploy:/deploy:ro" {{kustomize_image}} build "/deploy/overlays/$overlay" \
        | docker run --rm -i {{kubeconform_image}} -strict -summary -kubernetes-version {{kubernetes_version}} -
    done

# Container lint + build + smoke test (needs Docker; CI job `image` runs it too)
image tag="kb-example:local":
    docker run --rm -i hadolint/hadolint:v2.16.1 < Dockerfile
    docker build -t {{tag}} .
    docker run --rm -d -p 8080:8000 -e DATABASE_URL=postgresql://unused@localhost/unused --name kb-example-smoke {{tag}}
    sh -c 'for i in $(seq 1 20); do curl -sf http://localhost:8080/healthz/live && break; sleep 1; done; status=$?; docker stop kb-example-smoke >/dev/null; exit $status'

# Change policy vs main: edited/removed tests, skips, suppressions, gate config, dependencies, size
# (docs/references/agent-harness.md). A human approves exceptions with PR labels approved:<kind>.
policy base="":
    bash scripts/check-change-policy.sh {{base}}

# Make GitHub enforce the gates: pull requests only, required checks, approved:* labels (once, repo admin)
protect approvals="0":
    bash scripts/protect-github.sh {{approvals}}

# Review pack for the human reviewer: review-first files, change map by layer, tests (docs/references/change-review.md)
review-pack base="":
    bash scripts/review-pack.sh {{base}}

# Check a PR description file: every changed file, test and review-first path explained
pr-description file base="":
    bash scripts/check-pr-description.sh {{file}} {{base}}

# New tests must fail on the base code (test-first) and pass FLAKY_RUNS times in a row (not flaky)
new-tests base="":
    bash scripts/check-new-tests.sh {{base}}

# Run only the given test files (used by scripts/check-new-tests.sh)
test-files +files:
    uv run pytest -q -p no:cacheprovider {{files}}
