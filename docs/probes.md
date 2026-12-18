# Container probes

app-template (5.x) renders a liveness, readiness or startup probe only when the values set
`enabled: true` for it. A container without that has no probe: Kubernetes counts it as Ready as soon as
the process runs, and a hung process is never restarted. #1618 added probes to every long-running
app-template container that has a port, and left out the containers that have none.

## Find the containers without probes

```sh
python3 scripts/securitycontext-inventory.py --no-probes
```

The last column, **probes**, counts the containers outside `job` and `cronjob` controllers that have at
least one enabled probe: `yes` (all of them), `none`, `k/n` (some), `-` (the release has only jobs and
cronjobs) or `chart` (a chart other than app-template, which sets its own probe defaults). It reads the
manifests, not the cluster. Before #1618, 42 releases were `none` or partial; after it, 8 are, all for
containers listed under [Left out](#left-out).

## The probe settings

Every probe added in #1618 uses the same timings, so a slow start does not restart-loop the pod:

| Probe | Period | Timeout | Failures | Effect |
| --- | --- | --- | --- | --- |
| startup | 10 s | 5 s | 30 (5 min), or 90 (15 min) for a slow start | Liveness and readiness wait until it passes once. |
| liveness | 30 s | 5 s | 5 (about 2.5 min) | Restarts the container. |
| readiness | 10 s | 5 s | 3 | Takes the pod out of its Services. |

A slow start is a JVM or Elasticsearch, a database migration (Servarr and Seerr migrate before the health path answers), or a model or index load at start.

The probe type follows what the app offers:

- **HTTP** on a documented health path that needs no sign-in (Servarr `/ping`, Seerr `/api/v1/status`,
  which Gatus also checks), or `/` for a static site.
- **TCP** on the app's port when there is no such path, or the path needs a sign-in or a matching `Host`
  header (Tandoor's `ALLOWED_HOSTS` would answer a kubelet probe with 400).
- **exec** for a sidecar that listens on `127.0.0.1` only, since the kubelet probes the pod address.

A secondary container whose failure should not take the main app off its route gets startup and liveness but no
readiness, so a sidecar problem restarts the sidecar and does not take the app off its route. The Penpot exporter
follows this too: it shares a pod with the frontend and backend, so it has no readiness probe.
bambu-studio `storage` is routed (Service port 8001 and its own HTTPRoute) but is left without readiness on purpose,
so a storage fault does not drop the Studio UI.

Frigate keeps `strategy: RollingUpdate` with `rollingUpdate: { surge: "0%", unavailable: 1 }`, so the old pod stops
before the new one starts and the two never share the SQLite database and recordings. It is not `Recreate`: server-side
apply rejects that type change while the defaulted `rollingUpdate` block is owned by another manager (see redfish-exporter).

## Probes added in #1618

| App | Container | Type | Target | Readiness | Slow start |
| --- | --- | --- | --- | --- | --- |
| `downloads/subgen` | app | TCP | 9000 | yes | yes |
| `downloads/flaresolverr` | app | HTTP | `/health` on 8191 | yes | no |
| `downloads/jellyseerr` | app | HTTP | `/api/v1/status` on 5055 | yes | yes |
| `downloads/lidarr` | app | HTTP | `/ping` on 80 | yes | yes |
| `downloads/prowlarr` | app | HTTP | `/ping` on 80 | yes | yes |
| `downloads/radarr`, `radarr-4k` | app | HTTP | `/ping` on 80 | yes | yes |
| `downloads/sonarr`, `sonarr-4k` | app | HTTP | `/ping` on 80 | yes | yes |
| `downloads/tdarr` | app | TCP | 8265 | yes | yes |
| `downloads/tdarr-inform` | node | TCP | 5004 | yes | no |
| `downloads/tubearchivist` | app | TCP | 8000 | yes | yes |
| `downloads/tubearchivist-elasticsearch` | app | TCP | 9200 (security on, HTTP needs credentials) | yes | yes |
| `home-automation/node-red` | app | TCP | 1880 | yes | no |
| `music-assistant/music-assistant` | music-assistant | TCP | 8095 (host network) | yes | yes |
| `observability/scrutiny` | influxdb | exec | `influx ping` on `127.0.0.1:8086` | no | yes |
| `observability/scrutiny` | metrics | TCP | 9090 | no | no |
| `self-hosted/actual` | main | HTTP | `/health` on 5006 | yes | no |
| `self-hosted/bambu-studio` | main | TCP | 3000 | yes | yes |
| `self-hosted/bambu-studio` | storage | TCP | 8001 | no | no |
| `self-hosted/bentopdf` | app | HTTP | `/` on 8080 | yes | no |
| `self-hosted/browserless` | browserless | TCP | 3000 | yes | no |
| `self-hosted/changedetection` | browserless-proxy | exec | Python connect to `127.0.0.1:3001` | no | no |
| `self-hosted/drawio` | app | TCP | 8080 | yes | yes |
| `self-hosted/excalidraw` | app | HTTP | `/` on 80 | yes | no |
| `self-hosted/firefly-iii` | app | TCP | 8080 | yes | yes |
| `self-hosted/freshrss` | main | TCP | 8080 | yes | no |
| `self-hosted/freshrss` | fivefilters, mkfd | TCP | 80, 5000 | yes | no |
| `self-hosted/frigate` | app | HTTP | `/api/version` on 5000 (the image's own health check) | yes | yes |
| `self-hosted/immich-pet-tagger` | app | TCP | 8000 | yes | yes |
| `self-hosted/it-tools` | app | HTTP | `/` on 8080 | yes | no |
| `self-hosted/karakeep` | karakeep | HTTP | `/api/health` on 3000 | yes | yes |
| `self-hosted/karakeep` | chrome | TCP | 9222 | yes | no |
| `self-hosted/karakeep` | meilisearch | HTTP | `/health` on 7700 | yes | yes |
| `self-hosted/kavita` | app | HTTP | `/api/health` on 5000 | yes | yes |
| `self-hosted/komga` | app | TCP | 8080 | yes | yes |
| `self-hosted/mermaid` | app | HTTP | `/` on 8080 | yes | no |
| `self-hosted/paperless` | gotenberg | HTTP | `/health` on 3000 | no | yes |
| `self-hosted/paperless` | tika | TCP | 9998 | no | yes |
| `self-hosted/penpot` | frontend, backend, exporter | TCP | 8080, 6060, 6061 | frontend and backend | backend and exporter |
| `self-hosted/tandoor` | main | TCP | 8888 | yes | yes |

## Left out

These containers have no port to probe, so the inventory still lists their release:

| App | Container | Why |
| --- | --- | --- |
| `downloads/bazarr`, `bazarr-4k` | subcleaner | git-sync without `--http-bind`; it only pulls a repository once a day. |
| `downloads/qbittorrent` | vuetorrent | Same: git-sync, no port. |
| `downloads/tdarr-node` | node | Worker that connects out to the Tdarr server; no port. |
| `observability/goldilocks` | controller | Controller without a port. |
| `scrutiny-collector/scrutiny-collector` | app | Shell loop that runs a collection every 15 minutes. |
| `self-hosted/firefly-iii` | cronjob | `crond` sidecar, no port. |
| `self-hosted/turvis` | scheduler | Worker without a port. |

Jobs and cronjobs (`plex-courses`, `photos-direct-ddns`, `turvis-photos-backup`) are out of scope.

## After a change

A new or changed probe rolls the pod. Check that it becomes Ready, and that nothing restarts afterwards:

```sh
kubectl get pods -A -o wide | grep -v -E 'Running|Completed'
flux get hr -A --status-selector ready=false   # must be empty
kubectl -n <namespace> describe pod <pod> | grep -A3 -E 'Liveness|Readiness|Startup|Unhealthy'
```

A rejected HelmRelease upgrade leaves the old pod running and Ready, so only the `flux get hr` line shows it.
A probe that fails shows as `Unhealthy` events. A wrong liveness probe restarts the container about
every 2.5 minutes after start; fix the probe (or set `enabled: false` on it) rather than raising the
thresholds further.
