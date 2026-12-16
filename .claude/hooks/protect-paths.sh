#!/usr/bin/env sh
# PreToolUse hook (rules R04, R15 in docs/references/agent-harness.md): before the agent edits a file,
# escalate to the human when the file is gate configuration or an EXISTING test. New tests are fine.
# Edits through other tools (e.g. sed in Bash) are caught later by scripts/check-change-policy.sh in CI.
input=$(cat)
cd "${CLAUDE_PROJECT_DIR:-.}" || exit 0
[ -f .change-policy ] || exit 0
# shellcheck source=/dev/null
. ./.change-policy

file=$(printf '%s' "$input" | sed -n 's/.*"\(file_path\|notebook_path\)"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\2/p' | sed 's/\\\\/\//g')
[ -n "$file" ] || exit 0
# Repo-relative path: strip the project directory (Windows C:/... or POSIX form, case-insensitive).
rel=$(printf '%s\n%s\n%s\n' "$(pwd -W 2>/dev/null || pwd)" "$(pwd)" "$file" | awk '
  NR == 1 { a = tolower($0) "/" } NR == 2 { b = tolower($0) "/" }
  NR == 3 { f = $0; l = tolower(f)
    if (index(l, a) == 1) f = substr(f, length(a) + 1)
    else if (index(l, b) == 1) f = substr(f, length(b) + 1)
    print f }')

ask() {
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"ask","permissionDecisionReason":"%s"}}\n' "$1"
  exit 0
}

if printf '%s\n' "$rel" | grep -Eq "$PROTECTED_PATTERN"; then
  ask "$rel is gate configuration: the agent must not change the checks that judge its work. Approve only if you asked for this change."
fi
if printf '%s\n' "$rel" | grep -Eq "$TEST_PATTERN" && git cat-file -e "HEAD:$rel" 2>/dev/null; then
  ask "$rel is an existing test: changing it can hide a regression (weaker assertion, removed case). Approve only if the requirement itself changed."
fi
exit 0
