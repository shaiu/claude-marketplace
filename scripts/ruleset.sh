#!/usr/bin/env bash
# Keep a repository's main-branch ruleset the same as .github/rulesets/main.json.
#
#   scripts/ruleset.sh apply <owner/repo>   create the ruleset, or update the one with the same name
#   scripts/ruleset.sh check <owner/repo>   exit 0 only if the live ruleset matches the file
#
# Needs gh (logged in with admin access to the repository) and jq.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd -P)
file="$here/../.github/rulesets/main.json"
file=$(cd "$(dirname "$file")" && pwd -P)/$(basename "$file")

usage() {
  echo "usage: $0 apply|check <owner/repo>" >&2
  exit 64
}

[ $# -eq 2 ] || usage
cmd=$1
repo=$2
case $repo in
  */*) ;;
  *) usage ;;
esac
for tool in gh jq; do
  command -v "$tool" >/dev/null || { echo "ruleset: $tool is not installed" >&2; exit 69; }
done

name=$(jq -r .name "$file")

# Prints the id of the repository's own ruleset named $name, or nothing.
# Fails when there is more than one: apply and check would not know which to use.
# Callers run it as `id=$(find_id) || ...`, where `set -e` does not apply, so
# every failure here returns 1 explicitly. A failed listing must never read as
# "no ruleset": apply would then create a duplicate.
find_id() {
  local list ids
  list=$(gh api "repos/$repo/rulesets?includes_parents=false&per_page=100") || {
    echo "ruleset: cannot list rulesets of $repo (gh api failed): $list" >&2
    return 1
  }
  ids=$(jq -r --arg n "$name" '
    if type != "array" then error("not a list of rulesets") else . end
    | [.[] | select(.name == $n and (.source_type // "Repository") == "Repository") | .id | tostring]
    | join(" ")' <<<"$list") || {
    echo "ruleset: cannot list rulesets of $repo (unexpected reply): $list" >&2
    return 1
  }
  case $ids in
    *" "*)
      echo "ruleset: $repo has several rulesets named \"$name\" (ids $ids). Delete all but one in the repository settings." >&2
      return 1
      ;;
  esac
  printf '%s' "$ids"
}

# One line per way the live ruleset (input) differs from the file ($want).
# GitHub adds fields and default parameters of its own, so only the file's
# parameters are compared, but every rule type must match both ways.
read -r -d '' DIFF <<'JQ' || true
def norm: if type == "array" then sort else . end;
$want[0] as $w
| . as $l
| (if $l.enforcement != "active"
     then "enforcement is \($l.enforcement | tojson), want \"active\"" else empty end),
  (if $l.bypass_actors == null
     then "bypass_actors was not returned (reading it needs admin access), so it cannot be shown to be empty"
   elif ($l.bypass_actors | length) > 0
     then "bypass_actors is not empty: \($l.bypass_actors | tojson)" else empty end),
  (if ($l.current_user_can_bypass // "never") != "never"
     then "current_user_can_bypass is \($l.current_user_can_bypass | tojson), want \"never\"" else empty end),
  (if $l.target != $w.target
     then "target is \($l.target | tojson), want \($w.target | tojson)" else empty end),
  (["include", "exclude"][] as $k
   | ($l.conditions.ref_name[$k] // []) as $got
   | ($w.conditions.ref_name[$k] // []) as $exp
   | if ($got | sort) != ($exp | sort)
       then "conditions.ref_name.\($k) is \($got | tojson), want \($exp | tojson)" else empty end),
  ($w.rules[] as $r
   | ([$l.rules[]? | select(.type == $r.type)] | first) as $m
   | if $m == null then "missing rule: \($r.type)"
     else ($m.parameters // {}) as $mp
       | ($r.parameters // {}) | to_entries[]
       | select(($mp[.key] | norm) != (.value | norm))
       | "rule \($r.type): \(.key) is \($mp[.key] | tojson), want \(.value | tojson)"
     end),
  (([$l.rules[]?.type] - [$w.rules[].type]) | unique[] | "extra rule: \(.)")
JQ

check() {
  local id live problems
  id=$(find_id) || return 1
  if [ -z "$id" ]; then
    echo "ruleset: $repo has no ruleset named \"$name\". Run: $0 apply $repo" >&2
    return 1
  fi
  live=$(gh api "repos/$repo/rulesets/$id") || {
    echo "ruleset: cannot read ruleset $id of $repo (gh api failed): $live" >&2
    return 1
  }
  problems=$(jq -r --slurpfile want "$file" "$DIFF" <<<"$live") || {
    echo "ruleset: cannot compare ruleset $id of $repo with $file" >&2
    return 1
  }
  if [ -n "$problems" ]; then
    echo "ruleset: $repo ruleset \"$name\" (id $id) differs from $file:" >&2
    sed 's/^/  - /' <<<"$problems" >&2
    return 1
  fi
  echo "ruleset: $repo ruleset \"$name\" (id $id) matches $file"
}

apply() {
  local id
  id=$(find_id) || return 1
  if [ -n "$id" ]; then
    gh api -X PUT "repos/$repo/rulesets/$id" --input "$file" >/dev/null
    echo "ruleset: updated \"$name\" (id $id) on $repo"
  else
    gh api -X POST "repos/$repo/rulesets" --input "$file" >/dev/null
    echo "ruleset: created \"$name\" on $repo"
  fi
  check
}

case $cmd in
  apply) apply ;;
  check) check ;;
  *) usage ;;
esac
