#!/usr/bin/env bash
# Review pack (docs/references/change-review.md): a deterministic map of a change for the human reviewer,
# so a large AI-written diff can be understood before it is read line by line. No LLM: same input, same output.
#   1. size and the questions to ask first (is all of it needed? can it be split?)
#   2. review-first list: risky paths (auth, migrations, contracts, gate config, dependencies) whatever their size
#   3. change map: Mermaid graph of changed files grouped by architecture layer; an edge A -> B means that
#      A mentions B's name (a textual reference, verify it); green added, blue modified, red deleted
#   4. per-file table and test coverage of the change (layers changed without any test change)
# CI posts it on the pull request (change-review.yml); the prepare-pr skill puts it in the PR description.
# Usage: scripts/review-pack.sh [base-ref]   (default: merge base with origin/main or main)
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
[ -n "$base" ] || { echo "review-pack: no base branch (main) found"; exit 0; }
base="$(git merge-base "$base" HEAD)"
max_nodes="${REVIEW_MAX_NODES:-40}"

# status path added deleted (renames reported under the new path, binary files as -).
declare -A status added deleted
while IFS=$'\t' read -r st path rest; do
  [ -n "$rest" ] && path="$rest"
  status["$path"]="${st:0:1}"
done < <(git diff --name-status --find-renames "$base" HEAD)
while IFS=$'\t' read -r a d path; do
  path="${path##*=> }"
  path="${path%\}}"
  added["$path"]="$a"
  deleted["$path"]="$d"
done < <(git diff --numstat --find-renames "$base" HEAD | sed 's/{[^}]* => \([^}]*\)}/\1/')

files=()
generated=0
while IFS= read -r path; do
  [ -n "$path" ] || continue
  if printf '%s\n' "$path" | grep -Eq "$REVIEW_EXCLUDE_PATTERN"; then
    generated=$((generated + 1))
    continue
  fi
  files+=("$path")
done < <(printf '%s\n' "${!status[@]}" | sort)

is_test() { printf '%s\n' "$1" | grep -Eq "$REVIEW_TEST_PATTERN"; }
is_risk() {
  printf '%s\n' "$1" | grep -Eiq "$RISK_PATTERN" ||
    printf '%s\n' "$1" | grep -Eq "$PROTECTED_PATTERN" ||
    printf '%s\n' "$1" | grep -Eq "$DEPENDENCY_PATTERN"
}
layer_of() {
  local name pattern
  if is_test "$1"; then echo "Tests"; return; fi
  while IFS='|' read -r name pattern; do
    [ -n "$name" ] || continue
    if printf '%s\n' "$1" | grep -Eq "$pattern"; then echo "$name"; return; fi
  done <<<"$REVIEW_LAYERS"
  echo "Other"
}
lines_of() { echo "+${added[$1]:-0} -${deleted[$1]:-0}"; }
status_name() {
  case "$1" in A) echo added ;; D) echo deleted ;; R) echo renamed ;; *) echo modified ;; esac
}

total_add=0
total_del=0
for f in "${files[@]}"; do
  [ "${added[$f]:-0}" = "-" ] || total_add=$((total_add + ${added[$f]:-0}))
  [ "${deleted[$f]:-0}" = "-" ] || total_del=$((total_del + ${deleted[$f]:-0}))
done

echo "## Review pack"
echo
echo "Base \`$(git rev-parse --short "$base")\`, head \`$(git rev-parse --short HEAD)\`: ${#files[@]} files, +$total_add -$total_del lines"
[ "$generated" -eq 0 ] || echo "($generated generated files not shown: lockfiles, snapshots)."
echo
echo "Before reading the code: is every part of this change needed, could it be simpler, could it be split?"

# --- review first ---
echo
echo "### Review first (risk, whatever the size)"
echo
risky=0
for f in "${files[@]}"; do
  if is_risk "$f"; then
    echo "- \`$f\` ($(status_name "${status[$f]}"), $(lines_of "$f"))"
    risky=$((risky + 1))
  fi
done
[ "$risky" -gt 0 ] || echo "No risky paths changed."

