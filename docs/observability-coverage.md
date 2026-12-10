# Observability coverage

Which apps expose Prometheus metrics, and which of those have a Grafana dashboard. Audited Thu 10 Dec 2026
(issue #1376) from the `serviceMonitor` / `podMonitor` settings under `kubernetes/` and the `dashboards:`
block in `kubernetes/apps/observability/grafana/app/helmrelease.yaml`.

## How dashboards are loaded

Grafana's chart downloads each entry under `dashboards:` (a grafana.com `gnetId` or a raw `url`) into a
provider folder at start-up. Nothing is stored in a ConfigMap, so there is no 1 MiB ConfigMap limit and no
`last-applied-configuration` annotation to outgrow. The ConfigMap sidecar is enabled too (label
`grafana_dashboard`, folder from the `grafana_folder` annotation), but no dashboard uses it yet. If one
must: a dashboard JSON over about 700 KiB does not fit a ConfigMap with client-side apply, so keep it as a
`url:` entry.

Added for #1376, all upstream JSON on `main` of the owning project:

| Dashboard | Folder | Source |
| --- | --- | --- |
| CloudNativePG | Data | cloudnative-pg/grafana-dashboards |
| Flux cluster | Kubernetes | fluxcd/flux2-monitoring-example |
| Flux control plane | Kubernetes | fluxcd/flux2-monitoring-example |
| External Secrets | Kubernetes | external-secrets/external-secrets |
| Cilium agent | Network | cilium/cilium |

The upstream files use a datasource variable (or `DS_PROMETHEUS` input), so they pick the default
Prometheus datasource. Open each once after the sync and check that panels have data.

## Gap list

### Metrics but no dashboard

Ordered by how much an outage would hurt.

1. Authentik (single sign-on for everything behind it).
2. Gatus (the status page and probes; its own metrics only).
3. Alloy (log shipper; a stall means silent log loss).
4. Forgejo.
5. Keycloak (Turvis).
6. KEDA (scales other apps).
7. Reloader, snapshot-controller, metrics-server.
8. Recyclarr, echo (low value).

Loki, Prometheus, Grafana, VolSync, Dragonfly, cert-manager, Pi-hole, external-dns and cloudflared
already have one.

### Neither metrics nor dashboard

The apps under `kubernetes/apps/self-hosted/`, `downloads/`, `home-automation/` and `music-assistant/`
(about 60 apps). Most expose no metrics endpoint. Immich has one (`docs/immich-metrics.md`) but no dashboard.
Cover these by pod metrics (the Kubernetes dashboards) and Gatus probes unless an app gains an exporter.

## Next

Immich and Authentik are the best next dashboards; Immich ships one upstream.
