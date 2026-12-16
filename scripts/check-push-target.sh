#!/usr/bin/env bash
# pre-push hook (lefthook, stdin = "<local ref> <local sha> <remote ref> <remote sha>" per ref): changes reach
# main/master only through a pull request with green CI. Creating the branch (first push of a new repo) is
# allowed. GitHub enforces the same with `just protect`; this catches it before the push leaves the machine.
set -euo pipefail

zero='^0+$'
status=0
while read -r _local_ref local_sha remote_ref remote_sha; do
  case "$remote_ref" in
    refs/heads/main | refs/heads/master) ;;
    *) continue ;;
  esac
  [[ "$local_sha" =~ $zero ]] && { echo "BLOCKED  deleting ${remote_ref#refs/heads/}"; status=1; continue; }
  [[ "$remote_sha" =~ $zero ]] && continue
  echo "BLOCKED  push to ${remote_ref#refs/heads/}: push a branch and open a pull request instead"
  status=1
done
exit "$status"
