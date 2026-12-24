# Radarr import guard

Fake releases (20 to 30 minutes of stills labelled as a full film) must not stay in the library. One layer
catches them after the grab. Prevention (minimum custom-format score, size limits) is Recyclarr's job and is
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
- Duration under 70% of the expected runtime, or under 45 minutes when the expected runtime is 60 minutes or
  more: a fake.
- A fake is deleted (`DELETE /api/v3/moviefile/{id}`), its release is blocklisted and a new search starts
  (`POST /api/v3/history/failed/{id}` on the grab record, which with `autoRedownloadFailed` grabs the next
  release). This only yields a replacement when two Radarr settings allow it, so the guard reads them
  before every delete (`GET /api/v3/config/mediamanagement` and `/config/downloadclient`): Media
  Management "Unmonitor Deleted Movies" must be off (otherwise Radarr unmonitors the movie when the file is
  deleted through the API and never searches it) and Download Clients "Redownload Failed" must be on.
  If either is wrong, or unreadable, the guard deletes nothing and sends an alert naming the setting.
- At most 3 automatic deletes per movie (counter in `/config/radarr-guard/movie-<id>.count`). On the fourth
  fake the file is kept and only an alert is sent.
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
   Download Clients, "Redownload Failed" to on. A dry-run message that says "Would NOT delete" names the
   setting that is still wrong.
1. After the merge, check the connection exists (Radarr, Settings, Connect, "Radarr Guard", triggers On File
   Import and On File Upgrade). Run it now with
   `kubectl -n downloads create job --from=cronjob/radarr-guard-connection guard-connection-now`.
2. Wait for a real import. `guard.log` has one line per import: file minutes, expected minutes, verdict.
3. Check `ffprobe`, `curl` and `jq` exist in the image: `kubectl -n downloads exec deploy/radarr -- sh -c 'command -v curl jq; ls /app/bin/ffprobe'`.
4. To go live, change `RADARR_GUARD_DRYRUN` to `"0"` in the HelmRelease and merge. Reloader restarts Radarr.

## Undo

- Stop deleting: set `RADARR_GUARD_DRYRUN` back to `"1"` (or remove the variable; the default is dry run).
- Remove the guard: delete the connection in Radarr (Settings, Connect) and remove `cronjob-guard-connection.yaml`
  from the kustomization in the same PR, or the Job recreates it within the hour.
- A wrongly deleted release: Radarr, Activity, Blocklist, remove the entry, then search the movie again.
- Reset the retry counter for a movie: `kubectl -n downloads exec deploy/radarr -- rm /config/radarr-guard/movie-<id>.count`.

## Daily sweep (not built)

A read-only daily sweep is planned but has no image and no manifest yet. When an image exists, add a CronJob
(03:30 Europe/Oslo, `suspend: true` first, media mounted read-only) whose image must:

- read `RADARR_URL` and `RADARR__AUTH__APIKEY`, list movies with files, `ffprobe` each file read-only under
  `MEDIA_ROOT` (`/mnt/data`, mounted read-only) and apply the same rule as the guard;
- send one ntfy message listing the suspects (`NTFY_URL`, `NTFY_TOPIC`, `NTFY_TOKEN`) and none when there are
  no suspects;
- change nothing (no deletes, no API writes) and exit 0 unless the sweep itself failed.

## Before the first merge

The `radarr-guard` ExternalSecret reads field `NTFY_DOWNLOADS_TOKEN` of the `ntfy` item in the secret store:
a token of an ntfy account with write access to topic `downloads`. Until it exists the Radarr pod still
starts (the Secret is optional) but ntfy messages fail with an `ntfy send failed` log line (a 401/403 from ntfy counts as a failure).

## Tests

`sh scripts/tests/radarr-guard-test.sh` (also run by `python3 -m pytest scripts/tests/test_radarr_guard.py`)
covers the decision table (25 of 110 min delete, 86 of 173 delete, 172 of 173 keep, unknown runtime keep,
expected 15 keep), the event flow with stub `ffprobe` and `curl` (needs `jq`), the settings check, a failing ntfy call and the
connection job (create, up to date, repair after a path change).