# --- change map ---
declare -A id
layers=()
while IFS='|' read -r name _; do [ -n "$name" ] && layers+=("$name"); done <<<"$REVIEW_LAYERS"
layers+=("Other" "Tests")
mapped=0
for f in "${files[@]}"; do
  [ "$mapped" -lt "$max_nodes" ] || break
  mapped=$((mapped + 1))
  id["$f"]="n$mapped"
done

stem() { # the name other files use to refer to this one
  local b
  b="$(basename "$1")"
  b="${b%.*}"
  case "$b" in
    mod | lib | main | index | types | utils | common | config | error | errors | model | models | routes | handlers | service | tests | README) b="" ;;
  esac
  [ "${#b}" -ge 5 ] && echo "$b"
}

echo
echo "### Change map"
echo
echo "Layers top-down. Green added, blue modified, red deleted, thick border review first."
echo "An arrow A --> B means A mentions B's name (textual reference: verify it in the code)."
echo
echo '```mermaid'
echo "flowchart TD"
for layer in "${layers[@]}"; do
  members=()
  for f in "${files[@]}"; do
    [ -n "${id[$f]:-}" ] && [ "$(layer_of "$f")" = "$layer" ] && members+=("$f")
  done
  [ "${#members[@]}" -gt 0 ] || continue
  echo "  subgraph L_${layer//[^[:alnum:]]/_}[\"${layer//\"/}\"]"
  for f in "${members[@]}"; do
    echo "    ${id[$f]}[\"$(basename "$f")<br/>$(lines_of "$f")\"]"
  done
  echo "  end"
done
for from in "${files[@]}"; do
  [ -n "${id[$from]:-}" ] && [ -f "$from" ] || continue
  for to in "${files[@]}"; do
    [ -n "${id[$to]:-}" ] && [ "$from" != "$to" ] || continue
    name="$(stem "$to")" || continue
    [ -n "$name" ] || continue
    if grep -Fqw -- "$name" "$from"; then echo "  ${id[$from]} --> ${id[$to]}"; fi
  done
done
echo "  classDef added fill:#c8e6c9,stroke:#2e7d32,color:#000"
echo "  classDef modified fill:#bbdefb,stroke:#1565c0,color:#000"
echo "  classDef deleted fill:#ffcdd2,stroke:#c62828,color:#000,stroke-dasharray:4"
echo "  classDef risk stroke:#e65100,stroke-width:4px"
for f in "${files[@]}"; do
  [ -n "${id[$f]:-}" ] || continue
  case "${status[$f]}" in A) cls=added ;; D) cls=deleted ;; *) cls=modified ;; esac
  echo "  class ${id[$f]} $cls"
  if is_risk "$f"; then echo "  class ${id[$f]} risk"; fi
done
echo '```'
[ "${#files[@]}" -le "$max_nodes" ] || echo "Only the first $max_nodes files are drawn; the table lists all of them."

# --- files ---
echo
echo "### Files"
echo
echo "| Layer | File | Status | Lines | Review first |"
echo "|---|---|---|---|---|"
for layer in "${layers[@]}"; do
  for f in "${files[@]}"; do
    [ "$(layer_of "$f")" = "$layer" ] || continue
    flag=""
    if is_risk "$f"; then flag="yes"; fi
    echo "| $layer | \`$f\` | $(status_name "${status[$f]}") | $(lines_of "$f") | $flag |"
  done
done

# --- tests ---
echo
echo "### Tests"
echo
tests=0
for f in "${files[@]}"; do
  if is_test "$f"; then
    echo "- $(status_name "${status[$f]}"): \`$f\`"
    tests=$((tests + 1))
  fi
done
[ "$tests" -gt 0 ] || echo "- no test files changed"
untested=()
for layer in "${layers[@]}"; do
  [ "$layer" != "Tests" ] && [ "$layer" != "Other" ] || continue
  for f in "${files[@]}"; do
    if [ "$(layer_of "$f")" = "$layer" ] && [ "${status[$f]}" != "D" ]; then
      untested+=("$layer")
      break
    fi
  done
done
if [ "${#untested[@]}" -gt 0 ] && [ "$tests" -eq 0 ]; then
  echo
  layers_list="$(printf '%s; ' "${untested[@]}")"
  echo "Production code changed in: ${layers_list%; }, but no tests changed. Ask why (refactoring with existing"
  echo "tests is fine; new behaviour needs a test that failed first)."
fi
