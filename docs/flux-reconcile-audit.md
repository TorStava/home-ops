# Flux Kustomization reconciliation audit

Snapshot of every Flux Kustomization under `kubernetes/apps` on Thu 10 Dec 2026 (`ks.yaml` plus `self-hosted/turvis/ks-storage-mail.yaml`): 115 files and 138 Kustomizations. This is a static audit, not a claim about live readiness. The parent `cluster-apps` patch sets each child interval to 10m and retry interval to 1m. All 138 specify a timeout; an unset `wait` defaults to false. A timeout alone does not observe workload health. With `wait: true`, Flux checks all reconciled resources and ignores explicit health checks; otherwise the listed health checks govern readiness.

PR #1418 added VolSync and KEDA dependency edges and a VolSync HelmRelease health check. Those changes can hold dependent reconciliations while the provider is unhealthy. This update makes no further manifest changes: adding checks or dependencies would also change readiness or ordering, beyond faster failure reporting. Existing workloads can continue running while a dependent reconciliation is blocked.

## Outstanding decisions

- ExternalSecret consumers commonly lack a dependency on the secret store. The common component itself creates an ExternalSecret; its reconciliation can retry while the store is unavailable. Adding edges affects cold start and can block later updates. The `turvis-garage` dependency on `external-secrets` does not guarantee its HelmRelease or CRDs are ready because the provider has `wait: false` and no health check. The `bitwarden` Kustomization also has no explicit dependencies on the External Secrets and cert-manager providers of its checked resources; assess bootstrap ordering and cycles before changing it.
- ServiceMonitor and PrometheusRule consumers often lack an edge to the monitoring CRD provider. A provider edge is useful only when its Ready condition actually guarantees CRDs are installed; `kube-prometheus-stack` has no workload health check. Assess chart installation and bootstrap before adding edges.
- `external-secrets`, `snapshot-controller`, `gateway-api-crds` and `openebs` have no health checks and explicitly set `wait: false`. Their dependents can proceed after the HelmRelease manifest is applied, before its chart is ready. Verify the actual provider resources and bootstrap sequence before adding checks.
- CNPG and Dragonfly operators have no HelmRelease health check. CRD readiness alone does not prove the operators can reconcile clusters. The CNPG backup component also creates resources for the Barman plugin; examine plugin and CRD ordering alongside recovery and bootstrap before adding dependencies.
- A missing dependency is not necessarily wrong: storage provisioners and secrets may be referenced through charts or existing resources, and controllers can retry. Conversely, a listed dependency may report Ready before its controller or CRDs are ready. Review rendered manifests, chart behavior and provider health for each candidate rather than treating absence as a failure by itself.

## Inventory

Each row identifies the source file and object, the explicit timeout and wait setting, whether `healthChecks` is present, and the declared dependencies. `—` means absent. An unset `wait` and `false` both disable all-resource waiting. Entries with neither `wait: true` nor health checks do not wait for workload health. The table lists declared dependencies, not a proof that every required edge exists. Names in the dependency column are Kubernetes resource names, not network hostnames.

