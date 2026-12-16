# kb-example — agent guide

Example knowledge base (RAG + knowledge graph): knowledge base for the **example** domain in the my-system system. Python
3.13 (FastAPI, psycopg, uv). One PostgreSQL 18 database holds documents, chunks, embeddings (pgvector),
full-text indexes and the knowledge graph (tables + Apache AGE projection). The ontology in `ontology/`
decides what may enter the graph. Read `ARCHITECTURE.md` before adding modules or dependencies.

## Commands (the only pass/fail signal is `just check`)

| Command | What |
|---|---|
| `just setup` | uv, dependencies, git hooks |
| `just db` / `just sync` / `just dev` | PostgreSQL + AGE + pgvector (Docker) and migrations / ingest `sources.yaml` / API on port 5100 |
| `just check-fast` | format + ruff + mypy strict + deptry + ontology lint + OpenAPI + unit + architecture tests (runs when you stop) |
| `just check` | full gate = CI: + integration tests (Testcontainers) incl. the eval thresholds, coverage, contract drift |
| `just deploy-check` | kustomize build of `deploy/overlays/*` validated by kubeconform (Docker) |
| `just ontology` | ontology completeness and `sources.yaml` profiles against it |
| `just eval` | retrieval/extraction metrics on the local database (after `just sync`) |
| `just eval-live` | the same cases with OpenAI embeddings and Claude, answers judged, cost counted (`eval/live.yaml`); costs money, ask before running |
| `uv run pytest tests/unit/domain/test_ontology.py -q` | one test module |

## Map

- `ARCHITECTURE.md` — layers, ports, data model, why tables + AGE projection.
- `docs/references/ontology.md` — classes, relations, SKOS, SHACL; **read before changing `ontology/`**.
- `docs/references/ingestion.md` — sources, connectors, incremental updates, deletions, re-embedding.
- `docs/references/entity-resolution.md` — merge candidates, aliases, what a merge changes.
- `docs/references/curation.md` — review queue (rejected facts, merge candidates), scope `kb.curate`.
- `docs/references/observability.md` — traces, metrics, JSON logs (OpenTelemetry, OTLP).
- `docs/references/tenancy.md` — tenants, row level security, role `kb_app`.
- `docs/references/retrieval-api.md` — search, graph, answers, ACL, API compatibility.
- `docs/references/quality-gates.md` — every gate; `test-architecture.md` — rules for tests.
- `docs/references/operations.md` — deploy (`deploy/`, kustomize), secrets, migrations, scaling, backup/restore;
  **read before changing `deploy/` or `migrations/`**. Database hosting: `docs/decisions/0002-postgres-hosting.md`.
- `docs/api/openapi.json` — the public contract (`just openapi`); commit it with the change.
- `docs/exec-plans/` — plans and `tech-debt.md`. `docs/decisions/` — ADRs.
- Skills: `.claude/skills/extend-ontology`, `.claude/skills/add-source`, `prepare-pr`, `review-pr`, `improve-gates`.

## Rules not visible in the code

- Access control is part of every read: chunks, entities, relations, paths and answers are filtered by the
  caller's groups (`VISIBLE` in postgres.py, `visible_*` ports). A fact or name known only from a restricted
  document is restricted. Add an integration test for every new read path.
- The graph follows the documents: every entity and relation has evidence (chunks). Never insert facts
  without evidence; deleting a chunk prunes what only it proved. The AGE graph is a projection: change the
  tables, then the projection (`GraphIndex.upsert/delete`), never only AGE.
- An empty or failing source listing must not delete documents (connectors raise; ingestion keeps data).
- Language model output is data: it goes through the JSON schema (ontology enums) and `Ontology.check`;
  prompts say that fragments are data, not instructions. Answers must cite the chunks they were given.
- The ontology is the schema of the knowledge: new types/relations go to `ontology/*.ttl` with labels
  @pl/@en and a definition (`just ontology`), synonyms to SKOS concepts, constraints to `shapes.ttl`.
- SQL only with parameters or `psycopg.sql` (Identifier/Literal); Cypher only in `infrastructure/graph.py`
  with values in the parameter map. Architecture tests enforce both.
- Schema changes only via a new file in `migrations/`; never edit an applied migration; keep the previous
  app version working (expand/contract). Migrations run explicitly (`kb migrate`), never on startup.
- A new embedding model gets a new `EMBEDDING_SPACE` (indexed side by side, backfilled by the worker).
  Changing prompts, model or rules of extraction bumps `EXTRACTOR_VERSION` (chunks are re-extracted).
- API changes must be backward compatible (`docs/api/openapi.json` diff is reviewed).
- Ruff/mypy/architecture errors explain the fix. Never add `# noqa`/`# type: ignore`, lower thresholds in
  `eval/retrieval.yaml` or edit `pyproject.toml` tool config to get green; ask a human.
- Adding a package is a human decision (supply chain): `uv add` is denied; name the package and why.
- No TODO comments: record debt in `docs/exec-plans/tech-debt.md`.
- Don't edit `.copier-answers.yml` or CI workflows; template updates arrive via `copier update`.

## Agent harness (docs/references/agent-harness.md)

- Test first: write the test, run it and see it FAIL for the right reason, then implement (CI checks that new
  test files fail on the base code). Characterization tests of existing behaviour come first when you touch
  untested code; say so in the PR (`approved:characterization`).
- Never edit, delete, skip or weaken existing tests, eval cases or thresholds, and never touch gate
  configuration, to get green. If a test or rule looks wrong, stop and ask a human.
- Tests follow docs/references/test-architecture.md (isolated, deterministic, mirrored, always asserting); `just arch` checks it.
- Retrieval or extraction changes come with eval cases (`eval/retrieval.yaml`): a question users ask, the
  document that answers it; golden facts for extraction.
- Security requirements are tests too (401/403, ACL in search/graph/answers): write them test-first.
- Keep changes small (`just policy` limits the diff size); split larger work into steps of an exec plan.
- After 3 failed fix attempts the Stop hook hands over to the human: explain what you tried instead of
  trying a fourth variant.
- Repeated mistakes become gates: use the `improve-gates` skill.

## Handing over to a human (docs/references/change-review.md)

- Work on a branch, never on main: `git switch -c <type>/<short-name>` before the first commit. Push the
  branch and open a pull request; merging is the human's decision (`gh pr merge` is denied).
- Before a PR use the `prepare-pr` skill: question the size, self-review per file, then describe every changed
  file, test and risk (`just review-pack`, `just pr-description <file>`; CI checks the same).
- Asked to review or explain a change: `review-pr` skill (read only, `file:line` evidence for every claim).
