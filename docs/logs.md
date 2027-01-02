# Logs: labels, retention and alerts

Pod logs go from Alloy (`kubernetes/apps/observability/alloy`) to Loki (`kubernetes/apps/observability/loki`).
Talos node logs arrive separately with `job="talos"`.

## Labels

Every pod log stream carries `namespace`, `pod`, `container` and `app`, plus `job` and `instance`
(`namespace/pod:container`). `app` is `app.kubernetes.io/name`,
else the `app` label, else `app.kubernetes.io/instance`. `service_name` (derived by Loki) is now the `app` value
instead of `loki.source.kubernetes.pods`. There are no per-request labels (no uid, ip or path), so a container is
one stream, as before (`instance` already split streams per container). Lines from before the change only have `job`.

```logql
{namespace="self-hosted", app="slektly"}
sum by (namespace, app) (count_over_time({namespace=~".+"}[5m]))
```

## Retention

Logs are kept 90 days (`limits_config.retention_period: 2160h`). The compactor has `retention_enabled: true`,
so chunks past that age are deleted from the volume; without it nothing is deleted.
The 50Gi volume is sized for it: ingest is about 0.5 GB of stored chunks per week, so 90 days is about 7 GB.
Check the volume with `kubelet_volume_stats_used_bytes{persistentvolumeclaim="storage-loki-0"}`.

One stream is kept shorter: the direct gateway's access log, `{log_stream="direct-gateway-access"}`, 30 days
(`limits_config.retention_stream`, 720h, priority 1). Alloy sets that label on the access-log lines of
`kube-system/direct` that Cilium's Envoy writes to its stdout; they hold client addresses. See
`docs/immich-direct.md`, "Access log". The label value is fixed, so it adds one stream.

## Deleting logs, and who can reach Loki

`limits_config.deletion_mode: filter-and-delete` turns on the delete API (`POST /loki/api/v1/delete`): it removes
lines matching a selector and line filter, for example to remove personal data that got logged. A request waits
the compactor's 24 h cancel period (`GET /loki/api/v1/delete` shows its status, `DELETE` cancels it), then the
lines are rewritten out of the chunks. `end` may not be in the future.

Loki has no auth, so `loki/app/networkpolicy.yaml` limits port 3100 to Alloy (push), Grafana (query), Prometheus
(scrape) and Loki itself. The policy keeps ordinary pods out. It does not cover the node, hostNetwork pods (Cilium lets host traffic in) or a person with `services/proxy` or `pods/portforward` rights, who can still reach Loki. A person uses
`kubectl -n observability port-forward loki-0 3100:3100` and then `http://127.0.0.1:3100`, for the delete API and
for pushing a test line. (The API server's service proxy also works for whoever has that right.)

```sh
kubectl -n observability port-forward loki-0 3100:3100 &
curl -s -X POST -G http://127.0.0.1:3100/loki/api/v1/delete \
  --data-urlencode 'query={job="loki.source.kubernetes.pods", instance=~"self-hosted/turvis-keycloak-.+"} |= "[org.keycloak.events]" |= "LOGIN_ERROR"' \
  --data-urlencode "start=$(date -u -d 2026-10-30 +%s)" --data-urlencode "end=$(date -u +%s)"
```

## Personal data in logs

Keycloak's event logger (the Turvis Keycloak) wrote failed logins at WARN with the user id, IP and the username
typed (often an e-mail address). `KC_SPI_EVENTS_LISTENER__JBOSS_LOGGING__ERROR_LEVEL=debug` in its HelmRelease
moves error events (`LOGIN_ERROR` and the like) below the INFO log level, so they are no longer logged; success
events were already at DEBUG. Keycloak's own event store and admin console are unchanged. Authentik logs its events (login, logout, failed mail) as JSON lines. For `login_failed` events Alloy masks the
typed username and the matched account's name and e-mail (`loki.process "pods"` in `config.alloy`, scoped to
`app="authentik"`) before the line reaches Loki. Other authentik events still carry the signed-in user's own
e-mail, as does the failed "update available" mail; they are not changed. Check a new app the same way: a LogQL count of lines with `@` next to
login/auth words, counts only.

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
| `DirectGatewayErrorBurst` | one client address got over 30 answers with status 401 or 404 from the direct gateway in 10 minutes (`rules/direct-gateway.yaml`) |
| `AuthentikFailedLoginBurst` | 10 or more `login_failed` events from Authentik in 10 minutes (`rules/cluster-logs.yaml`) |
| `AppLogOutOfMemory` | any line with "out of memory", `OutOfMemory` or "oom kill" in any pod's log (Loki and Grafana left out) in 10 minutes. Karakeep is matched separately: its `Parse subprocess OOM killed` line is always left out (`KarakeepCrawlerOOM` covers it), and its other OOM lines, V8's `JavaScript heap out of memory` included, are muted only while a parser OOM is logged within 15 minutes. A lone heap OOM in Karakeep's web or workers process still alerts (s6 restarts it inside the container, so the restart count does not move). The Karakeep selector also covers the karakeep-chrome and meilisearch pods |
| `KarakeepArchiveDiscarded` | `Discarding page archive` from Karakeep; not active yet, it stays silent until `CRAWLER_FULL_PAGE_ARCHIVE_MAX_SIZE_MB` is set (`namespace="self-hosted"`, `app="karakeep"`, `rules/karakeep.yaml`; runbook in `docs/runbooks/karakeep-ai.md`) |
| `KarakeepCrawlerOOM` | `Parse subprocess OOM killed` from Karakeep (same file and runbook) |
| `AppPanicOrFatal` | any line with `panic` or the word `fatal` in Slektly, Afterword or Turvis in 10 minutes |
| `AppErrorBurst` | 10 or more error-level lines (`detected_level` error, fatal or critical) from one of those three apps in 10 minutes |

The `cluster-logs.yaml` rules are all severity `warning` and look at the last 10 minutes. Thresholds come from 7 days of logs
(Wed 2 Dec to Wed 9 Dec 2026), measured with the same expressions: failed Authentik sign-ins 0, out-of-memory lines 0,
panic or fatal lines 0, error-level lines of the three apps 4 in the whole week (all Turvis, at most 2 in any 10 minutes).
So the thresholds (10 for the bursts, any for panic/OOM) sit well above a healthy week. Re-measure with the count part of
an expression in Grafana (Explore) over 7 days before changing one. A pod killed by the kernel for memory does not write
that to its own log, so `AppLogOutOfMemory` only catches apps that report it themselves (JVM, Node, Postgres); the kernel
kill itself is a restart reason in the Kubernetes metrics, not in Loki.

Alert text is fixed. It never repeats a log line or a label that could hold user data, so read the log in Grafana
(Explore, Loki) for the tree id or error code.

To add a rule: a new `groups:` file in `rules/`, listed in the `configMapGenerator` of `loki/app/kustomization.yaml`
(same label and `k8s-sidecar-target-directory: /rules/fake` annotation). Test it locally first by running the
Loki image with the rule file and a stub Alertmanager.
