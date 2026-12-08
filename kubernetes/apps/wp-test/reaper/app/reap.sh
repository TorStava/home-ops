#!/usr/bin/env bash
# Delete wp-test stacks whose expiry has passed. Each stack has an anchor ConfigMap with the annotation
# wp-test/expires-at (epoch seconds); without it, creation time plus the wp-test/ttl-hours label (default 8).
# DRY_RUN=1 only prints. See docs/wp-test.md.
set -euo pipefail

ns="${WP_TEST_NAMESPACE:-wp-test}"
now="$(date +%s)"

expired="$(kubectl -n "$ns" get configmap -l wp-test/role=anchor -o json | jq -r --argjson now "$now" '
  def ttl: (try (.metadata.labels["wp-test/ttl-hours"] | tonumber) catch 8) // 8;
  def expiry: (try (.metadata.annotations["wp-test/expires-at"] | tonumber) catch null)
    // ((.metadata.creationTimestamp | fromdateiso8601) + ttl * 3600);
  .items[] | select(expiry <= $now) | .metadata.labels["wp-test/name"] // empty')"

if [ -z "$expired" ]; then
  echo "no expired stacks"
  exit 0
fi

status=0
for name in $expired; do
  if ! [[ "$name" =~ ^[a-z0-9]([a-z0-9-]{0,28}[a-z0-9])?$ ]]; then
    echo "skipping odd stack name" >&2
    status=1
    continue
  fi
  echo "reaping expired stack $name"
  if [ "${DRY_RUN:-0}" = 1 ]; then
    continue
  fi
  # Route first, anchor last: a run that fails half way is retried on the next schedule.
  if kubectl -n "$ns" delete httproute,deployment,statefulset,service,job -l "wp-test/name=$name" --ignore-not-found &&
    kubectl -n "$ns" delete secret "$name-db" "$name-admin" --ignore-not-found &&
    kubectl -n "$ns" delete configmap -l "wp-test/name=$name" --ignore-not-found; then
    echo "reaped $name"
  else
    echo "failed to reap $name" >&2
    status=1
  fi
done
exit "$status"
