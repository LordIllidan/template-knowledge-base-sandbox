# Change review: helping a human verify AI-written changes

Agents write more code than a person can read line by line. The gates (agent-harness.md) decide whether a
change is acceptable mechanically; this stage gives the human reviewer what they need to judge whether it is
the right change. The author (usually an agent) prepares it: `prepare-pr` skill. The reviewer can be helped by
an agent: `review-pr` skill.

| Stage | How it is done here | Deterministic check |
|---|---|---|
| 0. Question the size | `just review-pack` asks first; `just policy` limits the diff (MAX_CHANGED_LINES) | size rule in `check-change-policy.sh` |
| 1. One-shot AI review | the reviewer runs `/code-review` (or a review bot) on the PR; findings are hints, not verdicts | none (probabilistic) |
| 2. Interactive review | `review-pr` skill: one sentence per file, then deep dives with `file:line` evidence | none (probabilistic) |
| 3. Testing review | `## Testing` in the PR: each test file, the behaviour it checks, requirement x test level table, gaps | `check-pr-description.sh`: every changed test file is named |
| 4. Walkthrough | `scripts/review-pack.sh`: review-first list, Mermaid change map by layer, file table, layers changed without tests; CI posts it as a PR comment | generated from git, not by an LLM |
| 5. Visual QA | not applicable (no UI); API changes are visible in `docs/api/openapi.json` diffs | see stage text |
| 6. Audio summary | not included: optional, low value for code review | - |

## Review pack (`just review-pack`, CI comment)

- **Review first**: paths matching `RISK_PATTERN` (auth, migrations, contracts, deployment), gate
  configuration and dependency manifests, whatever the size of their diff. A one-line change in an auth guard
  must not drown in a large UI diff.
- **Change map**: changed files grouped by the layers in `REVIEW_LAYERS` (top-down, entry points first),
  green added, blue modified, red deleted, thick border = review first. An arrow A --> B means that A mentions
  B's file name: a cheap, reproducible hint, not proof of a dependency.
- **Files** table and **Tests**: which test files changed; layers with production changes and no test change.

Configuration: the "Change review" block in `.change-policy` (gate configuration: changes need a human).

## PR description (`just pr-description <file>`, CI job `description`)

Required sections `## Why`, `## Changes`, `## Testing`, `## Risks` (HTML comments do not count). Every changed
file must be named in Changes, every changed test file in Testing, every review-first file in Risks (by path,
or by file name when it is unique). Generated files (`REVIEW_EXCLUDE_PATTERN`) are skipped. A PR written by a
human can be waived with the label `approved:description`.

## Why not a local pre-push check of a generated walkthrough

A locally generated report needs a freshness manifest that an agent with full local access can rewrite. CI
regenerates the review pack from the pushed commits instead, so it cannot be stale or edited. For very large
changes an LLM walkthrough (e.g. Google's `repo-walkthrough` skill, GoogleCloudPlatform/devrel-demos,
`agents/repo-walkthrough`) can be generated on demand; treat its arrows as claims to verify.
