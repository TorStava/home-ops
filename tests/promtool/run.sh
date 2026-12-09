#!/usr/bin/env bash
# Unit-test the PrometheusRules under tests/promtool with promtool in a container.
set -euo pipefail
root="$(git rev-parse --show-toplevel)"
tmp="$(mktemp -d)"; chmod a+rx "$tmp"; trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/rules" "$tmp/tests"
yq '{"groups": .spec.groups}' "$root/kubernetes/apps/observability/kube-prometheus-stack/app/cnpg-prometheusrule.yaml" > "$tmp/rules/cnpg-backup.rules.yaml"
cp "$root"/tests/promtool/*.test.yaml "$tmp/tests/"
chmod -R a+rX "$tmp"
docker run --rm --entrypoint promtool -v "$tmp/rules:/rules:ro" -v "$tmp/tests:/tests:ro" \
  quay.io/prometheus/prometheus:latest test rules /tests/cnpg-backup.test.yaml
