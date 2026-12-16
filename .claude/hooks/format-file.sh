#!/usr/bin/env sh
# PostToolUse hook: formats the Python file the agent just edited (L0 gate). Never blocks:
# formatting problems are reported by `just check-fast` later. Input: hook JSON on stdin.
input=$(cat)
# Extract tool_input.file_path without jq; JSON escapes backslashes in Windows paths.
file=$(printf '%s' "$input" | sed -n 's/.*"file_path"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | sed 's/\\\\/\//g')
case "$file" in
  *.py)
    if [ -f "$file" ]; then
      cd "${CLAUDE_PROJECT_DIR:-.}" && uv run -q ruff format -q "$file" >/dev/null 2>&1
    fi
    ;;
esac
exit 0
