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

## Dry run (done) and going live

**Status: live once #1954 is merged.** `RADARR_GUARD_DRYRUN` is `"0"` in the
[HelmRelease](../../kubernetes/apps/downloads/radarr/app/helmrelease.yaml). Step 0 below was done live
(Unmonitor Deleted Movies off; Redownload Failed and Redownload Failed from Interactive Search on).
To go back, see [Undo](#undo).

Anything but `0` is a dry run (this is how the guard was first run): the script probes the file, reads the API and sends ntfy messages marked
"(dry run)", but deletes and blocklists nothing and does not count.

Dry-run evidence (Mon 28 to Tue 29 Dec 2026, real imports, titles left out): two fakes were flagged (verdict delete), 31 of 98 min
and 29 of 141 min; live mode would have refused to delete them because Unmonitor Deleted Movies was on (that is why step 0
was needed). Imports within a few minutes of the expected runtime were kept, such as 93 of 94 min.

0. Before anything else, set Settings, Media Management, "Unmonitor Deleted Movies" to off and Settings,
   Download Clients, "Redownload Failed" and "Redownload Failed from Interactive Search" to on. A dry-run message that says "Would NOT delete" names the
   setting that is still wrong.
1. After the merge, check the connection exists (Radarr, Settings, Connect, "Radarr Guard", triggers On File
   Import and On File Upgrade). Run it now with
   `kubectl -n downloads create job --from=cronjob/radarr-guard-connection guard-connection-now`.
2. Wait for a real import. `guard.log` has one line per import: file minutes, expected minutes, verdict.
3. Optional: the pinned image is known to have `ffprobe`, `curl`, `jq` and `timeout`; to recheck after an image bump:
   `kubectl -n downloads exec deploy/radarr -- sh -c 'command -v curl jq timeout; ls /app/bin/ffprobe'`.
4. Go live by changing `RADARR_GUARD_DRYRUN` to `"0"` in the HelmRelease and merging (also the way back after an [Undo](#undo)). The Helm upgrade restarts Radarr.

### Post-merge check

The words "(dry run)" appear only in ntfy titles, not in `guard.log`, so check these instead:

a. `kubectl -n downloads exec deploy/radarr -- printenv RADARR_GUARD_DRYRUN` prints `0`.
b. The next import's line in `guard.log` ends with `dry-run 0`.
c. On the first fake, `guard.log` has `deleted file ... and blocklisted history ...`, the release is in Activity,
   Blocklist, and a new grab follows. If (c) fails, set `RADARR_GUARD_DRYRUN` back to `"1"` (see [Undo](#undo)).

d. Post-merge step: the two fakes flagged on 28 Dec (31 of 98 min and 29 of 141 min) are still in the library,
   because the guard acts only on new imports and the sweep (#1837) is open. For each, mark the grab failed in
   Radarr, Activity, History (this blocklists the release and searches again), then delete the file. This also
   gives check (c) a known case.

The calls `DELETE moviefile` and `POST history/failed` run against the live Radarr for the first time at (c).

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

## Tests

`sh scripts/tests/radarr-guard-test.sh` (also run by `python3 -m pytest scripts/tests/test_radarr_guard.py`)
covers the decision table (25 of 110 min delete, 86 of 173 delete, 172 of 173 keep, unknown runtime keep,
expected 15 keep), the event flow with stub `ffprobe` and `curl` (needs `jq`), the settings check, the retry cap with an unwritable counter, a failing ntfy call and the
connection job (create, up to date, repair after a path change).
