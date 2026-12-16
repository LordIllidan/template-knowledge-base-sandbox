<!-- The prepare-pr skill fills this in. CI (change-review.yml) checks that every changed file, test and
review-first path is named below, and posts the review pack (change map) as a comment. -->

## Why

<!-- Problem, link to the plan (docs/exec-plans/...) or issue. If the change is large: why it cannot be split. -->

## Changes

<!-- One line per changed file: `path`: what changed and why. Group by layer as in the review pack. -->

## Testing

<!-- One line per added or changed test file: `path`: which behaviour or requirement it checks, and that it
failed before the change. Then: how to run it, what is not covered and why. -->

| Requirement | Unit | Integration | E2E | Risk if wrong |
|---|---|---|---|---|
|  |  |  |  |  |

## Risks

<!-- Every review-first path from the review pack: what could break, how it was checked. Otherwise "None". -->

## Verification

- [ ] `just check` passes (includes the retrieval/extraction eval thresholds)
- [ ] `docs/api/openapi.json` unchanged, or the change is backward compatible (docs/references/retrieval-api.md)
- [ ] Schema change has a new migration that keeps the previous version working (expand/contract)
- [ ] Ontology change: `just ontology` passes, impact on stored facts checked (`just validate`), eval cases added
- [ ] No new packages (or justified: supply chain, `pip-audit` passes)
