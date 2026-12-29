# Workload probes

Readiness, liveness and startup probes on app-template workloads. A container without a readiness probe
receives traffic as soon as it starts; without a liveness probe a hung process is never restarted.

## What is covered

Probes are set on long-running containers (not cronjobs or jobs): an HTTP health path where the app has
one, a TCP port otherwise, and a startup probe where start is slow so liveness does not kill a container
that is still starting. Check the current state with the inventory:

```sh
python3 scripts/securitycontext-inventory.py
```

The last column is `with/total`: containers with at least one enabled probe, out of the long-running containers of
that release (`-` when there are none).

## Containers still without a probe

26 long-running containers have no enabled probe (the inventory is the source of truth; a container whose
probes are all `enabled: false` counts as unprobed). Reasons:

- **Sidecars, no port to probe:** the git-sync containers (bazarr and bazarr-4k `subcleaner`, qbittorrent
  `vuetorrent`), the scrutiny hub `metrics` container, and the firefly-iii `cronjob` container (a `crond` loop).
  The bazarr and qbittorrent main containers are covered by their own probes.
- **Would unready the whole pod:** paperless `gotenberg` and `tika` share the pod with the main app; a
  failed readiness probe on either would take paperless off its route.
- **Health endpoint on loopback only:** turvis `scheduler` (its probes are all disabled in the manifest).
- **Each needs its own look (stateful, GPU or unclear port; the per-app reason was not assessed):**
  immich `main`, frigate, tdarr `app`, `inform` and `node`, bambu-studio `main` and
  `storage`, subgen, changedetection `browserless-proxy`, scrutiny `influxdb`, scrutiny
  collector, goldilocks.
- **Not yet assessed (they declare a Service port, so #1618's rule says to probe them):** firefly-iii `app`,
  browserless (Service 80, container 3000), freshrss `fivefilters` (80) and `mkfd` (5000), immich `pet-tagger` (8000), music-assistant (8095). No probe has been tried.

Before adding one, check that the container has a health endpoint that stays fast under load and that a
failed liveness probe is safe for its data, then add it in a PR of its own.

## Containers with a probe subset

- **penpot `exporter`:** liveness and startup probes only, no readiness probe. It shares a pod with the
  frontend, so a failed readiness probe would take the Penpot UI off its route; liveness restarts it instead.

- **pihole `exporter`:** liveness probe only, no readiness probe. It shares a pod with DNS, so
  waiting on its first readiness probe would delay DNS readiness at start. A crash or liveness
  restart still marks the pod NotReady, because kubelet treats a container that is not running as
  not ready; fully isolating it needs its own controller.

- **jellyseerr:** probes use `/api/v1/settings/public`, not `/api/v1/status`: the status call checks GitHub for a
  new version, so a WAN or GitHub outage would make the pod unready and then restart it.

## Startup window and release timeout

The startup window is `failureThreshold` x `periodSeconds`. It must stay below the release's timeout
(`spec.timeout`, or `spec.install.timeout` and `spec.upgrade.timeout` when set; Helm's default is 5m). A release that is still not Ready
when the timeout ends fails, and with `upgrade.remediation.strategy: rollback` Helm puts the old image back,
possibly onto a database the new version already migrated. Set `spec.timeout` when you add a long startup probe.

Containers with a startup probe (written by hand, with no generator: re-check it whenever you change a window or a timeout):

| App | Container | Startup window | Release timeout | Window below timeout |
| --- | --- | --- | --- | --- |
| `database/cnpg/pgadmin` | `main` | 1m40s | 5m (default) | yes |
| `downloads/flaresolverr` | `app` | 5m | 10m | yes |
| `downloads/jellyseerr` | `app` | 5m | 10m | yes |
| `downloads/lidarr` | `app` | 5m | 15m | yes |
| `downloads/maintainerr` | `app` | 2m30s | 5m (default) | yes |
| `downloads/prowlarr` | `app` | 5m | 10m | yes |
| `downloads/qbittorrent` | `app` | 5m | 10m | yes |
| `downloads/radarr-4k` | `app` | 5m | 10m | yes |
| `downloads/radarr` | `app` | 5m | 10m | yes |
| `downloads/recyclarr` | `app` | 5m | 10m | yes |
| `downloads/sonarr-4k` | `app` | 5m | 10m | yes |
| `downloads/sonarr` | `app` | 5m | 10m | yes |
| `downloads/tubearchivist` | `app` | 10m | 15m | yes |
| `downloads/tubearchivist/elasticsearch` | `app` | 10m | 20m | yes |
| `home-automation/esphome` | `app` | 1m | 15m | yes |
| `home-automation/node-red` | `app` | 5m | 10m | yes |
| `network/pihole` | `pihole` | 30s | 5m (default) | yes |
| `self-hosted/actual` | `main` | 5m | 15m | yes |
| `self-hosted/affine` | `app` | 2m30s | 15m | yes |
| `self-hosted/afterword` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/audiobookshelf` | `main` | 1m | 5m (default) | yes |
| `self-hosted/bookorbit` | `app` | 5m | 10m | yes |
| `self-hosted/changedetection` | `app` | 2m | 5m (default) | yes |
| `self-hosted/collabora` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/docmost` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/drawio` | `app` | 5m | 10m | yes |
| `self-hosted/freshrss` | `main` | 5m | 15m | yes |
| `self-hosted/gods-eye-view` | `app` | 1m | 5m (default) | yes |
| `self-hosted/grocy` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/healthchecks` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/homebox` | `app` | 30s | 5m (default) | yes |
| `self-hosted/jellyfin` | `app` | 1m | 15m | yes |
| `self-hosted/joplin` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/karakeep` | `karakeep` | 5m | 15m | yes |
| `self-hosted/karakeep` | `app` | 5m | 15m | yes |
| `self-hosted/localai` | `app` | 15m | 25m | yes |
| `self-hosted/n8n` | `app` | 2m30s | 15m | yes |
| `self-hosted/outline` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/paperless` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/penpot` | `backend` | 10m | 15m | yes |
| `self-hosted/penpot` | `exporter` | 5m | 15m | yes |
| `self-hosted/slektly` | `app` | 1m | 5m (default) | yes |
| `self-hosted/tandoor` | `main` | 10m | 15m | yes |
| `self-hosted/turvis` | `app` | 5m | 10m | yes |
| `self-hosted/turvis/garage` | `app` | 2m | 5m (default) | yes |
| `self-hosted/turvis/keycloak` | `app` | 5m | 15m | yes |
| `self-hosted/umami` | `app` | 2m30s | 5m (default) | yes |
| `self-hosted/vikunja` | `app` | 2m30s | 10m | yes |
| `self-hosted/wallos` | `app` | 2m | 5m (default) | yes |


## Adding a probe

- Prefer `httpGet` on a health path; use `tcpSocket` only when the app has none.
- Give slow starters a `startupProbe` (for example `failureThreshold: 90`, `periodSeconds: 10`) rather
  than a long liveness delay.
- Keep the startup window below the release's `spec.timeout` (see above).
- Run the inventory afterwards and check that the count for the release went up.
