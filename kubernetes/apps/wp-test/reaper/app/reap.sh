#!/usr/bin/env bash
# Delete wp-test stacks whose expiry has passed. Each stack has an anchor ConfigMap with the annotation
# wp-test/expires-at (epoch seconds); without it, creation time plus the wp-test/ttl-hours label (default 8).
# Every other object of a stack is owned by its anchor, so deleting the anchor removes the stack (garbage collection).
# The delete carries a UID precondition: a stack removed and recreated under the same name after the snapshot is a
# different anchor and is left alone. DRY_RUN=1 only prints. See docs/wp-test.md.
set -euo pipefail

ns="${WP_TEST_NAMESPACE:-wp-test}"

# Expired anchors as "name uid" lines.
expired() {
  local now
  now="$(date +%s)"
  kubectl -n "$ns" get configmap -l wp-test/role=anchor -o json | jq -r --argjson now "$now" '
    def ttl: (try (.metadata.labels["wp-test/ttl-hours"] | tonumber) catch 8) // 8;
    def expiry: (try (.metadata.annotations["wp-test/expires-at"] | tonumber) catch null)
      // ((.metadata.creationTimestamp | fromdateiso8601) + ttl * 3600);
    .items[] | select(expiry <= $now) | "\(.metadata.labels["wp-test/name"] // "") \(.metadata.uid)"'
}

# reap_one NAME UID: 0 reaped or already gone or replaced (left alone), 1 failed.
reap_one() {
  local name="$1" uid="$2" out
  if ! [[ "$name" =~ ^[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$ ]]; then
    echo "skipping odd stack name" >&2
    return 1
  fi
  echo "reaping expired stack $name"
  if [ "${DRY_RUN:-0}" = 1 ]; then
    return 0
  fi
  if out="$(printf '{"kind":"DeleteOptions","apiVersion":"v1","propagationPolicy":"Background","preconditions":{"uid":"%s"}}' "$uid" |
    kubectl -n "$ns" delete --raw "/api/v1/namespaces/$ns/configmaps/$name-stack" -f - 2>&1)"; then
    echo "reaped $name"
    return 0
  fi
  case "$out" in
    *NotFound* | *"not found"*) echo "stack $name is already gone" ;;
    *Conflict* | *UID*) echo "stack $name was replaced since the snapshot: left alone" ;;
    *)
      echo "failed to reap $name: $out" >&2
      return 1
      ;;
  esac
}

main() {
  local list status=0 name uid
  list="$(expired)"
  if [ -z "$list" ]; then
    echo "no expired stacks"
    return 0
  fi
  while read -r name uid; do
    reap_one "$name" "$uid" || status=1
  done <<<"$list"
  return "$status"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main
fi
