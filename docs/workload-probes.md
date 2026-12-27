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

The last column is `with/total`: containers that set `probes`, out of the long-running containers of
that release (`-` when there are none).

## Containers still without a probe

Listed when this page was written (Sun 27 Dec 2026); the inventory is the source of truth.

- downloads: bazarr, bazarr-4k, subgen, qbittorrent, tdarr (app, inform, node)
- music-assistant, scrutiny-collector
- observability: goldilocks, scrutiny
- self-hosted: bambu-studio, browserless, changedetection, firefly-iii, freshrss (extra containers),
  frigate, immich (server, pet-tagger), paperless (extra containers)

The reason per app was not recorded when the probes were added. Before adding one, check that the
container has a health endpoint that stays fast under load and that a failed liveness probe is safe
for its data, then add it in a PR of its own.

## Adding a probe

- Prefer `httpGet` on a health path; use `tcpSocket` only when the app has none.
- Give slow starters a `startupProbe` (for example `failureThreshold: 90`, `periodSeconds: 10`) rather
  than a long liveness delay.
- Run the inventory afterwards and check that the count for the release went up.
