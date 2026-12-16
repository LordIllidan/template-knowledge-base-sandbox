# Quality gates

`just check` locally = `ci.yml` in CI. Agents run `just check-fast` automatically when they stop.

## What each tool guards

| Concern | Tool | Where |
|---|---|---|
| Formatting | ruff format | `just fmt-check`, PostToolUse hook, pre-commit |
| Lint, bugs, security smells | ruff (pyflakes, bugbear, bandit `S`, pylint, simplify, ...) | `just lint` |
| Types | mypy `--strict` with the pydantic plugin | `just lint` |
| Unused / missing dependencies | deptry | `just lint` |
| Ontology completeness, sources vs ontology | `kb ontology lint` | `just ontology` |
| Domain and use cases | pytest unit tests with fakes | `just test-unit` |
| Architecture of code and tests | pytest + AST (`tests/architecture/`) | `just arch` |
| SQL, Cypher, ACL, HTTP, MCP, CLI | integration tests: PostgreSQL 18 + pgvector + AGE (Testcontainers) | `just test-integration` |
| Retrieval and extraction quality | `kb eval` against `eval/retrieval.yaml` thresholds (inside the integration tests) | `just check`, `just eval` |
| Quality with the real models | `kb eval --answers --thresholds eval/live.yaml`: recall@k, MRR, extraction, judged answer correctness and groundedness, grounded rate, total tokens | `eval-live.yml` (weekly + on demand, environment `eval`), `just eval-live` |
| Stored graph vs SHACL shapes | `kb ontology validate` (and an integration test on the sample corpus) | `just validate` |
| Coverage | pytest-cov, `fail_under` in `pyproject.toml` | `just test` |
| API contract drift / breaking changes | `kb openapi` + git diff / oasdiff | `just contract-check`, CI `api-breaking-changes` |
| Mutation testing | mutmut (domain, application) | weekly `mutation.yml` |
| Container | hadolint, build, smoke test (non-root, 401), Syft SBOM, Grype | `just image`, CI `image` |
| Kubernetes manifests | `kustomize build` of every `deploy/overlays/*`, kubeconform `-strict` (Kubernetes 1.34 schemas) | `just deploy-check`, `security.yml` `manifests` |
| Backup / restore | `pg_dump -Fc` -> `pg_restore` into a new database -> migrate, graph rebuild, eval | integration test `test_backup_restore.py` |

## Security

| Concern | Tool | Where |
|---|---|---|
| Secrets | gitleaks | pre-commit, `security.yml` |
| Vulnerable dependencies | pip-audit (uv.lock), osv-scanner, Grype (image) | `security.yml`, `ci.yml` |
| Licenses | pip-licenses (no GPL/AGPL in the image) | `security.yml` |
| SAST | CodeQL (Python), Opengrep (community + `.opengrep/`) | `security.yml` |
| Workflows, Dockerfile | zizmor (pedantic), actionlint, hadolint | `security.yml` |
| Prompt injection from documents | structured outputs + `Ontology.check` + grounded answers (R19) | code + tests |
| Runtime | non-root image, auth required by default, ACL in every read, problem details without internals | image job, integration tests |

## Enforcement

CI only reports until GitHub blocks the merge. Once per repository a repo admin runs `just protect`
(`scripts/protect-github.sh`): a ruleset on the default branch with pull requests only, every pull request
check from `.github/workflows` required on the latest commit, no force-push or deletion and no bypass, plus
the `approved:<kind>` labels. Re-run it after adding or renaming a workflow job. `just protect 1` also
requires one approving review (use it as soon as a second person reviews). Rulesets on private repositories
need GitHub Pro or Team; without them the gates are advisory and only the local hooks below hold.

Locally, the agent cannot commit, push or merge on the default branch (PreToolUse hook
`.claude/hooks/protect-branch.sh`, `gh pr merge` denied) and lefthook refuses a push to main
(`scripts/check-push-target.sh`; creating the branch in a new repository is allowed).

## Agent harness

Gates against "fake green" (edited/skipped tests, suppressions, gate changes, new dependencies, oversized
changes, tests that never failed, flaky tests, endless fix loops): [agent-harness.md](agent-harness.md). Material for the human reviewer
(review pack, PR description): [change-review.md](change-review.md). Rules for the
test code itself (isolation, determinism, assertions): [test-architecture.md](test-architecture.md).
