# Radarr import guard

Fake releases (20 to 30 minutes of stills labelled as a full film) must not stay in the library. The import guard
catches them after the grab, and a read-only sweep (below) re-checks the library daily. Prevention (minimum custom-format score, size limits) is Recyclarr's job and is
not covered here.

| Layer | What | Where |
| --- | --- | --- |
| On import | A Radarr Custom Script connection runs `radarr-guard.sh` after every import and upgrade. | [radarr-guard.sh](../../kubernetes/apps/downloads/radarr/app/radarr-guard.sh), mounted from the `radarr-guard` ConfigMap at `/scripts` |

A CronJob `radarr-guard-connection` (hourly) creates the "Radarr Guard" connection in Radarr and repairs its
triggers and script path, because Radarr keeps connections in its database, not in Git.

## What the guard does

For each imported file it runs `ffprobe` (container duration; Radarr's own `mediaInfo.runTime` is often empty
for x265 files, so it is not used) and compares with the movie's runtime in Radarr.

- Expected runtime under 20 minutes or unknown: keep.
- Duration under 70% of the expected runtime: a fake.
- A fake is deleted (`DELETE /api/v3/moviefile/{id}`), its release is blocklisted and a new search starts
  (`POST /api/v3/history/failed/{id}` on the grab record, which with `autoRedownloadFailed` grabs the next
  release). This only yields a replacement when three Radarr settings allow it, so the guard reads them
  before every delete (`GET /api/v3/config/mediamanagement` and `/config/downloadclient`): Media
  Management "Unmonitor Deleted Movies" must be off (otherwise Radarr unmonitors the movie when the file is
  deleted through the API and never searches it) and Download Clients "Redownload Failed" and "Redownload
  Failed from Interactive Search" must be on.
  If any is wrong, or unreadable, the guard deletes nothing and sends an alert naming the setting.
- At most 3 automatic deletes per movie (counter in `/config/radarr-guard/movie-<id>.count`). On the fourth
  fake the file is kept and only an alert is sent. The counter is written and read back before the delete:
  if it cannot be raised, or `GUARD_MAX_DELETES` is not a number, nothing is deleted and an alert is sent.
- The hourly connection job exits 0 with "Radarr unreachable, skipping" when Radarr gives no HTTP answer
  (scaled to 0, restarting); a real API error still fails the Job.
- Fail-safe: if `ffprobe` fails or times out (60 s), the file is missing, the API key is missing or no grab
  record matches the event's download id (an empty id counts as no match), nothing is changed. The script only logs (and, for a missing grab record, alerts).
- Every action sends one ntfy message to topic `downloads` on the in-cluster ntfy. The API key and the ntfy
  token are never printed or logged.

Logs: `kubectl -n downloads exec deploy/radarr -- tail /config/radarr-guard/guard.log` (Radarr's own log shows a script's output only at Debug level, so `guard.log` is the record).

## Dry run first

`RADARR_GUARD_DRYRUN` is `"1"` in the [HelmRelease](../../kubernetes/apps/downloads/radarr/app/helmrelease.yaml).
Anything but `0` is a dry run: the script probes the file, reads the API and sends ntfy messages marked
"(dry run)", but deletes and blocklists nothing and does not count.

0. Before anything else, set Settings, Media Management, "Unmonitor Deleted Movies" to off and Settings,
   Download Clients, "Redownload Failed" and "Redownload Failed from Interactive Search" to on. A dry-run message that says "Would NOT delete" names the
   setting that is still wrong.
1. After the merge, check the connection exists (Radarr, Settings, Connect, "Radarr Guard", triggers On File
   Import and On File Upgrade). Run it now with
   `kubectl -n downloads create job --from=cronjob/radarr-guard-connection guard-connection-now`.
2. Wait for a real import. `guard.log` has one line per import: file minutes, expected minutes, verdict.
3. Optional: the pinned image is known to have `ffprobe`, `curl`, `jq` and `timeout`; to recheck after an image bump:
   `kubectl -n downloads exec deploy/radarr -- sh -c 'command -v curl jq timeout; ls /app/bin/ffprobe'`.
4. To go live, change `RADARR_GUARD_DRYRUN` to `"0"` in the HelmRelease and merge. Reloader restarts Radarr.

## Undo

- Stop deleting: set `RADARR_GUARD_DRYRUN` back to `"1"` (or remove the variable; the default is dry run).
- Remove the guard: delete the connection in Radarr (Settings, Connect) and remove `cronjob-guard-connection.yaml`
  from the kustomization in the same PR, or the Job recreates it within the hour.
- A wrongly deleted release: Radarr, Activity, Blocklist, remove the entry, then search the movie again.
- Reset the retry counter for a movie: `kubectl -n downloads exec deploy/radarr -- rm /config/radarr-guard/movie-<id>.count`.

## Before the first merge

