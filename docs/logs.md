# Logs: labels, retention and alerts

Pod logs go from Alloy (`kubernetes/apps/observability/alloy`) to Loki (`kubernetes/apps/observability/loki`).
Talos node logs arrive separately with `job="talos"`.

## Labels

Every pod log stream carries `namespace`, `pod`, `container` and `app`. `app` is `app.kubernetes.io/name`,
else the `app` label, else `app.kubernetes.io/instance`. There are no per-request labels (no uid, ip or path),
so a container is one stream.

```logql
{namespace="self-hosted", app="slektly"}
sum by (namespace, app) (count_over_time({namespace=~".+"}[5m]))
```

## Retention

Logs are kept 90 days (`limits_config.retention_period: 2160h`). The compactor has `retention_enabled: true`,
so chunks past that age are deleted from the volume; without it the setting is only a query limit.
The 50Gi volume is sized for it: ingest is about 0.5 GB of stored chunks per week, so 90 days is about 7 GB.
Check the volume with `kubelet_volume_stats_used_bytes{persistentvolumeclaim="storage-loki-0"}`.

## Alerts on log lines

The Loki ruler evaluates rules from ConfigMaps labelled `loki_rule` in the `observability` namespace.
The chart's rules sidecar writes them to `/rules/fake` (auth is off, so the tenant is `fake`). The ruler sends
firing alerts to Alertmanager, which routes everything not matched elsewhere to Pushover.

Rules live in `kubernetes/apps/observability/loki/app/rules/`. Slektly (`namespace="self-hosted"`, `app="slektly"`),
all severity `warning`, each firing on any matching line in the last hour:

| Alert | Log line it matches |
| --- | --- |
| `SlektlyStoredViewOverTrigger` | `a stored view passed the ADR 0031 trigger` |
| `SlektlyRebuildFailed` | `rebuild failed, tried again later` |
| `SlektlyNoticePassFailed` | `mail notice pass failed` |

Alert text is fixed. It never repeats a log line or a label that could hold user data, so read the log in Grafana
(Explore, Loki) for the tree id or error code.

To add a rule: a new `groups:` file in `rules/`, listed in the `configMapGenerator` of `loki/app/kustomization.yaml`
(same label and `k8s-sidecar-target-directory: /rules/fake` annotation). Test it locally first by running the
Loki image with the rule file and a stub Alertmanager.