| File | Kustomization | Timeout | wait | healthChecks | dependsOn |
| --- | --- | --- | --- | --- | --- |
| `kubernetes/apps/actions-runners/controller/ks.yaml` | `actions-runners-controller` | 5m | false | — | flux-system/actions-runners-platform |
| `kubernetes/apps/actions-runners/platform/ks.yaml` | `actions-runners-platform` | 5m | false | — | external-secrets/bitwarden |
| `kubernetes/apps/actions-runners/repo-1/ks.yaml` | `actions-runners-repo-1` | 5m | false | — | flux-system/actions-runners-platform, flux-system/actions-runners-controller |
| `kubernetes/apps/builders/platform/ks.yaml` | `builders` | 5m | unset | — | — |
| `kubernetes/apps/cert-manager/cert-manager/ks.yaml` | `cert-manager` | 5m | unset | yes | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg-barman-cloud-crds` | 5m | unset | yes | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg-crds` | 5m | unset | yes | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg` | 5m | unset | — | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg-barman-cloud` | 5m | unset | — | database/cnpg-crds |
| `kubernetes/apps/database/cnpg/ks.yaml` | `postgres-cluster` | 5m | unset | yes | database/cnpg-crds, openebs-system/openebs |
| `kubernetes/apps/database/cnpg/ks.yaml` | `pgadmin` | 5m | unset | — | volsync-system/volsync |
| `kubernetes/apps/database/dragonfly/ks.yaml` | `dragonfly-crds` | 5m | unset | yes | — |
| `kubernetes/apps/database/dragonfly/ks.yaml` | `dragonfly` | 5m | unset | — | database/dragonfly-crds |
| `kubernetes/apps/database/dragonfly/ks.yaml` | `dragonfly-cluster` | 5m | unset | — | database/dragonfly |
| `kubernetes/apps/default/echo/ks.yaml` | `echo` | 5m | false | — | — |
| `kubernetes/apps/downloads/bazarr/ks.yaml` | `bazarr` | 5m | false | — | openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/bazarr/ks.yaml` | `bazarr-4k` | 5m | false | — | openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/bazarr/ks.yaml` | `subgen` | 5m | false | — | openebs-system/openebs |
| `kubernetes/apps/downloads/flaresolverr/ks.yaml` | `flaresolverr` | 5m | unset | — | — |
| `kubernetes/apps/downloads/jellyseerr/ks.yaml` | `jellyseerr` | 5m | false | — | openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/lidarr/ks.yaml` | `lidarr` | 5m | false | — | observability/keda, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/maintainerr/ks.yaml` | `maintainerr` | 5m | false | — | openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/plex-courses/ks.yaml` | `plex-courses` | 5m | unset | — | — |
| `kubernetes/apps/downloads/prowlarr/ks.yaml` | `prowlarr` | 5m | false | — | observability/keda, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/qbittorrent/ks.yaml` | `qbittorrent` | 5m | unset | — | kube-system/generic-device-plugin, observability/keda, volsync-system/volsync |
| `kubernetes/apps/downloads/radarr-4k/ks.yaml` | `radarr-4k` | 5m | false | — | observability/keda, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/radarr/ks.yaml` | `radarr` | 5m | false | — | observability/keda, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/recyclarr/ks.yaml` | `recyclarr` | 5m | unset | — | volsync-system/volsync |
| `kubernetes/apps/downloads/sabnzbd/ks.yaml` | `sabnzbd` | 5m | unset | — | observability/keda, volsync-system/volsync |
| `kubernetes/apps/downloads/sonarr-4k/ks.yaml` | `sonarr-4k` | 5m | false | — | observability/keda, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/sonarr/ks.yaml` | `sonarr` | 5m | false | — | observability/keda, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/tautulli/ks.yaml` | `tautulli` | 5m | false | — | observability/keda, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/tdarr/ks.yaml` | `tdarr` | 5m | false | — | openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/tdarr/ks.yaml` | `tdarr-node` | 5m | false | — | downloads/tdarr |
| `kubernetes/apps/downloads/tdarr/ks.yaml` | `tdarr-inform` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/downloads/tubearchivist/ks.yaml` | `dragonfly-tubearchivist` | 5m | unset | — | database/dragonfly |
| `kubernetes/apps/downloads/tubearchivist/ks.yaml` | `tubearchivist-elasticsearch` | 5m | false | — | openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/downloads/tubearchivist/ks.yaml` | `tubearchivist-web` | 5m | false | — | observability/keda, openebs-system/openebs, database/dragonfly-cluster, downloads/tubearchivist-elasticsearch, volsync-system/volsync |
| `kubernetes/apps/external-secrets/bitwarden/ks.yaml` | `bitwarden` | 5m | unset | yes | — |
| `kubernetes/apps/external-secrets/external-secrets/ks.yaml` | `external-secrets` | 5m | false | — | — |
| `kubernetes/apps/external-services/garage/ks.yaml` | `garage` | 5m | unset | — | — |
| `kubernetes/apps/external-services/home-assistant/ks.yaml` | `home-assistant` | 5m | unset | — | — |
| `kubernetes/apps/external-services/nextcloud/ks.yaml` | `nextcloud` | 5m | unset | — | — |
| `kubernetes/apps/external-services/plex/ks.yaml` | `plex` | 5m | unset | — | — |
| `kubernetes/apps/external-services/truenas/ks.yaml` | `truenas` | 5m | unset | — | — |
| `kubernetes/apps/external-services/zigbee2mqtt/ks.yaml` | `zigbee2mqtt` | 5m | unset | — | — |
| `kubernetes/apps/flux-system/flux-instance/ks.yaml` | `flux-instance` | 5m | false | — | flux-system/flux-operator |
| `kubernetes/apps/flux-system/flux-operator/ks.yaml` | `flux-operator` | 5m | false | yes | — |
| `kubernetes/apps/home-automation/esphome/ks.yaml` | `esphome` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/home-automation/node-red/ks.yaml` | `node-red` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/immich-direct/photos-direct/ks.yaml` | `photos-direct` | 5m | unset | — | kube-system/cilium-gateway, network/cloudflare-dns, self-hosted/immich |
| `kubernetes/apps/kube-system/cilium/ks.yaml` | `cilium` | 5m | false | — | — |
| `kubernetes/apps/kube-system/cilium/ks.yaml` | `cilium-gateway` | 15m | true | — | cert-manager/cert-manager, kube-system/gateway-api-crds |
| `kubernetes/apps/kube-system/coredns/ks.yaml` | `coredns` | 5m | false | — | — |
| `kubernetes/apps/kube-system/gateway-api-crds/ks.yaml` | `gateway-api-crds` | 5m | false | — | — |
| `kubernetes/apps/kube-system/generic-device-plugin/ks.yaml` | `generic-device-plugin` | 5m | false | — | — |
| `kubernetes/apps/kube-system/metrics-server/ks.yaml` | `metrics-server` | 5m | false | — | — |
| `kubernetes/apps/kube-system/reloader/ks.yaml` | `reloader` | 5m | false | — | — |
| `kubernetes/apps/kube-system/snapshot-controller/ks.yaml` | `snapshot-controller` | 5m | false | — | — |
| `kubernetes/apps/music-assistant/music-assistant/ks.yaml` | `music-assistant` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/network/cloudflare-dns/ks.yaml` | `cloudflare-dns` | 5m | true | — | — |
| `kubernetes/apps/network/cloudflare-tunnel/ks.yaml` | `cloudflare-tunnel` | 5m | false | — | — |
| `kubernetes/apps/network/dnscrypt-proxy/ks.yaml` | `dnscrypt-proxy` | 5m | unset | — | — |
| `kubernetes/apps/network/pihole-external-dns/ks.yaml` | `pihole-external-dns` | 5m | unset | — | network/pihole |
| `kubernetes/apps/network/pihole/ks.yaml` | `pihole` | 5m | unset | — | openebs-system/openebs |
| `kubernetes/apps/node-exporter/node-exporter/ks.yaml` | `node-exporter` | 5m | false | — | — |
| `kubernetes/apps/observability/alloy/ks.yaml` | `alloy` | 10m | false | — | observability/loki |
| `kubernetes/apps/observability/blackbox-exporter/ks.yaml` | `blackbox-exporter` | 5m | false | — | observability/kube-prometheus-stack |
| `kubernetes/apps/observability/gatus/ks.yaml` | `gatus` | 5m | false | — | volsync-system/volsync, openebs-system/openebs |
| `kubernetes/apps/observability/grafana/ks.yaml` | `grafana` | 5m | unset | — | — |
| `kubernetes/apps/observability/keda/ks.yaml` | `keda` | 5m | unset | yes | — |
| `kubernetes/apps/observability/kube-prometheus-stack/ks.yaml` | `kube-prometheus-stack` | 5m | false | — | external-secrets/bitwarden |
| `kubernetes/apps/observability/loki/ks.yaml` | `loki` | 10m | unset | yes | volsync-system/volsync |
| `kubernetes/apps/observability/redfish-exporter/ks.yaml` | `redfish-exporter` | 15m | false | — | external-secrets/bitwarden, observability/kube-prometheus-stack |
| `kubernetes/apps/observability/vm-monitoring/ks.yaml` | `vm-monitoring` | 5m | false | — | observability/kube-prometheus-stack |
| `kubernetes/apps/openebs-system/openebs/ks.yaml` | `openebs` | 5m | false | — | kube-system/snapshot-controller |
| `kubernetes/apps/security/authentik/ks.yaml` | `authentik` | 5m | unset | — | database/postgres-cluster, openebs-system/openebs |
| `kubernetes/apps/security/authentik/ks.yaml` | `authentik-references` | 5m | unset | — | — |
| `kubernetes/apps/self-hosted/actual/ks.yaml` | `actual` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/affine/ks.yaml` | `affine` | 5m | false | — | database/dragonfly-cluster, volsync-system/volsync, database/postgres-cluster |
| `kubernetes/apps/self-hosted/afterword/ks.yaml` | `afterword` | 5m | unset | — | database/postgres-cluster |
| `kubernetes/apps/self-hosted/audiobookshelf/ks.yaml` | `audiobookshelf` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/bambu-studio/ks.yaml` | `bambu-studio` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/bentopdf/ks.yaml` | `bentopdf` | 5m | unset | — | — |
| `kubernetes/apps/self-hosted/bookorbit/ks.yaml` | `bookorbit` | 5m | unset | — | volsync-system/volsync, database/postgres-cluster |
| `kubernetes/apps/self-hosted/browserless/ks.yaml` | `browserless` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/calibre-web-automated/ks.yaml` | `calibre-web-automated` | 5m | unset | — | observability/keda, volsync-system/volsync, openebs-system/openebs |
| `kubernetes/apps/self-hosted/calibre/ks.yaml` | `calibre` | 5m | unset | — | observability/keda, volsync-system/volsync, openebs-system/openebs |
| `kubernetes/apps/self-hosted/collabora/ks.yaml` | `collabora` | 5m | unset | — | — |
| `kubernetes/apps/self-hosted/docmost/ks.yaml` | `docmost` | 5m | unset | — | volsync-system/volsync, database/postgres-cluster, database/dragonfly-cluster |
| `kubernetes/apps/self-hosted/drawio/ks.yaml` | `drawio` | 5m | unset | — | — |
| `kubernetes/apps/self-hosted/excalidraw/ks.yaml` | `excalidraw` | 5m | false | — | openebs-system/openebs |
| `kubernetes/apps/self-hosted/firefly-iii/ks.yaml` | `firefly-iii` | 5m | false | — | observability/keda, openebs-system/openebs, database/postgres-cluster, database/dragonfly-cluster, volsync-system/volsync |
| `kubernetes/apps/self-hosted/fleet-status/ks.yaml` | `fleet-status` | 5m | unset | — | security/authentik |
| `kubernetes/apps/self-hosted/forgejo/ks.yaml` | `forgejo` | 10m | unset | — | volsync-system/volsync, database/postgres-cluster |
| `kubernetes/apps/self-hosted/freshrss/ks.yaml` | `freshrss` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/frigate/ks.yaml` | `frigate` | 5m | unset | — | openebs-system/openebs, external-secrets/bitwarden, volsync-system/volsync |
| `kubernetes/apps/self-hosted/gods-eye-view/ks.yaml` | `gods-eye-view` | 5m | unset | — | security/authentik |
| `kubernetes/apps/self-hosted/homebox/ks.yaml` | `homebox` | 5m | false | — | database/postgres-cluster, external-secrets/bitwarden, openebs-system/openebs, volsync-system/volsync |
| `kubernetes/apps/self-hosted/homepage/ks.yaml` | `homepage` | 5m | unset | — | — |
| `kubernetes/apps/self-hosted/immich/ks.yaml` | `immich-init` | 5m | unset | yes | — |
| `kubernetes/apps/self-hosted/immich/ks.yaml` | `postgres-immich` | 5m | unset | yes | database/cnpg-crds, openebs-system/openebs, self-hosted/immich-init |
| `kubernetes/apps/self-hosted/immich/ks.yaml` | `immich-pet-tagger` | 5m | unset | — | self-hosted/immich |
| `kubernetes/apps/self-hosted/immich/ks.yaml` | `immich` | 5m | unset | — | observability/keda, database/dragonfly-cluster, self-hosted/postgres-immich |
| `kubernetes/apps/self-hosted/it-tools/ks.yaml` | `it-tools` | 5m | unset | — | — |
| `kubernetes/apps/self-hosted/jellyfin/ks.yaml` | `jellyfin` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/joplin/ks.yaml` | `joplin` | 5m | unset | — | database/postgres-cluster |
| `kubernetes/apps/self-hosted/karakeep/ks.yaml` | `karakeep` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/kavita/ks.yaml` | `kavita` | 5m | false | — | openebs-system/openebs, volsync-system/volsync, observability/keda |
| `kubernetes/apps/self-hosted/komga/ks.yaml` | `komga` | 5m | false | — | external-secrets/bitwarden, openebs-system/openebs, volsync-system/volsync, observability/keda |
| `kubernetes/apps/self-hosted/linkwarden/ks.yaml` | `linkwarden` | 5m | false | — | volsync-system/volsync, database/postgres-cluster |
| `kubernetes/apps/self-hosted/localai/ks.yaml` | `localai` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/mermaid/ks.yaml` | `mermaid` | 5m | unset | — | — |
| `kubernetes/apps/self-hosted/n8n/ks.yaml` | `n8n` | 5m | unset | — | observability/keda, volsync-system/volsync, openebs-system/openebs, database/postgres-cluster |
| `kubernetes/apps/self-hosted/ntfy/ks.yaml` | `ntfy` | 5m | unset | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/ollama/ks.yaml` | `ollama` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/self-hosted/outline/ks.yaml` | `outline` | 5m | unset | — | observability/keda, volsync-system/volsync, openebs-system/openebs, database/dragonfly-cluster, database/postgres-cluster |
| `kubernetes/apps/self-hosted/paperless/ks.yaml` | `paperless` | 5m | unset | — | observability/keda, volsync-system/volsync, openebs-system/openebs, database/dragonfly-cluster, database/postgres-cluster |
| `kubernetes/apps/self-hosted/penpot/ks.yaml` | `penpot` | 5m | false | — | openebs-system/openebs, volsync-system/volsync, database/postgres-cluster, database/dragonfly-cluster |
| `kubernetes/apps/self-hosted/slektly/ks.yaml` | `postgres-slektly` | 5m | unset | yes | database/cnpg-crds, openebs-system/openebs |
| `kubernetes/apps/self-hosted/slektly/ks.yaml` | `slektly` | 5m | unset | — | self-hosted/postgres-slektly |
| `kubernetes/apps/self-hosted/tandoor/ks.yaml` | `tandoor` | 5m | false | — | volsync-system/volsync, database/postgres-cluster, openebs-system/openebs, external-secrets/bitwarden |
| `kubernetes/apps/self-hosted/turvis/ks-storage-mail.yaml` | `turvis-garage` | 10m | unset | yes | external-secrets/external-secrets, openebs-system/openebs |
| `kubernetes/apps/self-hosted/turvis/ks-storage-mail.yaml` | `turvis-mail` | 5m | unset | — | external-secrets/bitwarden |
| `kubernetes/apps/self-hosted/turvis/ks-storage-mail.yaml` | `turvis-photos-backup` | 5m | unset | — | external-secrets/bitwarden, self-hosted/turvis-garage |
| `kubernetes/apps/self-hosted/turvis/ks.yaml` | `postgres-turvis` | 5m | unset | yes | database/cnpg-crds, openebs-system/openebs |
| `kubernetes/apps/self-hosted/turvis/ks.yaml` | `turvis-keycloak` | 10m | unset | — | self-hosted/postgres-turvis, self-hosted/turvis-mail |
| `kubernetes/apps/self-hosted/turvis/ks.yaml` | `turvis` | 10m | unset | — | self-hosted/postgres-turvis, self-hosted/turvis-keycloak, self-hosted/turvis-garage, self-hosted/turvis-mail |
| `kubernetes/apps/self-hosted/umami/ks.yaml` | `umami` | 5m | unset | — | database/postgres-cluster |
| `kubernetes/apps/self-hosted/vikunja/ks.yaml` | `vikunja` | 5m | unset | — | volsync-system/volsync, database/postgres-cluster |
| `kubernetes/apps/self-hosted/watchstate/ks.yaml` | `watchstate` | 5m | false | — | volsync-system/volsync |
| `kubernetes/apps/tools/edge/ks.yaml` | `tools-edge` | 5m | false | — | kube-system/cilium-gateway |
| `kubernetes/apps/tools/platform/ks.yaml` | `tools-platform` | 5m | false | — | kube-system/cilium-gateway |
| `kubernetes/apps/tools/site/ks.yaml` | `tools-site` | 5m | false | — | flux-system/tools-platform |
| `kubernetes/apps/volsync-system/volsync/ks.yaml` | `volsync` | 5m | false | yes | kube-system/snapshot-controller, openebs-system/openebs |
| `kubernetes/apps/wp-public/platform/ks.yaml` | `wp-public` | 5m | unset | — | kube-system/cilium-gateway |
| `kubernetes/apps/wp-test/platform/ks.yaml` | `wp-test` | 5m | false | — | kube-system/cilium-gateway |
| `kubernetes/apps/wp-test/reaper/ks.yaml` | `wp-test-reaper` | 5m | false | — | flux-system/wp-test |

## Recheck

Parse every YAML document under `kubernetes/apps`, selecting Flux Kustomizations, then compare `timeout`, `wait`, `healthChecks`, `healthCheckExprs`, `dependsOn`, paths and components with rendered resources and provider readiness. Check for dependency cycles and bootstrap impacts. Validate changes with the CI fixture and `flux-local test` and both diffs as described in `CLAUDE.md` and `.github/workflows/flux-local.yaml`.
