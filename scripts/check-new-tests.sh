#!/usr/bin/env bash
# New-test gates (rules R02 and R06 in docs/references/agent-harness.md):
#   test-first  every ADDED test file must FAIL against the base code (red before green). A test that
#               already passes without the change does not test the change. Characterization tests of
#               existing behaviour (R01) are approved by a human with the PR label approved:characterization.
#   flaky       every added or modified test file must pass FLAKY_RUNS times in a row.
# Runs the stack-specific `just test-files <files...>`. CI runs it on pull requests (needs the toolchain).
# Usage: scripts/check-new-tests.sh [base-ref]
set -euo pipefail
repo="$(git rev-parse --show-toplevel)"
cd "$repo"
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
[ -n "$base" ] || { echo "new-tests: no base branch (main) found: skipped"; exit 0; }
base="$(git merge-base "$base" HEAD)"
approved=",$(printf '%s' "${CHANGE_POLICY_APPROVED:-}" | sed 's/approved://g; s/ //g'),"

mapfile -t added < <(git diff --name-only --diff-filter=A "$base" HEAD | grep -E "$TEST_FIRST_PATTERN" || true)
mapfile -t touched < <(git diff --name-only --diff-filter=AM "$base" HEAD | grep -E "$TEST_FIRST_PATTERN" || true)
failures=0

# Green first: the new/changed tests must pass on this branch. This also proves the toolchain can run them,
# so a failure on the base code below really means "red", not "could not run".
if [ "${#touched[@]}" -gt 0 ]; then
  if ! just test-files "${touched[@]}" >/tmp/new-tests-green.log 2>&1; then
    echo "BLOCKED  [green] new/changed tests fail (or cannot run) on this branch:"
    tail -40 /tmp/new-tests-green.log | sed 's/^/           /'
    exit 1
  fi
fi

if [ "${#added[@]}" -gt 0 ] && ! git cat-file -e "$base:justfile" 2>/dev/null; then
  # The base has no project yet (the first pull request of a new repository): nothing to be red against.
  echo "ok       [test-first] the base has no project yet: skipped"
  added=()
fi

if [ "${#added[@]}" -gt 0 ] && [[ "$approved" != *",characterization,"* ]]; then
  echo "test-first: running ${#added[@]} new test file(s) against the base code (they must fail)"
  worktree="$(mktemp -d)"
  git worktree add --quiet --detach "$worktree" "$base"
  for file in "${added[@]}"; do
    mkdir -p "$worktree/$(dirname "$file")"
    cp "$file" "$worktree/$file"
  done
  # Test support files added together with the tests (fixtures, fakes) are copied too.
  while IFS= read -r file; do
    mkdir -p "$worktree/$(dirname "$file")"
    cp "$file" "$worktree/$file"
  done < <(git diff --name-only --diff-filter=A "$base" HEAD | grep -E "$TEST_SUPPORT_PATTERN" || true)
  if ! (cd "$worktree" && eval "${TEST_SETUP:-true}") >"$worktree.log" 2>&1; then
    echo "BLOCKED  [test-first] could not prepare the base code for the check (TEST_SETUP failed):"
    tail -20 "$worktree.log" | sed 's/^/           /'
    git worktree remove --force "$worktree"
    exit 1
  fi
  if (cd "$worktree" && just --justfile "$repo/justfile" --working-directory "$worktree" test-files "${added[@]}") >"$worktree.log" 2>&1; then
    echo "BLOCKED  [test-first] new tests pass WITHOUT the change: they do not detect the missing behaviour"
    printf '           %s\n' "${added[@]}"
    failures=$((failures + 1))
  else
    echo "ok       [test-first] new tests fail on the base code (red)"
  fi
  git worktree remove --force "$worktree"
  rm -f "$worktree.log"
fi

if [ "${#touched[@]}" -gt 0 ]; then
  for run in $(seq 2 "$FLAKY_RUNS"); do
    if ! just test-files "${touched[@]}" >/dev/null 2>&1; then
      echo "BLOCKED  [flaky] new/changed tests failed on run $run of $FLAKY_RUNS: make them deterministic"
      echo "           (isolate state, clean the database per test, no timing assumptions)"
      printf '           %s\n' "${touched[@]}"
      failures=$((failures + 1))
      break
    fi
  done
  [ "$failures" -gt 0 ] || echo "ok       [flaky] ${#touched[@]} new/changed test file(s) passed $FLAKY_RUNS times"
fi

[ "$failures" -eq 0 ] || exit 1
[ "${#touched[@]}" -gt 0 ] || echo "new-tests: no new or changed test files"