The `radarr-guard` ExternalSecret ([externalsecret-guard.yaml](../../kubernetes/apps/downloads/radarr/app/externalsecret-guard.yaml))
reads one field from the secret store (see that manifest for the field): it must hold a token of an ntfy account with write access to topic `downloads`. Until it exists the Radarr pod still
starts (the Secret is optional) but ntfy messages fail with an `ntfy send failed` log line (a 401/403 from ntfy counts as a failure).

## Runtime sweep (CronJobs)

The guard only sees imports while it runs. A read-only sweep re-checks the library with the same 70% rule and
reports; it never deletes or changes anything. It is the pinned `bin/radarr-runtime-check` from machine-scripts
(its header docstring is the contract: env, JSON, exit codes).

| CronJob | When (Europe/Oslo) | Scope |
| --- | --- | --- |
| `radarr-sweep` | daily 03:30 | movies imported in the last 2 days, Radarr and Radarr 4K |
| `radarr-sweep-full` | Sundays 04:30 | every movie, Radarr and Radarr 4K |

Both live in [cronjob-sweep.yaml](../../kubernetes/apps/downloads/radarr/app/cronjob-sweep.yaml), run
`python3 /scripts/radarr-runtime-check --json --4k` (plus `--full`), `concurrencyPolicy: Forbid`, and a deadline
(30 min daily, 4 h weekly). The media share is mounted read-only at `/mnt/data`, the same path as in the Radarr pods,
so no `RADARR_PATH_MAP` is set; the first run proves it (see below).

- Image: `docker.io/library/python` (alpine, the pin `plex-courses` uses) for python3 >= 3.11. Radarr's image has no
  python. `ffprobe` comes from a Kubernetes image volume of `mwader/static-ffmpeg` (same reference as `plex-courses`,
  bumped by hand, not by Renovate), so no custom image.
- Secrets: the API keys are read from the existing `radarr-secret` and `radarr-4k-secret`, `NTFY_TOKEN` from the
  `radarr-guard` Secret (optional), `PLEX_TOKEN` from the small `radarr-sweep` ExternalSecret. Plex is an optional
  cross-check: if it is unreachable the checker skips that layer and never fails.
- Alerts: suspects, unreadable files and the checker's own failures arrive as one ntfy message each on topic `downloads`.
  Exit 0 means the run finished (suspects or not). Exit 2 (Radarr or ffprobe failure, a wrong mount or path map, a
  failed alert) fails the Job; the checker already sent its own failure alert.
- A job that never runs is not alerted on: the repo has no CronJob-staleness alert. Check with
  `kubectl -n downloads get cronjob radarr-sweep radarr-sweep-full` (LAST SCHEDULE). Follow-up, not built here.

### Run now

```sh
kubectl -n downloads create job --from=cronjob/radarr-sweep sweep-now
kubectl -n downloads logs job/sweep-now      # the JSON result: checked, unreadable, suspects, plex
kubectl -n downloads delete job sweep-now
```

Use `--from=cronjob/radarr-sweep-full` for the full sweep. After the first merge, run it once: `checked` should be
more than 0 and the Job must exit 0. Exit 2 with "none of the scoped files exists" means the movie path Radarr
reports differs from `/mnt/data`: add `RADARR_PATH_MAP` / `RADARR_4K_PATH_MAP` (`FROM=TO`) to the env of both
CronJobs. The alert path is only exercised when there is a suspect or a failure.

### Update the script copy

The script is a pinned copy,
[radarr-runtime-check.py](../../kubernetes/apps/downloads/radarr/app/radarr-runtime-check.py), in the
`radarr-runtime-check` ConfigMap. The ConfigMap annotation `home-ops/source-sha` (in
[kustomization.yaml](../../kubernetes/apps/downloads/radarr/app/kustomization.yaml)) records the machine-scripts commit.
To update:

1. Fetch the file at the new commit: `gh api repos/TorStava/machine-scripts/contents/bin/radarr-runtime-check?ref=<sha> -H 'Accept: application/vnd.github.raw' > kubernetes/apps/downloads/radarr/app/radarr-runtime-check.py`.
2. Put `<sha>` in `home-ops/source-sha`. Read the new header docstring: if env or exit codes changed, adjust `cronjob-sweep.yaml`.
3. Open a PR; the Job picks up the new ConfigMap on its next run (no restart needed).

### Undo

Remove `cronjob-sweep.yaml`, `externalsecret-sweep.yaml` and the `radarr-runtime-check` generator from
`kustomization.yaml` (prune deletes the CronJobs). Pause without a PR:
`kubectl -n downloads patch cronjob radarr-sweep -p '{"spec":{"suspend":true}}'` (Flux reverts it at the next reconcile).

## Tests

`sh scripts/tests/radarr-guard-test.sh` (also run by `python3 -m pytest scripts/tests/test_radarr_guard.py`)
covers the decision table (25 of 110 min delete, 86 of 173 delete, 172 of 173 keep, unknown runtime keep,
expected 15 keep), the event flow with stub `ffprobe` and `curl` (needs `jq`), the settings check, the retry cap with an unwritable counter, a failing ntfy call and the
connection job (create, up to date, repair after a path change).
