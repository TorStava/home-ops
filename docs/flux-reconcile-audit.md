# Flux Kustomization reconciliation audit

This audit covers the inventory from #1540 with the runner entries updated after #1627. It includes 148 Flux Kustomizations across 124 files under `kubernetes/apps`, including `self-hosted/turvis/ks-storage-mail.yaml`. All 148 set a timeout. Of the 74 that omit `wait`, 13 have explicit health checks. Four use `wait: true` and check all reconciled resources. Two set `wait: false` with explicit health checks. The other 129 have no workload health gate. The parent `cluster-apps` sets each child's reconcile interval to 10m and retry interval to 1m.

All 203 declared dependency references resolve to Kustomizations in the inventory, and the declared graph is acyclic. The readiness each edge provides depends on what the provider checks before it reports Ready.

## Changes for #1373

`cnpg-barman-cloud-crds` and `dragonfly-crds` each apply a single CRD from a pinned Git source and already check that CRD. Their timeout drops from 5m to 2m so Flux reports a stalled apply or health check sooner. The apply paths, checked resources, and dependency graph stay the same. The `cnpg-crds` timeout stays at 5m because its checks wait on resources installed by other reconciliations.

PR #1418 added VolSync and KEDA dependency edges and the VolSync HelmRelease health check. PR #1517 refreshed the initial inventory.

## Provider readiness and ordering gaps

- **Secrets.** Applications such as `affine` apply ExternalSecrets against the Bitwarden store without a dependency path to `bitwarden`. `bitwarden` itself checks a Certificate and a ClusterSecretStore and has no declared edge to either cert-manager or External Secrets. Bootstrap installs cert-manager and seeds `cluster-secrets`. The common component creates the ExternalSecret that refreshes it later. `turvis-garage` depends on `external-secrets`, whose Ready condition covers applying the HelmRelease object. Readiness of the chart, store, and generated Secrets requires further checks. Adding store dependencies would couple application updates to store availability.
- **Monitoring CRDs.** Bootstrap installs the monitoring CRDs from the `kube-prometheus-stack` chart. Standalone consumers such as `cnpg` apply a PrometheusRule with no edge to the monitoring stack. Others such as `scrutiny` have an edge, but `kube-prometheus-stack` reports Ready after apply without checking its HelmRelease. Making that release a health gate would tie consumers to the stack's health even after the CRDs are established.
- **Gateway API CRDs.** Bootstrap installs these CRDs, and `cilium-gateway` orders itself after `gateway-api-crds`. The provider applies a HelmRelease with `wait: false` and no explicit health check. The edge alone gives no chart readiness guarantee for a rebuild where bootstrap did not install the CRDs.
- **Storage and snapshots.** `volsync` depends on `openebs` and `snapshot-controller`. Both providers have `wait: false` with no health check. OpenEBS declares StorageClasses and VolumeSnapshotClasses directly, while the Helm releases provide the provisioner and snapshot controller. The `kube-prometheus-stack` values select OpenEBS storage without a dependency path to it. Adding that path would order the stack behind OpenEBS apply, which includes creating the StorageClasses. VolSync consumers such as `affine` get a transitive ordering edge to OpenEBS. Adding a redundant direct edge would leave the provisioner readiness gap. Gating on controller health would affect the restore and cold-start sequence.
- **Database operators.** `cnpg-crds` renders an empty Kustomize path and checks CRDs supplied elsewhere. The CNPG HelmRelease installs the CNPG CRDs, and `cnpg-barman-cloud-crds` separately supplies the ObjectStore CRD. PostgreSQL consumers such as `postgres-cluster` depend on `cnpg-crds` without an edge that guarantees CNPG or Barman plugin readiness. Dragonfly consumers such as `dragonfly-cluster` transitively depend on `dragonfly-crds`, but `dragonfly` only applies its HelmRelease. Verify the operator and plugin startup and recovery sequence before extending either chain.

### Consumers without a declared provider path

This scan follows local Kustomize resource and component references and checks direct resource kinds, store references, and explicit storage class values in manifests and Helm values. It includes transitive dependency paths. The list identifies candidates for rollout assessment. Chart defaults, generated or patched references, external Git sources, and live readiness need separate verification.

