# securityContext audit

State of pod and container `securityContext` for every HelmRelease under `kubernetes/apps/`, what blocks
hardening, and the small batch hardened in the same change (issue #1372). Read from the manifests, not from
live pods: a chart or image may add defaults the values do not show.

Columns for the app-template apps: **user** is the pod-level `runAsNonRoot` and `runAsUser` (`unset` means
the image decides, normally root); **seccomp** is `seccompProfile: RuntimeDefault` on the pod or a container;
**caps** is `capabilities.drop: [ALL]`; **rootfs** is `readOnlyRootFilesystem`.

## What was hardened

Four stateless apps, each with a chart that exposes the values and an image that already runs as a
non-root user. No media, database, VPN, NFS or hostPath volume.

| App | Change | Why it is safe |
| --- | --- | --- |
| `self-hosted/it-tools` | `runAsNonRoot: true`, `seccompProfile: RuntimeDefault` | Already ran as uid 1000 on port 8080 with a read-only root; static site, no state. |
| `default/echo` | `seccompProfile: RuntimeDefault` | Already uid 65534, drop ALL, read-only root; no state. |
| `observability/blackbox-exporter` | `seccompProfile: RuntimeDefault` | Already uid 65534, drop ALL, read-only root; stateless prober. |
| `observability/redfish-exporter` | `seccompProfile: RuntimeDefault` | Already uid 65534, drop ALL, read-only root; stateless exporter. |

`RuntimeDefault` only blocks syscalls the container runtime's default profile already blocks, so an app that
runs non-root with no extra capabilities is not expected to notice it.

### How a regression shows, and rollback

- A blocked syscall or a non-root start failure shows as `CrashLoopBackOff` or `Error` on the new pod after the
  HelmRelease upgrade, with the old pod still serving (one replica, `RollingUpdate`). A refused `runAsNonRoot`
  shows as `CreateContainerConfigError` ("container has runAsNonRoot and image will run as root").
- Probes: a failing readiness probe keeps the new pod `0/1`; `it-tools` and `echo` serve HTTP, the exporters
  answer on their metrics port, so `Gatus`, `Prometheus` target `up == 0` or a Flux `HelmRelease` not Ready
  are the next signals.
- Check: `kubectl -n <ns> get pods` and `kubectl -n <ns> logs <pod>`; `flux get hr -n <ns> <app>`.
- Rollback: revert the PR (or the single app's lines) and let Flux reconcile. Removing the added
  `seccompProfile` (and `runAsNonRoot` for `it-tools`) restores the previous spec exactly. For an immediate
  stop while the revert is reviewed: `flux suspend hr -n <ns> <app>`, then `helm rollback <app> -n <ns>`.

## Inventory: app-template apps

Notes come from the values (volumes, sidecars, images); `unverified` rows were not run read-only or as another
user. Charts outside app-template (cert-manager, CNPG, Cilium, Flux, Loki, kube-prometheus-stack, Authentik,
Forgejo, Grafana and the other upstream charts) are listed below the table.

Blocker codes: **root** the image or its entrypoint needs root (chown, s6, nginx on port 80);
**media** touches media or NFS; **db** has a database or init job; **vpn** VPN sidecar;
**hw** device, hostPath or privileged; **unverified** the image's non-root support is not documented here, so
it was not changed; **-** nothing blocks it, left for a later batch.

| App | user | seccomp | caps | rootfs | Blocker / note |
| --- | --- | --- | --- | --- | --- |
| `database/dragonfly` | nonroot 1000 | no | ALL | ro | -: already hardened (seccomp only) |
| `downloads/flaresolverr` | unset | no | no | rw | unverified: headless browser; needs a tested non-root uid and shm |
| `downloads/jellyseerr` | unset | no | ALL | ro | media: Arr stack, config state; seccomp only left |
| `downloads/lidarr` | nonroot 568 | no | ALL | ro | media: NFS media mount |
| `downloads/maintainerr` | nonroot 568 | no | ALL | rw | media: Plex/Arr state; rootfs writable |
| `downloads/plex-courses` | nonroot 568 | no | ALL | ro | media: NFS media mount |
| `downloads/prowlarr` | nonroot 568 | no | ALL | ro | media: Arr stack, indexer state |
| `downloads/qbittorrent` | nonroot 568 | no | ALL | ro | vpn: gluetun sidecar, NFS |
| `downloads/radarr-4k` | nonroot 568 | no | ALL | ro | media: NFS media mount |
| `downloads/radarr` | nonroot 568 | no | ALL | ro | media: NFS media mount |
| `downloads/recyclarr` | nonroot 568 | no | ALL | ro | media: Arr stack config |
| `downloads/sabnzbd` | nonroot 568 | no | ALL | ro | media: NFS downloads |
| `downloads/sonarr-4k` | nonroot 568 | no | ALL | ro | media: NFS media mount |
| `downloads/sonarr` | nonroot 568 | no | ALL | ro | media: NFS media mount |
| `downloads/tautulli` | nonroot 568 | no | ALL | ro | media: Plex stats state |
| `downloads/tdarr` | unset | no | no | rw | media: runs as uid 0 with CHOWN, NFS |
| `downloads/tubearchivist` | unset | no | no | rw | media: NFS, CHOWN init, Elasticsearch |
| `home-automation/esphome` | unset | no | no | rw | unverified: image user not checked; config PVC |
| `home-automation/node-red` | nonroot 1000 | no | no | rw | unverified: flow state and device nodes |
| `immich-direct/photos-direct` | nonroot 1000 | yes | ALL | ro | -: already hardened |
| `kube-system/generic-device-plugin` | uid 0 | yes | ALL | ro | hw: hostPath, root user, device plugin |
| `music-assistant/music-assistant` | nonroot 1000 | no | no | rw | media: NFS; `hostNetwork` for discovery |
| `network/cloudflare-tunnel` | nonroot 1000 | no | ALL | ro | -: seccomp only left (infra, left alone) |
| `network/dnscrypt-proxy` | nonroot 1000 | no | ALL | rw | -: seccomp only left (DNS path, left alone) |
| `network/pihole` | unset | no | ALL | rw | root: needs NET_BIND_SERVICE or root for port 53 |
| `observability/alloy` | nonroot 473 | no | ALL | rw | unverified: log collector, reads node paths |
| `observability/blackbox-exporter` | nonroot 65534 | yes | ALL | ro | done |
| `observability/gatus` | nonroot 1000 | no | ALL | ro | -: seccomp only left (probe uptime state) |
| `observability/redfish-exporter` | nonroot 65534 | yes | ALL | ro | done |
| `self-hosted/actual` | unset | no | no | rw | unverified: image uid and state |
| `self-hosted/affine` | unset | no | no | rw | db: Postgres/Redis, init container |
| `self-hosted/afterword` | nonroot 1001 | no | ALL | ro | -: seccomp only left (own app) |
| `self-hosted/audiobookshelf` | unset | no | no | rw | media: NFS library |
| `self-hosted/bambu-studio` | unset | no | no | rw | root: linuxserver-style image (s6, PUID) |
| `self-hosted/bentopdf` | uid 0 | no | no | rw | root: runs as uid 0 |
| `self-hosted/bookorbit` | nonroot 568 | no | ALL | ro | media: NFS library |
| `self-hosted/browserless` | nonroot | yes | ALL | rw | -: seccomp only left; Chrome sandbox needs testing |
| `self-hosted/calibre` | unset | no | no | rw | root: linuxserver-style image; NFS |
| `self-hosted/calibre-web-automated` | unset | no | no | rw | root: linuxserver-style image; NFS |
| `self-hosted/collabora` | unset | no | no | rw | root: loolwsd needs capabilities (chroot jails) |
| `self-hosted/docmost` | nonroot 1000 | no | ALL | rw | db: Postgres and Redis |
| `self-hosted/drawio` | unset | no | no | rw | unverified: Tomcat image, user not documented as non-root |
| `self-hosted/excalidraw` | unset | no | no | rw | root: nginx on port 80 |
| `self-hosted/firefly-iii` | unset | no | no | rw | db: Postgres; init container |
| `self-hosted/fleet-status` | nonroot 101 | yes | ALL | ro | done earlier (hardened) |
| `self-hosted/freshrss` | uid 0 | no | no | rw | root: uid 0; init container, Redis/DB sidecars |
| `self-hosted/frigate` | unset | yes | ALL | rw | hw: values mention `privileged`; NFS recordings |
| `self-hosted/gods-eye-view` | nonroot 1000 | no | ALL | ro | -: seccomp only left |
| `self-hosted/homebox` | nonroot 1000 | no | ALL | ro | -: seccomp only left (state PVC) |
| `self-hosted/homepage` | unset | no | no | rw | unverified: needs tested uid and writable config |
| `self-hosted/it-tools` | nonroot 1000 | yes | ALL | ro | done |
| `self-hosted/jellyfin` | unset | no | no | rw | media: NFS, GPU |
| `self-hosted/joplin` | nonroot 1001 | no | ALL | rw | db: Postgres |
| `self-hosted/karakeep` | nonroot 1000 | no | ALL | rw | db: Meilisearch and browser sidecars |
| `self-hosted/kavita` | unset | no | no | rw | media: NFS library |
| `self-hosted/komga` | unset | no | no | rw | media: NFS library |
| `self-hosted/linkwarden` | unset | no | no | rw | db: Postgres; init container |
| `self-hosted/localai` | unset | no | no | rw | state: model volume; needs a tested uid |
| `self-hosted/mermaid` | unset | no | no | rw | unverified: image user not documented here |
| `self-hosted/n8n` | uid 1000 | no | no | rw | db: Postgres, init container; seccomp only left |
| `self-hosted/ntfy` | nonroot 1000 | no | ALL | ro | -: seccomp only left (cache/state PVC) |
| `self-hosted/ollama` | nonroot 1000 | no | ALL | ro | state: model volume; needs a tested uid |
| `self-hosted/outline` | unset | no | no | rw | db: Postgres, Redis |
| `self-hosted/paperless` | unset | no | no | rw | media: NFS, Redis, db |
| `self-hosted/penpot` | unset | no | no | rw | db: Postgres, Redis, several components |
| `self-hosted/slektly` | nonroot 101 | yes | ALL | ro | -: hardened |
| `self-hosted/tandoor` | nonroot 1000 | no | ALL | ro | db: Postgres |
| `self-hosted/turvis` | nonroot 1000 | yes | ALL | ro | -: hardened |
| `self-hosted/umami` | nonroot 1001 | no | ALL | rw | db: Postgres init container; seccomp only left |
| `self-hosted/vikunja` | nonroot 1000 | no | ALL | rw | db: state; seccomp only left |
| `self-hosted/watchstate` | nonroot 1000 | no | no | rw | media: Plex/Jellyfin sync state |

## Inventory: upstream charts

These set their context through the chart's own values. None was changed here; each needs its chart's
documented values and a test run, not a blanket setting.

| App | Note |
| --- | --- |
| `cert-manager`, `external-secrets`, `metrics-server`, `reloader`, `snapshot-controller`, `keda`, `volsync`, `flux-operator` | Controllers; the charts ship their own pod context. Check the rendered output before adding values. |
| `cilium`, `openebs`, `node-exporter`, `coredns` | Privileged or hostPath by design (CNI, storage, host metrics, DNS on the node). Not candidates. |
| `cnpg`, `dragonfly` (operator and clusters) | Databases: out of scope here. |
| `loki`, `kube-prometheus-stack`, `grafana`, `authentik`, `forgejo` | Stateful; need per-chart values and a volume ownership check (`fsGroup`) first. |
| `cloudflare-dns`, `pihole-external-dns` | Candidates for a later batch once the chart's values are read. |

## Next batch

`seccompProfile: RuntimeDefault` alone is the cheapest next step for every row above marked `-` or
`seccomp only left`. Do them a few at a time, in the order of the least state first.
