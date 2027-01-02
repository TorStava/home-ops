# Radarr import guard

Fake releases (20 to 30 minutes of stills labelled as a full film) must not stay in the library. The import guard
catches them after the grab, and a read-only sweep (below) re-checks movies imported in the last 2 days every day and the whole library on Sundays. Prevention (minimum custom-format score, size limits) is Recyclarr's job and is
not covered here.

| Layer | What | Where |
| --- | --- | --- |
| On import | A Radarr Custom Script connection runs `radarr-guard.sh` after every import and upgrade. | [radarr-guard.sh](../../kubernetes/apps/downloads/radarr/app/radarr-guard.sh), mounted from the `radarr-guard` ConfigMap at `/scripts` |
| Sweep | Two read-only CronJobs run the runtime checker: `radarr-sweep` (daily, last 2 days of imports) and `radarr-sweep-full` (Sundays, every movie). They report and never change anything. | [cronjob-sweep.yaml](../../kubernetes/apps/downloads/radarr/app/cronjob-sweep.yaml), see [Runtime sweep](#runtime-sweep-cronjobs) |

A CronJob `radarr-guard-connection` (hourly) creates the "Radarr Guard" connection in Radarr and repairs its
triggers and script path, because Radarr keeps connections in its database, not in Git.

## What the guard does

For each imported file it runs `ffprobe` (container duration; Radarr's own `mediaInfo.runTime` is often empty
for x265 files, so it is not used) and compares with the movie's runtime in Radarr.

- Expected runtime under 20 minutes or unknown: keep.
- Duration under 70% of the expected runtime: a fake.
- A fake is deleted (`DELETE /api/v3/moviefile/{id}`), its release is blocklisted and a new search starts
  (`POST /api/v3/history/failed/{id}` on the grab record, which with `autoRedownloadFailed` grabs the next
  release). This only yields a replacement when Radarr would search again, so the guard checks before every
  delete (`GET /api/v3/config/mediamanagement` and `/config/downloadclient`, plus the movie it already read):
  Media Management "Unmonitor Deleted Movies" must be off (otherwise Radarr unmonitors the movie when the file
  is deleted through the API and never searches it), Download Clients "Redownload Failed" must be on, and the
  movie must be monitored. "Redownload Failed from Interactive Search" must also be on when the grab record's
  `data.releaseSource` is `InteractiveSearch` or missing (an RSS or automatic-search grab does not need it).
  If any is wrong, or unreadable, the guard deletes nothing and sends an alert naming the setting.
- At most 3 automatic deletes per movie (counter in `/config/radarr-guard/movie-<id>.count`). On the fourth
  fake the file is kept and only an alert is sent. The counter is written and read back before the delete:
  if it cannot be raised, or `GUARD_MAX_DELETES` is not a number, nothing is deleted and an alert is sent.
- The hourly connection job exits 0 with "Radarr unreachable, skipping" when Radarr gives no HTTP answer
  (scaled to 0, restarting); a real API error still fails the Job. A failed Job is deleted after 55 minutes
  (`ttlSecondsAfterFinished: 3300`, under the hourly interval), so `KubeJobFailed` fires for that run and clears
  before the next one instead of firing for a day.
- Fail-safe: if `ffprobe` fails or times out (60 s), the file is missing, the API key is missing or no grab
  record matches the event's download id (an empty id counts as no match), nothing is changed. The script only logs (and, for a missing grab record, alerts).
- Every action sends one ntfy message to topic `downloads` on the in-cluster ntfy. The API key and the ntfy
  token are never printed or logged.

Logs: `kubectl -n downloads exec deploy/radarr -- tail /config/radarr-guard/guard.log` (Radarr's own log shows a script's output only at Debug level, so `guard.log` is the record).

## Status: live

`RADARR_GUARD_DRYRUN` is `"0"` in the [HelmRelease](../../kubernetes/apps/downloads/radarr/app/helmrelease.yaml):
the guard deletes and blocklists fakes. It has run live since #2026 merged, after a dry run on 26 to 31 Dec 2026
(23 imports, 2 fakes flagged, 21 kept, no false positives). Only Radarr has the guard, Radarr 4K does not.
Anything but `0` is a dry run: the script probes the file, reads the API and sends ntfy messages whose
title starts "Radarr guard (dry run)" (every message, including the retry-cap and no-grab-record alerts),
but deletes and blocklists nothing and does not count.

- Radarr settings the guard needs (checked before every delete): Settings, Media Management, "Unmonitor Deleted
  Movies" off; Settings, Download Clients, "Redownload Failed" on, and "Redownload Failed from Interactive Search"
  on (needed when the grab came from an interactive search or its source is unknown); the movie must be
  monitored (an unmonitored movie is never searched, so the guard leaves its file). A message that says
  "Would NOT delete" (or a refused delete alert) names the setting that is wrong or says the movie is unmonitored.
- Check the connection exists (Radarr, Settings, Connect, "Radarr Guard", triggers On File Import and On File
  Upgrade). Run it now with
  `kubectl -n downloads create job --from=cronjob/radarr-guard-connection guard-connection-now`.
- `guard.log` has one line per import: file minutes, expected minutes, verdict, dry-run 0|1. Anything the guard does next (a delete with its blocklist, a refusal, a failure) adds one more line, so a delete writes two.
- The pinned image is known to have `ffprobe`, `curl`, `jq` and `timeout`; to recheck after an image bump:
  `kubectl -n downloads exec deploy/radarr -- sh -c 'command -v curl jq timeout; ls /app/bin/ffprobe'`.

### Going live (Jan 2027)

One-time steps from the switch to live; once done they need no repeat.

- ntfy token: the `radarr-guard` ExternalSecret was checked live on 2 Jan 2027: it is `SecretSynced` and the
  Secret has the key `NTFY_TOKEN`, so alerts can be sent (see [Before the first merge](#before-the-first-merge)).
- Post-merge check that the live flag reached the script: the dry run cannot prove it (an unset variable also
  means dry run). The Helm upgrade rolls the Radarr pod (`RADARR_GUARD_DRYRUN` is an inline env value, not a Secret or
  ConfigMap, so Reloader is not involved). Wait for it with `kubectl -n downloads rollout status deploy/radarr`;
  then the next import line in `guard.log` must end `dry-run 0`. Confirm the first live delete (or its alert) when a
  fake is imported.
- The guard acts only on import, so the 2 fakes flagged in the dry run are not touched by going live. Delete and
  blocklist them by hand in Radarr.

## Undo

- Back to dry run (stop deleting): set `RADARR_GUARD_DRYRUN` to `"1"` in the HelmRelease and merge (removing the variable has the same effect; the default is dry run). The Helm upgrade rolls the Radarr pod (no Reloader: the value is inline); wait with `kubectl -n downloads rollout status deploy/radarr`.
- Remove the guard: delete the connection in Radarr (Settings, Connect) and remove `cronjob-guard-connection.yaml`
  from the kustomization in the same PR, or the Job recreates it within the hour.
- A wrongly deleted release: Radarr, Activity, Blocklist, remove the entry, then search the movie again.
- Reset the retry counter for a movie: `kubectl -n downloads exec deploy/radarr -- rm /config/radarr-guard/movie-<id>.count`.

## Before the first merge

The `radarr-guard` ExternalSecret ([externalsecret-guard.yaml](../../kubernetes/apps/downloads/radarr/app/externalsecret-guard.yaml))
reads Bitwarden Secrets Manager secret `ntfy` through `dataFrom.extract`: its value is the JSON
`{"NTFY_DOWNLOADS_TOKEN": "…"}` (if the secret already exists, add that key to its JSON). The token must belong to
an ntfy account with write access to topic `downloads`. Until it exists the Radarr pod still
starts (the Secret is optional) but ntfy messages fail with an `ntfy send failed` log line (a 401/403 from ntfy counts as a failure).

## Runtime sweep (CronJobs)

The guard only sees imports while it runs. A read-only sweep re-checks the library and reports; it never
deletes or changes anything. It is a pinned copy of the external runtime checker, maintained outside this repo (its
header docstring is the contract: env, JSON, exit codes). It uses the guard's 70% rule and flags more: real runtime
under 45 min when the expected one is 60 min or more, Radarr status announced/tba/inCinemas ("impossible WEB"), and a
Plex duration under 70%. It can therefore flag files the guard keeps.

| CronJob | When (Europe/Oslo) | Scope |
| --- | --- | --- |
| `radarr-sweep` | Monday to Saturday 03:30 | movies imported in the last 2 days, Radarr and Radarr 4K |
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
  failed alert) fails the Job. Usually a ntfy message arrives first: a "runtime check failed" alert for a Radarr or
  ffprobe failure, but for a wrong mount or path map the message is the "N unreadable" alert. When the alert itself
  fails (ntfy down, a missing or wrong token) no message arrives and only `KubeJobFailed` signals it; read the Job logs. A failed Job also raises
  `KubeJobFailed` (Pushover, repeats every 12 h) until the Job is gone: it is kept 1 day (`ttlSecondsAfterFinished`),
  or clear it at once with `kubectl -n downloads delete job <name>` after reading its logs.
- Staleness: the PrometheusRule [prometheusrule-sweep.yaml](../../kubernetes/apps/downloads/radarr/app/prometheusrule-sweep.yaml)
  raises `RadarrSweepStale` (warning) when `radarr-sweep` has not succeeded for 54 h (Monday to Saturday runs leave a
  2-day gap over the weekend) or `radarr-sweep-full` for 8 days 6 h, and also when a CronJob older than that has never
  succeeded. `RadarrSweepSuspended` fires when either is suspended for 1 h (for example by hand during maintenance: remember to
  unsuspend). Both need kube-state-metrics' CronJob metrics; the fixture is `scripts/tests/radarr-sweep-alerts.yaml`.
  Check by hand with `kubectl -n downloads get cronjob radarr-sweep radarr-sweep-full` (LAST SCHEDULE, SUSPEND).

### Run now

```sh
kubectl -n downloads create job --from=cronjob/radarr-sweep sweep-now
kubectl -n downloads logs job/sweep-now      # the JSON result: checked, unreadable, suspects, plex
kubectl -n downloads delete job sweep-now
```

Use `--from=cronjob/radarr-sweep-full` for the full sweep. After the first merge, run the first check from
`radarr-sweep-full` (the daily job only looks at the last 2 days, so after a quiet period it reports `checked` 0 and
exits 0, which proves nothing): `checked` must be more than 0 and the Job must exit 0. Exit 2 with the stderr line
"ffprobe could not read any file of <instance> (check RADARR_PATH_MAP and the media mount)" means the movie path Radarr
reports differs from `/mnt/data`: add `RADARR_PATH_MAP` / `RADARR_4K_PATH_MAP` (`FROM=TO`) to the env of both
CronJobs. The alert path is only exercised when there is a suspect or a failure.

### Update the script copy

The script is a pinned copy,
[radarr-runtime-check.py](../../kubernetes/apps/downloads/radarr/app/radarr-runtime-check.py), in the
`radarr-runtime-check` ConfigMap. The ConfigMap annotation `home-ops/source-sha` (in
[kustomization.yaml](../../kubernetes/apps/downloads/radarr/app/kustomization.yaml)) records the commit of the external checker.
To update:

1. Copy the checker's file at the new commit over `kubernetes/apps/downloads/radarr/app/radarr-runtime-check.py` (the
   source and fetch command are in the operator's private notes, not in this repo).
2. Put `<sha>` in `home-ops/source-sha`. Read the new header docstring: if env or exit codes changed, adjust `cronjob-sweep.yaml`.
3. Open a PR; the Job picks up the new ConfigMap on its next run (no restart needed).

### Undo

Remove `cronjob-sweep.yaml`, `externalsecret-sweep.yaml`, `prometheusrule-sweep.yaml` and the `radarr-runtime-check`
generator from `kustomization.yaml` (prune deletes the CronJobs and the sweep alert rules). In the same PR delete
`prometheusrule-sweep.yaml`, its `radarr-sweep-alerts.yaml` line in `RULES` (`scripts/test-alert-rules.py`) and the
fixture `scripts/tests/radarr-sweep-alerts.yaml`, or the alert-rule test fails on the missing manifest. Pause without a PR:
`for c in radarr-sweep radarr-sweep-full; do kubectl -n downloads patch cronjob $c -p '{"spec":{"suspend":true}}'; done`. The manifests do not set `suspend`, so Flux does not revert it: the pause lasts
until you resume with the same patch and `"suspend":false`. A forgotten pause alerts: `RadarrSweepSuspended` fires after 1 h suspended (Pushover warning, repeated every 12 h),
and `RadarrSweepStale` follows once the last success is older than 54 h (`radarr-sweep`) or 8 d 6 h (`radarr-sweep-full`).

## Tests

`sh scripts/tests/radarr-guard-test.sh` (also run by `python3 -m pytest scripts/tests/test_radarr_guard.py`)
covers the decision table (25 of 110 min delete, 86 of 173 delete, 172 of 173 keep, unknown runtime keep,
expected 15 keep), the event flow with stub `ffprobe` and `curl` (needs `jq`: the pytest wrapper fails when `jq` is missing instead of
passing on the decision table alone), the settings check (including an unmonitored movie and the release source),
the "(dry run)" title on every dry-run message, the retry cap with an unwritable counter, a failing ntfy call and the
connection job (create, up to date, repair after a path change).
