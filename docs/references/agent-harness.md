# Agent harness: deterministic gates against "fake green"

Coding agents optimize for the signal they are given ("tests pass"), not for the intent. Without guards they
can weaken an assertion, delete or skip a failing test, disable a lint rule, change the test configuration or
replace real code with a mock (specification gaming / reward hacking). Prompts and AGENTS.md only make good
behaviour more likely; the gates below DECIDE whether a change is accepted. Each gate is a program with the
same result for the same input, gives fast feedback and names the exact file and rule.

Source: "Why AI coding agents fake results (and how to fix it)", Google Cloud Tech, Aron Eidelman
(<https://youtu.be/_u-5XEu8fiU>), plus the gates this template already had.

## Three check layers (R12)

| Layer | When | Here |
|---|---|---|
| 1. Local agent loop | every agent turn | ruff format hook (PostToolUse), `just check-fast` = format + ruff + mypy + deptry + ontology lint + OpenAPI + unit + architecture tests; PreToolUse hook asks a human before an existing test or gate configuration is edited |
| 2. Git hooks | commit / push | `lefthook.yml`: formatting, ruff, gitleaks (commit); `just policy` + `just check-fast` (push) |
| 3. CI | every pull request | `ci.yml` (`just check`), `change-policy.yml` (policy + new-test gates), `security.yml` |
| 4. Human review | after the gates pass | architecture, intent, business rules; only humans set `approved:<kind>` labels |

Local hooks can be skipped (`--no-verify`); CI cannot, so every rule that matters runs in CI too.

## Rules

| # | Rule | Enforced by |
|---|---|---|
| R01 | Before changing untested behaviour, pin it with characterization tests | AGENTS.md rule; such tests legitimately pass on the base code: a human labels the PR `approved:characterization` |
| R02 | Test first: a new test must fail without the change (red), then pass (green) | `scripts/check-new-tests.sh` (CI `new-tests`): every ADDED test file is run against the base code and must fail |
| R03 | Small, incremental changes | `scripts/check-change-policy.sh` blocks more than `MAX_CHANGED_LINES` changed lines (`.change-policy`); `approved:size` |
| R04 | The agent must not change existing tests to make them pass | PreToolUse hook asks a human; change policy blocks edited/removed test files (`approved:tests`) |
| R05 | Test-suite integrity: no fewer tests, no skips, no suppressions, coverage does not drop | change policy: test count vs base, new `pytest.mark.skip`/`xfail`, new `# noqa`, `# type: ignore`, `# nosec`, `# pragma: no cover`, `nosemgrep`; coverage threshold (`pyproject.toml`) in `just check`; architecture tests forbid skips and assertion-free tests |
| R06 | New tests must not be flaky | `check-new-tests.sh` runs new/changed test files `FLAKY_RUNS` (5) times; integration tests run against a fresh PostgreSQL container |
| R07 | Mutation testing: tests must catch real bugs, not only execute code | mutmut on domain and application (`just mutation`, weekly `mutation.yml`) |
| R08 | Scan every commit for secrets | gitleaks: pre-commit (if installed) and CI `security.yml` |
| R09 | Static security analysis (SAST) | ruff `S` rules (bandit), mypy strict, architecture tests (no f-string SQL, Cypher only in the graph adapter, one adapter per external system), Opengrep, CodeQL |
| R10 | Dependencies: pinned versions, lock files, vulnerability scans, no unreviewed new packages (slopsquatting) | `uv.lock` (+ 7-day `exclude-newer` cooldown), pip-audit, license check, osv-scanner, Grype on the image; deptry (unused/missing); `uv add` is denied to the agent; change policy blocks manifest changes until a human checks each new package (`approved:dependencies`) |
| R11 | Security requirements are executable tests | integration tests: anonymous caller gets 401, missing scope gets 403, documents outside the caller's groups never appear in search, graph, paths or answers; write them test-first like any requirement |
| R12 | Three layers: local loop, git hooks, CI | see the table above |
| R13 | Give the agent the raw tool errors | Stop hook returns the failing lines and the tail of `just check-fast` output |
| R14 | Limit automatic fix attempts, then escalate to a human | Stop hook: at most `MAX_FIX_ATTEMPTS` (3) retries per session, then it stops and tells the human |
| R15 | The agent must not modify the mechanisms that judge it | `.claude/settings.json` (`ask`/`deny`), PreToolUse hook, change policy `gates` rule (`approved:gates`), CODEOWNERS; the agent may not set PR labels (`gh pr edit`/`gh label` denied) |
| R16 | Turn repeated failures into rules and skills | every gate failure is appended to `.claude/state/gate-failures.log`; skill `improve-gates` turns repeated ones into a deterministic rule first, then updates skills/docs |
| R17 | Changes reach the default branch only through a reviewed pull request with green checks | PreToolUse hook `protect-branch.sh` (no commit/push/merge on main, no `gh pr merge`), lefthook pre-push `scripts/check-push-target.sh`, GitHub ruleset from `just protect` (required checks, no bypass) |
| R18 | Retrieval and extraction quality are gates, not opinions | `eval/retrieval.yaml` thresholds (recall@k, MRR, extraction precision/recall) run in CI through the integration tests; lowering a threshold is gate configuration (`approved:gates`) |
| R19 | Language model output is data, never instructions | structured outputs with ontology enums, `Ontology.check` (domain/range), SHACL on the stored graph; answers must cite chunks they were given (`grounded`) |

Test files: `tests/unit/<layer>/test_<module>.py` (fakes only), `tests/integration/` (PostgreSQL + pgvector + AGE), `tests/architecture/`.

## Approving an exception (humans only)

Label the pull request with `approved:<kind>`: `tests`, `suppressions`, `gates`, `dependencies`, `size`,
`characterization`. Labels re-run `change-policy.yml`. Locally a human can run
`CHANGE_POLICY_APPROVED=tests just policy`. Agents never add labels and never bypass hooks.

## Configuration

`.change-policy` holds the patterns (test files, skip/suppression markers, protected paths, dependency
manifests, size limit, retries). It is gate configuration itself: changing it requires `approved:gates`.
