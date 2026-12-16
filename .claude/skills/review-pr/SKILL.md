---
name: review-pr
description: Help a human review a pull request or branch (often AI-written) - per-file summary, deep dives, test strategy review, files that need a human. Use when the user asks to review, explain or walk through a PR, branch or diff.
---

# Reviewing a change with the human

You assist the reviewer; the human decides. Read only: do not change code, labels or the PR.

1. **Load the change.** `gh pr view <n>` and `gh pr diff <n>` (or `git diff $(git merge-base origin/main HEAD)`),
   and `just review-pack` for the change map and the review-first list.
2. **Challenge the size first.** Is all of it needed? Name parts that look unnecessary, duplicated or
   over-abstracted, and how the change could be split.
3. **One sentence per changed file**, grouped by layer: what it is responsible for and what changed. Then
   stop and let the reviewer pick what to look at.
4. **Deep dives on request.** For a file or flow: responsibility before and after, how data flows through
   it (cite `file:line` for every claim), callers affected, what could regress. Verify against the code; do
   not trust the PR description or the change map's textual arrows.
5. **Testing review.** For each new or changed behaviour: which test checks it, at which level, would the test
   fail if the behaviour broke (weak assertions, mocks of the code under test, tests that only mirror the
   implementation)? List behaviours without a test.
6. **Hand over.** Files and decisions that need a human (architecture, security, business rules, data
   migrations, contracts), open questions, and a short list of concrete findings with `file:line`.
