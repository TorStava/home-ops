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

26 long-running containers have no enabled probe (the inventory is the source of truth; a container whose
probes are all `enabled: false` counts as unprobed). Reasons:

- **Sidecars, no port to probe:** the git-sync containers (bazarr and bazarr-4k `subcleaner`, qbittorrent
  `vuetorrent`), the scrutiny hub `metrics` container, and the firefly-iii `cronjob` container (a `crond` loop).
  The bazarr and qbittorrent main containers are covered by their own probes.
- **Would unready the whole pod:** paperless `gotenberg` and `tika` share the pod with the main app; a
  failed readiness probe on either would take paperless off its route.
- **Health endpoint on loopback only:** turvis `scheduler` (its probes are all disabled in the manifest).
- **Each needs its own look (stateful, GPU or unclear port; the per-app reason was not assessed):**
  immich `main` and `pet-tagger`, frigate, tdarr `app`, `inform` and `node`, bambu-studio `main` and
  `storage`, subgen, browserless, changedetection `browserless-proxy`, scrutiny `influxdb`, scrutiny
  collector, goldilocks, music-assistant, freshrss `fivefilters` and `mkfd`.
- **Not yet assessed:** firefly-iii `app` (it serves HTTP on its Service port, no probe has been tried).

Before adding one, check that the container has a health endpoint that stays fast under load and that a
failed liveness probe is safe for its data, then add it in a PR of its own.

## Adding a probe

- Prefer `httpGet` on a health path; use `tcpSocket` only when the app has none.
- Give slow starters a `startupProbe` (for example `failureThreshold: 90`, `periodSeconds: 10`) rather
  than a long liveness delay.
- Run the inventory afterwards and check that the count for the release went up.
