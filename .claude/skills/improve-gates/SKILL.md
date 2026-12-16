---
name: improve-gates
description: Turn repeated agent mistakes or review comments into deterministic gates. Use when the same gate failure, review remark or bug class shows up more than once (see .claude/state/gate-failures.log).
---

# Improving the gates (rule R16)

Prompts make good behaviour likely; gates make it certain. Order matters:

1. **Find the repetition.** Read `.claude/state/gate-failures.log` and recent review comments. Group by cause
   (e.g. outdated library, missing tenant filter, weak mocks, raw SQL), not by file.
2. **Write the deterministic rule first** in the cheapest layer that can see the problem: compiler/linter rule,
   banned API, architecture test, API-standards test, `.change-policy` pattern, CI check. The rule message
   says how to fix the cause.
3. **Prove it**: add a violation, see the rule fail with a clear message, remove the violation.
4. **Then update the guidance**: the matching skill, AGENTS.md (one line) or docs/references.
5. **Keep the rule active** even when the skill works: the skill improves the first attempt, the rule decides.

Gate configuration is protected (rule R15): propose the change in a pull request labelled for review
(`approved:gates`); do not edit it to make your own change pass.
