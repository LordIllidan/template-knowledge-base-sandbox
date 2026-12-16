#!/usr/bin/env bash
# PR description gate (docs/references/change-review.md): the author (usually an agent) hands the reviewer
# what they need to verify the work, not only the diff.
#   sections   ## Why, ## Changes, ## Testing, ## Risks exist and are filled in (HTML comments do not count)
#   changes    every changed file (not tests, not generated) is named in ## Changes with one sentence
#   testing    every added or changed test file is named in ## Testing (what behaviour it checks)
#   risks      every review-first path (scripts/review-pack.sh) is named in ## Risks
# A file is "named" by its path, or by its file name when that is unique in the change.
# Usage: scripts/check-pr-description.sh <body-file> [base-ref]   (CI passes the PR body; label
# approved:description waives the check for a human-written PR).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
# shellcheck source=/dev/null
. ./.change-policy

body_file="${1:?usage: check-pr-description.sh <body-file> [base-ref]}"
base="${2:-}"
approved=",$(printf '%s' "${CHANGE_POLICY_APPROVED:-}" | sed 's/approved://g; s/ //g'),"
if [[ "$approved" == *",description,"* ]]; then
  echo "APPROVED [description] PR description check waived by a human"
  exit 0
fi
if [ -z "$base" ]; then
  for candidate in origin/main main; do
    if git rev-parse -q --verify "$candidate^{commit}" >/dev/null; then
      base="$candidate"
      break
    fi
  done
fi
[ -n "$base" ] || { echo "pr-description: no base branch (main) found: skipped"; exit 0; }
base="$(git merge-base "$base" HEAD)"

# Body without HTML comments and CR, so template hints do not count as content.
body="$(tr -d '\r' <"$body_file" | perl -0pe 's/<!--.*?-->//gs')"
section() { # heading -> text until the next "## " heading
  printf '%s\n' "$body" | awk -v h="## $1" '
    index($0, "## ") == 1 { on = (tolower($0) == tolower(h)) || (index(tolower($0), tolower(h) " ") == 1); next }
    on { print }'
}

failures=0
block() {
  echo "BLOCKED  [description] $1"
  shift
  local line
  for line in "$@"; do echo "           $line"; done
  failures=$((failures + 1))
}

for heading in Why Changes Testing Risks; do
  if ! printf '%s\n' "$body" | grep -Eiq "^## $heading([[:space:]]|$)"; then
    block "missing section '## $heading' (use .github/pull_request_template.md)"
  elif [ -z "$(section "$heading" | tr -d '[:space:]|-')" ]; then
    block "section '## $heading' is empty"
  fi
done

mapfile -t changed < <(git diff --name-only --find-renames "$base" HEAD |
  { grep -Ev "$REVIEW_EXCLUDE_PATTERN" || true; })
named() { # file section-text
  local base_name
  base_name="$(basename "$1")"
  if printf '%s\n' "$2" | grep -Fq -- "$1"; then return 0; fi
  [ "$(printf '%s\n' "${changed[@]}" | awk -F/ -v b="$base_name" '$NF == b' | wc -l)" -eq 1 ] || return 1
  printf '%s\n' "$2" | grep -Fq -- "$base_name"
}
check_named() { # heading message files...
  local heading="$1" message="$2" text f
  shift 2
  text="$(section "$heading")"
  local missing=()
  for f in "$@"; do named "$f" "$text" || missing+=("$f"); done
  [ "${#missing[@]}" -eq 0 ] || block "$message" "${missing[@]}"
}

prod=()
tests=()
risks=()
for f in "${changed[@]}"; do
  [ -n "$f" ] || continue
  if printf '%s\n' "$f" | grep -Eq "$REVIEW_TEST_PATTERN"; then tests+=("$f"); else prod+=("$f"); fi
  if printf '%s\n' "$f" | grep -Eiq "$RISK_PATTERN" || printf '%s\n' "$f" | grep -Eq "$PROTECTED_PATTERN" ||
    printf '%s\n' "$f" | grep -Eq "$DEPENDENCY_PATTERN"; then risks+=("$f"); fi
done
[ "${#prod[@]}" -eq 0 ] || check_named Changes "files not described in '## Changes' (one sentence each: what and why)" "${prod[@]}"
[ "${#tests[@]}" -eq 0 ] || check_named Testing "test files not described in '## Testing' (which behaviour each checks)" "${tests[@]}"
[ "${#risks[@]}" -eq 0 ] || check_named Risks "review-first files not explained in '## Risks' (what could break, how it was checked)" "${risks[@]}"

if [ "$failures" -gt 0 ]; then
  echo
  echo "pr-description: fill in the PR description (prepare-pr skill). A human-written PR can be waived"
  echo "with the label approved:description."
  exit 1
fi
echo "pr-description: ok (${#prod[@]} changed files, ${#tests[@]} test files, ${#risks[@]} review-first files described)"
