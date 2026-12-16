#!/usr/bin/env bash
# Deterministic change policy: blocks the ways an agent can "game" the gates (specification gaming),
# independent of prompts and agent permissions. Rules R03-R05, R10, R15 in docs/references/agent-harness.md.
#
#   tests         existing tests modified or deleted, fewer tests than before, new skip/only markers
#   suppressions  new lint/analyzer/arch suppressions (eslint-disable, #pragma warning disable, ...)
#   gates         gate configuration changed (linters, arch tests, CI, hooks, this policy)
#   dependencies  dependency manifests changed (a human checks new packages: slopsquatting)
#   size          change larger than MAX_CHANGED_LINES (small increments)
#
# A human approves an exception with the PR label `approved:<kind>`; CI passes labels in
# CHANGE_POLICY_APPROVED (e.g. "approved:tests,approved:size"). Patterns per stack: .change-policy.
# Usage: scripts/check-change-policy.sh [base-ref]   (default: merge base with origin/main or main)
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
# shellcheck source=/dev/null
. ./.change-policy

base="${1:-}"
if [ -z "$base" ]; then
  for candidate in origin/main main; do
    if git rev-parse -q --verify "$candidate^{commit}" >/dev/null; then
      base="$candidate"
      break
    fi
  done
fi
if [ -z "$base" ]; then
  echo "change-policy: no base branch (main) found: skipped"
  exit 0
fi
base="$(git merge-base "$base" HEAD)"

approved=",$(printf '%s' "${CHANGE_POLICY_APPROVED:-}" | sed 's/approved://g; s/ //g'),"
failures=0

report() { # kind message [details...]
  local kind="$1" message="$2"
  shift 2
  if [[ "$approved" == *",$kind,"* ]]; then
    echo "APPROVED [$kind] $message"
    return
  fi
  echo "BLOCKED  [$kind] $message"
  local line
  for line in "$@"; do echo "           $line"; done
  failures=$((failures + 1))
}

matching() { grep -E "$1" || true; }

# Changed files vs base (working tree included, so it also works before a commit).
changes="$(git diff --name-status --find-renames "$base" | sed 's/\t/ /g')"
changed_paths="$(printf '%s\n' "$changes" | awk 'NF { print $NF }')"

# --- tests: existing tests must not be edited or removed by the agent (R04) ---
edited_tests="$(printf '%s\n' "$changes" | awk '$1 ~ /^(M|D|R)/ { print $1, $2 }' |
  while read -r status path; do
    if printf '%s\n' "$path" | grep -Eq "$TEST_PATTERN"; then echo "$status $path"; fi
  done)"
if [ -n "$edited_tests" ]; then
  mapfile -t lines <<<"$edited_tests"
  report tests "existing tests changed or removed: the acceptance criteria must not move with the code" "${lines[@]}"
fi

# --- tests: the number of tests must not drop (R05) ---
count_tests() { # ref|WORKTREE
  local total=0 file n
  if [ "$1" = WORKTREE ]; then
    while IFS= read -r file; do
      [ -f "$file" ] || continue
      n="$(grep -Ec "$TEST_DECL_PATTERN" "$file" || true)"
      total=$((total + n))
    done < <(git ls-files | grep -E "$TEST_COUNT_FILE_PATTERN" || true)
  else
    while IFS= read -r file; do
      n="$(git show "$1:$file" | grep -Ec "$TEST_DECL_PATTERN" || true)"
      total=$((total + n))
    done < <(git ls-tree -r --name-only "$1" | grep -E "$TEST_COUNT_FILE_PATTERN" || true)
  fi
  echo "$total"
}
before="$(count_tests "$base")"
after="$(count_tests WORKTREE)"
if [ "$after" -lt "$before" ]; then
  report tests "fewer tests than on the base branch ($before -> $after)"
fi

# Added lines as "path: line" (generated files and docs excluded).
added_lines="$(git diff -U0 "$base" | awk '
  /^\+\+\+ / { path = substr($0, 7); next }
  /^\+/ { print path ": " substr($0, 2) }' | grep -Ev "^($POLICY_EXCLUDE_PATTERN)" || true)"

# --- tests: no new skip/only/disabled markers (R05) ---
skips="$(printf '%s\n' "$added_lines" | matching "$SKIP_PATTERN")"
if [ -n "$skips" ]; then
  mapfile -t lines <<<"$skips"
  report tests "tests skipped or focused (they would stop checking anything)" "${lines[@]}"
fi

# --- suppressions: no new rule suppressions (R05) ---
suppressions="$(printf '%s\n' "$added_lines" | matching "$SUPPRESS_PATTERN")"
if [ -n "$suppressions" ]; then
  mapfile -t lines <<<"$suppressions"
  report suppressions "new lint/analyzer suppressions: fix the code instead" "${lines[@]}"
fi

# --- gates: the agent must not change the checks that judge its work (R15) ---
gates="$(printf '%s\n' "$changed_paths" | matching "$PROTECTED_PATTERN")"
if [ -n "$gates" ]; then
  mapfile -t lines <<<"$gates"
  report gates "gate configuration changed (needs a human reviewer)" "${lines[@]}"
fi

# --- dependencies: new or changed packages need a human (R10, slopsquatting) ---
deps="$(printf '%s\n' "$changed_paths" | matching "$DEPENDENCY_PATTERN")"
if [ -n "$deps" ]; then
  mapfile -t lines <<<"$deps"
  report dependencies "dependency manifests changed: verify each new package exists, is maintained and is the intended one" "${lines[@]}"
fi

# --- size: small, reviewable increments (R03) ---
size="$(git diff --numstat "$base" | { grep -Ev "[[:space:]]($SIZE_EXCLUDE_PATTERN)$" || true; } |
  awk '$1 != "-" { s += $1 + $2 } END { print s + 0 }')"
if [ "$size" -gt "$MAX_CHANGED_LINES" ]; then
  report size "change has $size changed lines (limit $MAX_CHANGED_LINES): split it into smaller steps"
fi

if [ "$failures" -gt 0 ]; then
  echo
  echo "change-policy: $failures rule(s) blocked. Do not work around them. A human reviews the change and, if it is"
  echo "intended, approves it with the PR label approved:<kind> (docs/references/agent-harness.md)."
  exit 1
fi
echo "change-policy: ok (base $(git rev-parse --short "$base"), tests $before -> $after, $size changed lines)"
