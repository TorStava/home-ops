---
paths:
  - "kubernetes/apps/observability/**"
  - "docs/logs*.md"
---

# Observability lessons

- `kube_pod_status_phase` and kube-state-metrics StateSet metrics emit 0 for the states a pod is not in: always `== 1` in alert expressions.
- Failed mover pods are replaced on each retry, leaving one-sample gaps: wrap the expression in `max_over_time(...[5m:1m])` so `for` does not reset.
- Test rules with `promtool` in a container (the mount directory must be world-readable). Test kube-state-metrics `customResourceState` by running it locally with `--custom-resource-state-only`.
- Test an Alloy `stage.replace` without a cluster: run the live Alloy image with the PR's `loki.process` block, `forward_to` a `loki.echo`, feed it a `local.file_match` + `loki.source.file` of sample lines. Logging must be `info` or `loki.echo` prints nothing. `alloy fmt` checks it parses.
- A retention or redaction claim in `docs/logs*.md` is checked against the config that implements it, not the doc.
- Blackbox `Probe` objects need the `release: kube-prometheus-stack` label to be picked up. A probe's `instance` is its URL, so label the gateway (or similar) in `staticConfig.labels` and use that in alert text; the URL holds the domain.
