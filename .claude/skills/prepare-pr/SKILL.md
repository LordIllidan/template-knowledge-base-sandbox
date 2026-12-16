---
name: prepare-pr
description: Prepare a change for human review before opening or updating a pull request - review pack, PR description with changes, testing and risks, self-review. Use when the work is done and a PR is next, or when asked to describe a change for a reviewer.
---

# Preparing a pull request for review

The agent that wrote the change also prepares what a human needs to verify it
(docs/references/change-review.md). CI checks the description (`change-review.yml`).

0. **Branch.** Commit on a branch (`git switch -c <type>/<short-name>`), never on main; push the branch.
1. **Gates first.** `just check`, `just policy`; for new tests `just new-tests`. Do not open a PR on red.
2. **Question the size.** `just review-pack` prints the change map. If the change is large, first ask:
   is every part needed, is there a simpler way, can it be split into independent PRs? Split rather than
   explain. Remove code that is not needed (unused abstractions, duplicates, speculative options).
3. **Self-review per file.** For every changed file: responsibility before and after, why it changed, who
   depends on it, what could regress. Fix what you find before writing the description.
4. **Write the description** from `.github/pull_request_template.md` into a file outside the repo:
   - `## Why`: the problem, link to the exec plan or issue; for a large change why it cannot be split.
   - `## Changes`: one line per changed file (`path`: what and why), grouped by layer as in the review pack.
   - `## Testing`: one line per added or changed test file: which behaviour or requirement it checks and that
     it failed before the change; how to run it; the requirement x test level table; what is NOT covered.
   - `## Risks`: every "review first" path from the review pack: what could break, how you checked it.
   - Paste the review pack's Mermaid change map if it helps; for a data flow that the map cannot show, add
     your own Mermaid diagram and give the `file:line` evidence for every arrow.
5. **Check it:** `just pr-description <file>`. Fix every BLOCKED line; do not remove sections.
6. **Open the PR** with `gh pr create --body-file <file>`. Changing an existing PR (`gh pr edit`, labels) is
   blocked for agents: give the human the new description instead. `approved:*` labels are a human decision.
   CI posts the review pack as a comment.