- **External Secrets CRDs (90)** — `cert-manager/cert-manager`, `database/dragonfly-cluster`, `database/pgadmin`, `database/postgres-cluster`, `downloads/bazarr`, `downloads/bazarr-4k`, `downloads/dragonfly-tubearchivist`, `downloads/jellyseerr`, `downloads/lidarr`, `downloads/maintainerr`, `downloads/plex-courses`, `downloads/prowlarr`, `downloads/qbittorrent`, `downloads/radarr`, `downloads/radarr-4k`, `downloads/recyclarr`, `downloads/sabnzbd`, `downloads/sonarr`, `downloads/sonarr-4k`, `downloads/subgen`, `downloads/tautulli`, `downloads/tdarr`, `downloads/tdarr-inform`, `downloads/tubearchivist-elasticsearch`, `downloads/tubearchivist-web`, `downloads/unpackerr`, `external-secrets/bitwarden`, `flux-system/actions-runners-platform`, `flux-system/flux-instance`, `home-automation/esphome`, `home-automation/node-red`, `kube-system/cilium-gateway`, `music-assistant/music-assistant`, `network/cloudflare-dns`, `network/cloudflare-tunnel`, `network/pihole`, `network/pihole-external-dns`, `observability/blackbox-exporter`, `observability/gatus`, `observability/grafana`, `observability/kube-prometheus-stack`, `observability/loki`, `observability/redfish-exporter`, `observability/scrutiny`, `security/authentik`, `self-hosted/actual`, `self-hosted/affine`, `self-hosted/afterword`, `self-hosted/audiobookshelf`, `self-hosted/bambu-studio`, `self-hosted/bookorbit`, `self-hosted/browserless`, `self-hosted/calibre`, `self-hosted/calibre-web-automated`, `self-hosted/collabora`, `self-hosted/docmost`, `self-hosted/firefly-iii`, `self-hosted/fleet-status`, `self-hosted/forgejo`, `self-hosted/freshrss`, `self-hosted/frigate`, `self-hosted/gods-eye-view`, `self-hosted/homebox`, `self-hosted/homepage`, `self-hosted/immich`, `self-hosted/immich-init`, `self-hosted/immich-pet-tagger`, `self-hosted/jellyfin`, `self-hosted/joplin`, `self-hosted/karakeep`, `self-hosted/kavita`, `self-hosted/komga`, `self-hosted/linkwarden`, `self-hosted/localai`, `self-hosted/n8n`, `self-hosted/ntfy`, `self-hosted/ollama`, `self-hosted/outline`, `self-hosted/paperless`, `self-hosted/penpot`, `self-hosted/postgres-immich`, `self-hosted/postgres-slektly`, `self-hosted/postgres-turvis`, `self-hosted/slektly`, `self-hosted/tandoor`, `self-hosted/turvis-keycloak`, `self-hosted/turvis-mail`, `self-hosted/umami`, `self-hosted/vikunja`, `self-hosted/watchstate`
- **Bitwarden store (74)** — `cert-manager/cert-manager`, `database/pgadmin`, `database/postgres-cluster`, `downloads/bazarr`, `downloads/bazarr-4k`, `downloads/jellyseerr`, `downloads/lidarr`, `downloads/maintainerr`, `downloads/plex-courses`, `downloads/prowlarr`, `downloads/qbittorrent`, `downloads/radarr`, `downloads/radarr-4k`, `downloads/recyclarr`, `downloads/sabnzbd`, `downloads/sonarr`, `downloads/sonarr-4k`, `downloads/subgen`, `downloads/tautulli`, `downloads/tdarr`, `downloads/tdarr-inform`, `downloads/tubearchivist-elasticsearch`, `downloads/tubearchivist-web`, `downloads/unpackerr`, `flux-system/flux-instance`, `home-automation/esphome`, `home-automation/node-red`, `music-assistant/music-assistant`, `network/cloudflare-dns`, `network/cloudflare-tunnel`, `network/pihole`, `network/pihole-external-dns`, `observability/gatus`, `observability/grafana`, `observability/loki`, `security/authentik`, `self-hosted/actual`, `self-hosted/affine`, `self-hosted/afterword`, `self-hosted/audiobookshelf`, `self-hosted/bambu-studio`, `self-hosted/bookorbit`, `self-hosted/browserless`, `self-hosted/calibre`, `self-hosted/calibre-web-automated`, `self-hosted/docmost`, `self-hosted/firefly-iii`, `self-hosted/fleet-status`, `self-hosted/forgejo`, `self-hosted/freshrss`, `self-hosted/gods-eye-view`, `self-hosted/homepage`, `self-hosted/immich`, `self-hosted/immich-init`, `self-hosted/immich-pet-tagger`, `self-hosted/jellyfin`, `self-hosted/joplin`, `self-hosted/karakeep`, `self-hosted/kavita`, `self-hosted/linkwarden`, `self-hosted/localai`, `self-hosted/n8n`, `self-hosted/ntfy`, `self-hosted/ollama`, `self-hosted/outline`, `self-hosted/paperless`, `self-hosted/penpot`, `self-hosted/postgres-immich`, `self-hosted/postgres-slektly`, `self-hosted/postgres-turvis`, `self-hosted/slektly`, `self-hosted/umami`, `self-hosted/vikunja`, `self-hosted/watchstate`
- **Monitoring CRDs (7)** — `database/cnpg`, `database/dragonfly-cluster`, `downloads/dragonfly-tubearchivist`, `external-services/truenas`, `network/cloudflare-dns`, `observability/alloy`, `observability/gatus`
- **Gateway API CRDs (18)** — `external-services/garage`, `external-services/home-assistant`, `external-services/nextcloud`, `external-services/plex`, `external-services/truenas`, `external-services/zigbee2mqtt`, `flux-system/flux-instance`, `kube-system/cilium`, `kube-system/headlamp`, `security/authentik`, `security/authentik-references`, `security/trivy-operator`, `self-hosted/afterword`, `self-hosted/calibre-web-automated`, `self-hosted/fleet-status`, `self-hosted/gods-eye-view`, `self-hosted/immich`, `self-hosted/turvis`
- **OpenEBS storage (1)** — `observability/kube-prometheus-stack`

