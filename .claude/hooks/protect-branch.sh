#!/usr/bin/env sh
# PreToolUse hook for Bash (rule R17 in docs/references/agent-harness.md): the agent never commits or pushes
# to the default branch and never merges. Work goes through a branch and a pull request, where CI and a
# human decide (`just protect` makes GitHub enforce the same rule for everyone).
input=$(cat)
# The repository the command acts on: the hook's cwd (worktrees!), then a `cd <dir>` or `git -C <dir>` in it.
cwd=$(printf '%s' "$input" | sed -n 's/.*"cwd"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | sed 's/\\/\//g')
cd "${cwd:-${CLAUDE_PROJECT_DIR:-.}}" 2>/dev/null || exit 0

deny() {
  printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$1"
  exit 0
}

# The command field (JSON-escaped; escaping does not change the words checked below).
command=$(printf '%s' "$input" | tr '\n' ' ' | sed -n 's/.*"command"[[:space:]]*:[[:space:]]*"\(\([^"\\]\|\\.\)*\)".*/\1/p')
# A command starts at the beginning, after ; & | ( or a newline (JSON "\n"): text in messages does not count.
start='(^|[;&|(]|\\n)[[:space:]]*'
git_word="${start}git([[:space:]]+-[cC][[:space:]]+[^[:space:]]+)*[[:space:]]+"

if printf '%s' "$command" | grep -Eq "${start}gh[[:space:]]+pr[[:space:]]+merge\b"; then
  deny "Merging is a human decision after review: hand the pull request over and stop."
fi

if printf '%s' "$command" | grep -Eq "${git_word}(push|commit|merge)\b"; then
  dir=$(printf '%s' "$command" | grep -Eo "${start}cd[[:space:]]+[^;&|[:space:]]+|git[[:space:]]+-C[[:space:]]+[^;&|[:space:]]+" \
    | tail -n 1 | sed -E 's/.*(cd|-C)[[:space:]]+//; s/^["'"'"']//; s/["'"'"']$//')
  [ -z "$dir" ] || cd "$dir" 2>/dev/null || true
  # Creating the branch in the same command (git switch -c / checkout -b) moves the work off main first.
  if ! printf '%s' "$command" | grep -Eq "${git_word}(switch|checkout)([[:space:]]+-[^[:space:]]+)*[[:space:]]+-([cC]|[bB])[[:space:]]"; then
    case "$(git symbolic-ref --quiet --short HEAD 2>/dev/null || true)" in
      main | master)
        deny "You are on the default branch. Create a branch first (git switch -c <type>/<short-name>), commit there, push it and open a pull request (prepare-pr skill)."
        ;;
    esac
  fi
  if printf '%s' "$command" | grep -Eq "${git_word}push\b[^;&|]*([[:space:]]|:|refs/heads/)(main|master)([[:space:]\"';&|\\\\]|\$)"; then
    deny "Pushing to main/master is blocked: push your branch and open a pull request (prepare-pr skill)."
  fi
fi
exit 0
