---
paths:
  - "kubernetes/apps/observability/**"
  - "docs/logs*.md"
---

# Observability lessons

- A custom PrometheusRule needs a promtool fixture in `scripts/tests/` and a line in `RULES` in `scripts/test-alert-rules.py` (CI fails without it); `exp_alerts` must list the rendered annotations, and a rule without a `severity` label has none in `exp_labels`.
- `kube_pod_status_phase` and kube-state-metrics StateSet metrics emit 0 for the states a pod is not in: always `== 1` in alert expressions.
- Failed mover pods are replaced on each retry, leaving one-sample gaps: wrap the expression in `max_over_time(...[5m:1m])` so `for` does not reset.
- Test rules with `promtool` in a container (the mount directory must be world-readable). Test kube-state-metrics `customResourceState` by running it locally with `--custom-resource-state-only`.
- Test an Alloy `stage.replace` without a cluster: run the live Alloy image with the PR's `loki.process` block, `forward_to` a `loki.echo`, feed it a `local.file_match` + `loki.source.file` of sample lines. Logging must be `info` or `loki.echo` prints nothing. `alloy fmt` checks it parses.
- A retention or redaction claim in `docs/logs*.md` is checked against the config that implements it, not the doc.
- Blackbox `Probe` objects need the `release: kube-prometheus-stack` label to be picked up. A probe's `instance` is its URL, so label the gateway (or similar) in `staticConfig.labels` and use that in alert text; the URL holds the domain.
- Immich's Prometheus exporter answers `400 Bad Request` on every path while `IMMICH_HOST` is unset: it builds `new URL(path, "http://<host>:<port>/")` from the default host `::`, which is not a valid URL. A target that is `down` with HTTP 400 while the port answers is this, not a NetworkPolicy; set `IMMICH_HOST: 0.0.0.0` on the server (`docs/immich-metrics.md`).
- A promtool `input_series` interval over 5m leaves gaps past the lookback delta, so `for` resets between samples: keep fixture intervals at 1m (long windows as `0x3000`). Without Docker, run the release `promtool` binary of the version pinned in `scripts/test-alert-rules.py` on `spec.groups` of the manifest.
- Capacity and state comparisons require an emitted series. Add an `absent(...)` alert for an expected pool's missing metric, and test disappearance using `stale` so the lookback window cannot keep the previous sample visible.