## Inventory

Each row gives the explicit timeout, wait setting, health-check presence, and declared dependencies. `—` means absent. An unset `wait` and `false` both disable all-resource waiting. A dash in the dependency column means the object has no declared ordering edges.

| File | Kustomization | Timeout | wait | healthChecks | dependsOn |
| --- | --- | --- | --- | --- | --- |
| `kubernetes/apps/actions-runners/controller/ks.yaml` | `actions-runners-controller` | 5m | false | — | flux-system/actions-runners-platform |
| `kubernetes/apps/actions-runners/platform/ks.yaml` | `actions-runners-platform` | 5m | false | — | external-secrets/bitwarden |
| `kubernetes/apps/actions-runners/scale-sets/ks.yaml` | `actions-runners-scale-sets` | 5m | false | — | flux-system/actions-runners-platform, flux-system/actions-runners-docker-platform, flux-system/actions-runners-controller, flux-system/flux-operator |
| `kubernetes/apps/actions-runners-docker/platform/ks.yaml` | `actions-runners-docker-platform` | 5m | false | — | external-secrets/bitwarden |
| `kubernetes/apps/actions-runners-docker/runner/ks.yaml` | `actions-runners-docker` | 5m | false | — | flux-system/actions-runners-docker-platform, flux-system/actions-runners-controller |
| `kubernetes/apps/builders/platform/ks.yaml` | `builders` | 5m | unset | — | — |
| `kubernetes/apps/cert-manager/cert-manager/ks.yaml` | `cert-manager` | 5m | unset | yes | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg-barman-cloud-crds` | 2m | unset | yes | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg-crds` | 5m | unset | yes | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg` | 5m | unset | — | — |
| `kubernetes/apps/database/cnpg/ks.yaml` | `cnpg-barman-cloud` | 5m | unset | — | database/cnpg-crds |
| `kubernetes/apps/database/cnpg/ks.yaml` | `postgres-cluster` | 5m | unset | yes | database/cnpg-crds, openebs-system/openebs |
| `kubernetes/apps/database/cnpg/ks.yaml` | `pgadmin` | 5m | unset | — | volsync-system/volsync |
| `kubernetes/apps/database/dragonfly/ks.yaml` | `dragonfly-crds` | 2m | unset | yes | — |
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
| `kubernetes/apps/downloads/unpackerr/ks.yaml` | `unpackerr` | 5m | unset | — | openebs-system/openebs, volsync-system/volsync |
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
| `kubernetes/apps/kube-system/headlamp/ks.yaml` | `headlamp` | 5m | unset | — | — |
| `kubernetes/apps/kube-system/metrics-server/ks.yaml` | `metrics-server` | 5m | false | — | — |
| `kubernetes/apps/kube-system/registry-cache/ks.yaml` | `registry-cache` | 5m | true | — | — |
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
| `kubernetes/apps/observability/goldilocks/ks.yaml` | `goldilocks` | 5m | unset | — | observability/goldilocks-vpa |
| `kubernetes/apps/observability/goldilocks/ks.yaml` | `goldilocks-vpa` | 5m | true | — | kube-system/metrics-server |
| `kubernetes/apps/observability/grafana/ks.yaml` | `grafana` | 5m | unset | — | — |
| `kubernetes/apps/observability/keda/ks.yaml` | `keda` | 5m | unset | yes | — |
| `kubernetes/apps/observability/kube-prometheus-stack/ks.yaml` | `kube-prometheus-stack` | 5m | false | — | external-secrets/bitwarden |
| `kubernetes/apps/observability/loki/ks.yaml` | `loki` | 10m | unset | yes | volsync-system/volsync |
| `kubernetes/apps/observability/redfish-exporter/ks.yaml` | `redfish-exporter` | 15m | false | — | external-secrets/bitwarden, observability/kube-prometheus-stack |
| `kubernetes/apps/observability/scrutiny/ks.yaml` | `scrutiny` | 5m | unset | — | observability/kube-prometheus-stack, volsync-system/volsync |
| `kubernetes/apps/observability/vm-monitoring/ks.yaml` | `vm-monitoring` | 5m | false | — | observability/kube-prometheus-stack |
| `kubernetes/apps/openebs-system/openebs/ks.yaml` | `openebs` | 5m | false | — | kube-system/snapshot-controller |
| `kubernetes/apps/scrutiny-collector/scrutiny-collector/ks.yaml` | `scrutiny-collector` | 5m | unset | — | observability/scrutiny |
| `kubernetes/apps/security/authentik/ks.yaml` | `authentik` | 5m | unset | — | database/postgres-cluster, openebs-system/openebs |
| `kubernetes/apps/security/authentik/ks.yaml` | `authentik-references` | 5m | unset | — | — |
| `kubernetes/apps/security/trivy-operator/ks.yaml` | `trivy-operator` | 10m | unset | — | observability/kube-prometheus-stack |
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
