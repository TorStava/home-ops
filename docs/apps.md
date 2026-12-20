# App inventory

Generated from app manifests; run `python3 scripts/gen-app-inventory.py` after changes (requires PyYAML). CI checks freshness with `--check`.

One row per app directory, including infrastructure. Images are explicit HelmRelease values (names only); chart defaults and non-Helm workloads are not resolved. Gateways are declared internal/external/direct parent references. VolSync indicates the component declared in the Flux Kustomization; Gatus indicates the gatus component there or a ConfigMap labelled `gatus.io/enabled` in the app folder. Neither is live status. Dependencies are Flux Kustomization names, qualified by namespace; they include infrastructure and app data stores. A dash means none found in these sources, not necessarily absent from the cluster. See [backups](backups.md) and [storage inventory](storage-inventory.md) for storage and backup details.

| App | Namespace | Image | Route gateway | VolSync | Gatus | Depends on |
| --- | --- | --- | --- | --- | --- | --- |
| controller | actions-runners | — | — | no | no | flux-system/actions-runners-platform |
| platform | actions-runners | — | — | no | no | external-secrets/bitwarden |
| scale-sets | actions-runners | actions-runner | — | no | no | flux-system/actions-runners-controller, flux-system/actions-runners-docker-platform, flux-system/actions-runners-platform, flux-system/flux-operator, openebs-system/openebs |
| platform | actions-runners-docker | — | — | no | no | external-secrets/bitwarden, flux-system/builders |
| platform | builders | — | — | no | no | — |
| cert-manager | cert-manager | — | — | no | no | — |
| cnpg | database | pgadmin4, plugin-barman-cloud | internal | yes | yes | database/cnpg-crds, openebs-system/openebs, volsync-system/volsync |
| dragonfly | database | operator | — | no | no | database/dragonfly, database/dragonfly-crds |
| echo | default | http-https-echo | external | no | yes | — |
| bazarr | downloads | bazarr, git-sync, subgen | internal | yes | yes | openebs-system/openebs, volsync-system/volsync |
| flaresolverr | downloads | flaresolverr | — | no | no | — |
| jellyseerr | downloads | seerr | external | yes | yes | openebs-system/openebs, volsync-system/volsync |
| lidarr | downloads | lidarr | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| maintainerr | downloads | maintainerr | internal | yes | yes | openebs-system/openebs, volsync-system/volsync |
| plex-courses | downloads | python | — | no | no | — |
| prowlarr | downloads | prowlarr | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| qbittorrent | downloads | git-sync, gluetun, go-socks5-proxy, qbittorrent | internal | yes | yes | kube-system/generic-device-plugin, observability/keda, volsync-system/volsync |
| radarr | downloads | radarr | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| radarr-4k | downloads | radarr | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| recyclarr | downloads | recyclarr | — | yes | no | volsync-system/volsync |
| sabnzbd | downloads | sabnzbd | internal | yes | yes | observability/keda, volsync-system/volsync |
| sonarr | downloads | sonarr | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| sonarr-4k | downloads | sonarr | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| tautulli | downloads | tautulli | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| tdarr | downloads | tdarr | internal | yes | yes | downloads/tdarr, openebs-system/openebs, volsync-system/volsync |
| tubearchivist | downloads | elasticsearch, tubearchivist | internal | yes | yes | database/dragonfly, database/dragonfly-cluster, downloads/tubearchivist-elasticsearch, observability/keda, openebs-system/openebs, volsync-system/volsync |
| unpackerr | downloads | unpackerr | internal | yes | yes | openebs-system/openebs, volsync-system/volsync |
| bitwarden | external-secrets | — | — | no | no | — |
| external-secrets | external-secrets | — | — | no | no | — |
| garage | external-services | — | internal | no | yes | — |
| home-assistant | external-services | — | internal | no | yes | — |
| nextcloud | external-services | — | external | no | yes | — |
| plex | external-services | — | external | no | yes | — |
| truenas | external-services | — | internal | no | yes | — |
| zigbee2mqtt | external-services | — | internal | no | yes | — |
| flux-instance | flux-system | — | external | no | no | flux-system/flux-operator |
| flux-operator | flux-system | — | — | no | no | — |
| esphome | home-automation | esphome | internal | yes | yes | volsync-system/volsync |
| node-red | home-automation | node-red | internal | yes | yes | volsync-system/volsync |
| photos-direct | immich-direct | curl | direct | no | yes | kube-system/cilium-gateway, network/cloudflare-dns, self-hosted/immich |
| cilium | kube-system | — | external, internal | no | yes | cert-manager/cert-manager, kube-system/gateway-api-crds |
| coredns | kube-system | coredns | — | no | no | — |
| etcd-backup | kube-system | — | — | no | no | — |
| gateway-api-crds | kube-system | — | — | no | no | — |
| generic-device-plugin | kube-system | generic-device-plugin | — | no | no | — |
| headlamp | kube-system | headlamp | internal | no | yes | — |
| metrics-server | kube-system | — | — | no | no | — |
| registry-cache | kube-system | — | — | no | no | — |
| reloader | kube-system | — | — | no | no | — |
| snapshot-controller | kube-system | — | — | no | no | — |
| music-assistant | music-assistant | server | internal | yes | no | volsync-system/volsync |
| cloudflare-dns | network | — | — | no | no | — |
| cloudflare-tunnel | network | cloudflared | — | no | no | — |
| dnscrypt-proxy | network | dnscrypt-proxy | — | no | no | — |
| pihole | network | pihole, pihole-exporter | internal | no | yes | openebs-system/openebs |
| pihole-external-dns | network | — | — | no | no | network/pihole |
| node-exporter | node-exporter | — | — | no | no | — |
| alloy | observability | alloy | — | no | no | observability/loki |
| blackbox-exporter | observability | blackbox-exporter | — | no | no | observability/kube-prometheus-stack |
| gatus | observability | gatus, k8s-sidecar | external | no | no | openebs-system/openebs, volsync-system/volsync |
| goldilocks | observability | goldilocks, vpa-recommender | internal | no | yes | kube-system/metrics-server, observability/goldilocks-vpa |
| grafana | observability | k8s-sidecar | internal | no | yes | — |
| keda | observability | — | — | no | no | — |
| kube-prometheus-stack | observability | prompp | internal | no | yes | external-secrets/bitwarden |
| loki | observability | — | — | no | no | volsync-system/volsync |
| redfish-exporter | observability | — | — | no | no | external-secrets/bitwarden, observability/kube-prometheus-stack |
| scrutiny | observability | influxdb, python, scrutiny | internal | yes | yes | observability/kube-prometheus-stack, volsync-system/volsync |
| vm-monitoring | observability | — | — | no | no | observability/kube-prometheus-stack |
| openebs | openebs-system | — | — | no | no | kube-system/snapshot-controller |
| zot | runner-cache | — | — | no | no | — |
| scrutiny-collector | scrutiny-collector | scrutiny | — | no | no | observability/scrutiny |
| authentik | security | postgres-init | external | no | yes | database/postgres-cluster, openebs-system/openebs |
| trivy-operator | security | trivy, trivy-operator | internal | no | yes | observability/kube-prometheus-stack, openebs-system/openebs, security/trivy-operator-scratch |
| actual | self-hosted | actual-server | internal | yes | yes | volsync-system/volsync |
| affine | self-hosted | affine, postgres-init | internal | yes | yes | database/dragonfly-cluster, database/postgres-cluster, volsync-system/volsync |
| afterword | self-hosted | afterword, curl, postgres-init | external | no | yes | database/postgres-cluster |
| audiobookshelf | self-hosted | audiobookshelf | internal | yes | yes | volsync-system/volsync |
| bambu-studio | self-hosted | bambustudio, gossa | internal | yes | yes | volsync-system/volsync |
| bentopdf | self-hosted | bentopdf-simple | internal | no | yes | — |
| bookorbit | self-hosted | bookorbit, postgres-init | internal | yes | yes | database/postgres-cluster, volsync-system/volsync |
| browserless | self-hosted | chromium | — | yes | no | volsync-system/volsync |
| calibre | self-hosted | calibre | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| calibre-web-automated | self-hosted | calibre-web-automated | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| changedetection | self-hosted | — | internal | yes | yes | self-hosted/browserless, self-hosted/ntfy, volsync-system/volsync |
| collabora | self-hosted | code | external | no | yes | — |
| docmost | self-hosted | docmost, postgres-init | internal | yes | yes | database/dragonfly-cluster, database/postgres-cluster, volsync-system/volsync |
| drawio | self-hosted | drawio | internal | no | yes | — |
| excalidraw | self-hosted | excalidraw | internal | no | yes | openebs-system/openebs |
| firefly-iii | self-hosted | alpine, core, postgres-init | internal | yes | yes | database/dragonfly-cluster, database/postgres-cluster, observability/keda, openebs-system/openebs, volsync-system/volsync |
| fleet-status | self-hosted | nginx-unprivileged | external, internal | no | yes | security/authentik |
| forgejo | self-hosted | — | internal | yes | yes | database/postgres-cluster, volsync-system/volsync |
| freshrss | self-hosted | fivefilters-full-text-rss, freshrss, mkfd, postgres-init | internal | yes | yes | volsync-system/volsync |
| frigate | self-hosted | frigate | internal | yes | yes | external-secrets/bitwarden, openebs-system/openebs, volsync-system/volsync |
| gods-eye-view | self-hosted | caddy, gods-eye-view | external | no | yes | security/authentik |
| grocy | self-hosted | grocy | — | yes | yes | external-secrets/bitwarden, openebs-system/openebs, volsync-system/volsync |
| healthchecks | self-hosted | healthchecks | internal | yes | yes | external-secrets/bitwarden, volsync-system/volsync |
| homebox | self-hosted | homebox, postgres-init | internal | yes | yes | database/postgres-cluster, external-secrets/bitwarden, openebs-system/openebs, volsync-system/volsync |
| homepage | self-hosted | homepage | internal | no | yes | — |
| immich | self-hosted | immich-pet-tagger | external, internal | no | yes | database/cnpg-crds, database/dragonfly-cluster, observability/keda, openebs-system/openebs, self-hosted/immich, self-hosted/immich-init, self-hosted/postgres-immich |
| it-tools | self-hosted | it-tools | internal | no | yes | — |
| jellyfin | self-hosted | jellyfin | internal | yes | yes | volsync-system/volsync |
| joplin | self-hosted | postgres-init, server | internal | no | yes | database/postgres-cluster |
| karakeep | self-hosted | karakeep, karakeep-chrome, meilisearch | internal | yes | yes | volsync-system/volsync |
| kavita | self-hosted | kavita | internal | yes | yes | observability/keda, openebs-system/openebs, volsync-system/volsync |
| komga | self-hosted | komga | internal | yes | yes | external-secrets/bitwarden, observability/keda, openebs-system/openebs, volsync-system/volsync |
| linkwarden | self-hosted | linkwarden, postgres-init | internal | yes | yes | database/postgres-cluster, volsync-system/volsync |
| localai | self-hosted | localai | internal | yes | yes | volsync-system/volsync |
| mermaid | self-hosted | mermaid-live-editor | internal | no | yes | — |
| n8n | self-hosted | n8n, postgres-init | internal | yes | yes | database/postgres-cluster, observability/keda, openebs-system/openebs, volsync-system/volsync |
| ntfy | self-hosted | ntfy | internal | yes | yes | volsync-system/volsync |
| ollama | self-hosted | ollama | internal | yes | yes | volsync-system/volsync |
| outline | self-hosted | outline, postgres-init | external | yes | yes | database/dragonfly-cluster, database/postgres-cluster, observability/keda, openebs-system/openebs, volsync-system/volsync |
| paperless | self-hosted | gotenberg, paperless-ngx, postgres-init, tika | internal | yes | yes | database/dragonfly-cluster, database/postgres-cluster, observability/keda, openebs-system/openebs, volsync-system/volsync |
| penpot | self-hosted | backend, exporter, frontend, postgres-init | internal | yes | yes | database/dragonfly-cluster, database/postgres-cluster, openebs-system/openebs, volsync-system/volsync |
| slektly | self-hosted | slektly, slektly-api | external | no | yes | database/cnpg-crds, openebs-system/openebs, self-hosted/postgres-slektly |
| tandoor | self-hosted | postgres-init, recipes | internal | yes | yes | database/postgres-cluster, external-secrets/bitwarden, openebs-system/openebs, volsync-system/volsync |
| turvis | self-hosted | curl, garage, rclone, turvis-keycloak, turvis-scheduler, turvis-web | external, internal | no | yes | database/cnpg-crds, openebs-system/openebs, self-hosted/postgres-turvis, self-hosted/turvis-garage, self-hosted/turvis-keycloak, self-hosted/turvis-mail |
| umami | self-hosted | postgres-init, umami | external | no | yes | database/postgres-cluster |
| vikunja | self-hosted | postgres-init, vikunja | internal | yes | yes | database/postgres-cluster, volsync-system/volsync |
| wallos | self-hosted | wallos | internal | yes | yes | openebs-system/openebs, volsync-system/volsync |
| watchstate | self-hosted | watchstate | internal | yes | yes | volsync-system/volsync |
| edge | tools | — | — | no | no | kube-system/cilium-gateway |
| platform | tools | — | — | no | no | kube-system/cilium-gateway |
| site | tools | nginx-unprivileged | external | no | yes | flux-system/tools-platform |
| tekstrens | tools | tekstrens | external | no | yes | flux-system/tools-platform |
| volsync | volsync-system | — | — | no | no | kube-system/snapshot-controller, openebs-system/openebs |
| platform | wp-public | — | — | no | no | kube-system/cilium-gateway |
| platform | wp-test | — | — | no | no | kube-system/cilium-gateway |
| reaper | wp-test | — | — | no | no | flux-system/wp-test |

## Gatus coverage

Apps with a route on the internal, external or direct gateway and no Gatus check. Each has its reason in `scripts/gatus-coverage.exceptions`; an app without one needs a check (see [Gatus checks](gatus.md)). `python3 scripts/gen-app-inventory.py --gaps` prints this list.

| App | Namespace | Route gateway | Why no check |
| --- | --- | --- | --- |
| flux-instance | flux-system | external | The route matches only the `/hook/` path prefix. The Gatus app's own `flux-webhook` check requests `/`, which the route does not match (the gateway answers `404`), so it proves the gateway and host, not the receiver. The receiver answers only a signed POST to its token path. |
| music-assistant | music-assistant | internal | The internal gateway returns `503` for the host-network backend, so a check would be red on merge. Add `gatus/internal` with the route fix (#1639). |
| gatus | observability | external | Gatus cannot report its own outage; the kube-prometheus-stack default `TargetDown` rule covers its metrics scrape. |
