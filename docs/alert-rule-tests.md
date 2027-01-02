# Alert rule tests

Every custom PrometheusRule has a promtool unit-test fixture in `scripts/tests/`, with at
least one case where the alert fires and one where it stays quiet. A wrong expression
otherwise ships silently: the YAML is valid and the alert never fires.

Run all fixtures from the repository root (needs PyYAML and Docker):

```sh
task test-alert-rules
python3 scripts/test-alert-rules.py volsync-alerts.yaml   # one fixture
```

`scripts/test-alert-rules.py` extracts `spec.groups` from the committed manifest into
`rules.yaml`, copies the fixture next to it and runs `promtool test rules` in the pinned
Prometheus image (version and digest in the script; Renovate-style bumps are a one-line
change). The tests therefore run against the real expression, not a copy.

| Fixture | Rule manifest |
| --- | --- |
| `flux-alerts.yaml` | Flux readiness (kube-prometheus-stack) |
| `volsync-alerts.yaml` | VolSync mover, stale and never-synced backup (kube-prometheus-stack) |
| `cnpg-backup-alerts.yaml` | CNPG base backup and WAL archive (kube-prometheus-stack) |
| `cnpg-alerts.yaml` | CloudNativePG (database) |
| `cloudflare-dns-alerts.yaml` | ExternalDNS sync |
| `gatus-alerts.yaml` | Gatus endpoints |
| `cert-expiry-alerts.yaml` | Gateway certificate expiry (blackbox-exporter) |
| `truenas-alerts.yaml` | TrueNAS exporters, pools, pressure and disk health |
| `vm-alerts.yaml` | VM exporter, memory, swap, CPU and I/O pressure |
| `radarr-sweep-alerts.yaml` | Stale or suspended Radarr sweep CronJobs (downloads) |

## Adding a rule or a fixture

1. Write `scripts/tests/<name>-alerts.yaml` with `rule_files: [rules.yaml]`.
2. Add it to `RULES` in the script. The script fails when a PrometheusRule anywhere
   under `kubernetes/` (any YAML filename) is not in `RULES`.
3. `exp_alerts` must list the rendered annotations (templates expanded). A rule without a
   `severity` label has none in `exp_labels`.
4. Check the fixture can fail: change the threshold in the rule, run, expect FAILED, revert.

## CI

The `Alert Rule Tests` workflow runs on pull requests and on pushes to `main` that change
any YAML under `kubernetes/` (discovery looks at the kind, not the filename), the fixtures,
the script or the workflow. It does not run for other changes.
