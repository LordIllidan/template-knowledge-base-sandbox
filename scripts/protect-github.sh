#!/usr/bin/env bash
# Makes GitHub enforce the gates (docs/references/quality-gates.md, "Enforcement"). Without this, CI only
# reports: a red pull request can still be merged and anyone can push to main.
#   - ruleset on the default branch: changes only through pull requests, every pull request check in
#     .github/workflows must pass on the latest commit, no force-push, no deletion, no bypass (admins too);
#   - the approved:<kind> labels the change policy reads.
# Usage: scripts/protect-github.sh [required approvals, default 0; use 1+ once a second person reviews].
# Needs gh logged in as a repository admin. Rulesets on private repositories need GitHub Pro/Team.
set -euo pipefail

approvals="${1:-0}"
repo="$(gh repo view --json nameWithOwner --jq .nameWithOwner)"
name="protect-default-branch"

# Check names GitHub reports for the jobs of workflows that run on pull_request: the job's name:, or its id.
# shellcheck disable=SC2016 # awk program, $1 is awk's field
jobs_awk='
  /^jobs:/ { in_jobs = 1; next }
  in_jobs && /^[^ #]/ { in_jobs = 0 }
  in_jobs && /^  [A-Za-z0-9_-]+:[[:space:]]*$/ { if (id != "") print id; id = $1; sub(/:$/, "", id); next }
  in_jobs && /^    name:/ { sub(/^    name:[[:space:]]*/, ""); print; id = ""; next }
  END { if (id != "") print id }'
checks="$(
  for workflow in .github/workflows/*.yml; do
    grep -Eq '^  pull_request:' <<< "$(sed -n '/^on:/,/^[a-z]/p' "$workflow")" || continue
    awk "$jobs_awk" "$workflow"
  done | sed "s/^['\"]//; s/['\"]\$//" | sort -u
)"
[ -n "$checks" ] || { echo "no pull_request jobs found in .github/workflows" >&2; exit 1; }

[[ "$approvals" =~ ^[0-9]+$ ]] || { echo "approvals must be a number, got '$approvals'" >&2; exit 1; }

# JSON built in bash: only gh is needed (no jq).
json_string() { local s="${1//\\/\\\\}"; printf '"%s"' "${s//\"/\\\"}"; }
required=""
while IFS= read -r check; do
  required+="${required:+,}{\"context\":$(json_string "$check")}"
done <<< "$checks"
last_push=false
[ "$approvals" -eq 0 ] || last_push=true
ruleset="{\"name\":\"$name\",\"target\":\"branch\",\"enforcement\":\"active\",\"bypass_actors\":[],
\"conditions\":{\"ref_name\":{\"include\":[\"~DEFAULT_BRANCH\"],\"exclude\":[]}},
\"rules\":[{\"type\":\"deletion\"},{\"type\":\"non_fast_forward\"},
{\"type\":\"pull_request\",\"parameters\":{\"required_approving_review_count\":$approvals,
\"dismiss_stale_reviews_on_push\":true,\"require_code_owner_review\":false,
\"require_last_push_approval\":$last_push,\"required_review_thread_resolution\":true}},
{\"type\":\"required_status_checks\",\"parameters\":{\"strict_required_status_checks_policy\":true,
\"required_status_checks\":[$required]}}]}"

id="$(gh api "repos/$repo/rulesets" --jq ".[] | select(.name == \"$name\") | .id")"
if [ -n "$id" ]; then
  printf '%s' "$ruleset" | gh api --method PUT "repos/$repo/rulesets/$id" --input - > /dev/null
else
  printf '%s' "$ruleset" | gh api --method POST "repos/$repo/rulesets" --input - > /dev/null
fi
echo "ruleset '$name' on $repo: pull requests only, $approvals approval(s), required checks:"
printf '%s\n' "$checks" | sed 's/^/  - /'

declare -A labels=(
  [tests]="A human approves changing or removing existing tests"
  [suppressions]="A human approves new lint/type/analyzer suppressions"
  [gates]="A human approves changing gate configuration"
  [dependencies]="A human checked each new or changed dependency"
  [size]="A human approves a change larger than MAX_CHANGED_LINES"
  [characterization]="New tests pin existing behaviour and pass on the base code"
  [description]="A human wrote the PR description; skip the description check"
)
for kind in "${!labels[@]}"; do
  gh label create "approved:$kind" --repo "$repo" --color B60205 --description "${labels[$kind]}" --force > /dev/null
done
echo "labels approved:{$(printf '%s\n' "${!labels[@]}" | sort | paste -sd, -)} ready (only humans set them)"
