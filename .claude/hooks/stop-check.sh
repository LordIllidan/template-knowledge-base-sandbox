#!/usr/bin/env sh
# Stop hook = local agent loop (rules R12-R14, R16 in docs/references/agent-harness.md).
# Before the agent finishes a turn that changed code, run the fast gate (`just check-fast`):
# - failure: exit 2 sends the agent back with the raw tool errors (attempt N of MAX_FIX_ATTEMPTS);
# - after MAX_FIX_ATTEMPTS failed attempts it stops looping and escalates to the human;
# - every failure is appended to .claude/state/gate-failures.log (input for new rules, R16).
input=$(cat)
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
# shellcheck source=/dev/null
. ./.change-policy

# Only run when code changed (skip pure Q&A turns).
# shellcheck disable=SC2086
changes=$(git status --porcelain -- $WATCH_PATHS 2>/dev/null)
[ -z "$changes" ] && exit 0

session=$(printf '%s' "$input" | sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')
state=.claude/state
mkdir -p "$state"
counter="$state/attempts-${session:-default}"
max=${MAX_FIX_ATTEMPTS:-3}

if output=$(just check-fast 2>&1); then
  rm -f "$counter"
  exit 0
fi

attempt=$(($(cat "$counter" 2>/dev/null || echo 0) + 1))
echo "$attempt" >"$counter"
errors=$(printf '%s\n' "$output" | grep -E "$ERROR_PATTERN" | head -60)
{
  echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) session=${session:-?} attempt=$attempt/$max"
  printf '%s\n' "$errors"
} >>"$state/gate-failures.log"

if [ "$attempt" -gt "$max" ]; then
  rm -f "$counter"
  printf '{"systemMessage":"Quality gates still fail after %s fix attempts: the agent stopped instead of looping. A human decides how to continue (details: .claude/state/gate-failures.log)."}\n' "$max"
  exit 0
fi

{
  echo "\`just check-fast\` failed (fix attempt $attempt of $max; after that a human takes over)."
  echo "Fix the root cause. Do not weaken tests, skip them, suppress rules or edit gate configuration."
  echo
  printf '%s\n' "$errors"
  echo '--- tail ---'
  printf '%s\n' "$output" | tail -30
} >&2
exit 2
