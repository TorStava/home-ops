# Sonarr queue guard

Sonarr blocks some downloads at import (`importBlocked` in Activity, Queue) and leaves them in
qBittorrent: "Remove Completed" only clears imported downloads. Two CronJobs clear them, one per
instance: `sonarr-queue-guard` for Sonarr (hourly at :41) and `sonarr-4k-queue-guard` for Sonarr 4K
(hourly at :47). Sonarr 4K uses the same qBittorrent and blocks imports the same way. Both run the same
script with their own `SONARR_URL`, API key and `GUARD_NAME` (in the log and the ntfy title).
Everything below applies to both. The decision is in [ADR 0014](../adr/0014-sonarr-queue-guard.md); the
Radarr counterpart is the [Radarr import guard](radarr-import-guard.md).

| Part | Where |
| --- | --- |
| Script (stdlib Python, its docstring lists env and exit codes) | [sonarr-queue-guard.py](../../kubernetes/apps/downloads/sonarr/app/sonarr-queue-guard.py), ConfigMap `sonarr-queue-guard` |
| CronJobs (Sonarr and Sonarr 4K) | [cronjob-queue-guard.yaml](../../kubernetes/apps/downloads/sonarr/app/cronjob-queue-guard.yaml) |
| qBittorrent login and ntfy token (shared) | [externalsecret-queue-guard.yaml](../../kubernetes/apps/downloads/sonarr/app/externalsecret-queue-guard.yaml); the API keys come from `sonarr-secret` and `sonarr-4k-secret` |
| Tests | [test_sonarr_queue_guard.py](../../scripts/tests/test_sonarr_queue_guard.py) |

## What it does

Only queue records in state `importBlocked` are read; one download with several episodes is handled once.

| Kind | Rule | Action |
| --- | --- | --- |
| executable | Sonarr's "executable file" / "dangerous file" rejection, or a file ending in an executable or script extension (`.exe`, `.lnk`, `.bat`, `.scr`, `.ps1` and so on) among a pack's per-file entries | at once: remove from client, blocklist, request a search when allowed |
| archive-only | archives (Sonarr's "archive file" message, or a pack file `.rar`, `.r01`, `.zip`, `.7z` and so on) and no result other than exact `Sample` | torrents only, once qBittorrent's `completion_on` is 6 h old (`GUARD_UNPACK_GRACE_HOURS`), so Unpackerr can extract real archived releases first: same as executable |
| sample-only | every result is exactly Sonarr's `Sample` rejection and nothing else (`Sample` plus another reason is a keep) | same, after the same grace |
| not-needed | every message of every non-sample, non-archive result is "Not a … upgrade" or "already imported" | torrents only: after 72 h (`SWEEP_GRACE_HOURS`) and once qBittorrent shows 72 h of actual seeding (`SWEEP_MIN_SEED_HOURS`), or a stopped/paused completed torrent has reached its effective ratio or seeding-time limit: remove from client and blocklist, no new search |
| partly imported | archive-only or sample-only, but Sonarr's history has a `DownloadFolderImported` event for the download | treated as not-needed: the same grace and seeding rule, no search |
| keep | anything else (unknown series, parse errors, mixed reasons, "Unable to determine if file is a sample", a usenet archive or sample) | nothing; listed in the log for a person |

How Sonarr reports a blocked download: one rejected result is a single status message titled with the download name
(so its name is never tested for a file extension); a pack is a header entry ("One or more episodes expected in this
release were not imported or missing from the release") plus one entry per file name. The queue's `added` field is the
grab date, which is why the unpack grace reads qBittorrent's completion time instead.

In a pack Sonarr lists only the files it did not import. A pack whose episodes all imported but that still waits for
an episode (one missing, or TVDB lists an extra) stays `importBlocked` with only its sample listed. So before an
archive-only or sample-only download counts as a fake, the guard reads `GET /api/v3/history?downloadId=<id>&eventType=3`.
If anything was imported, the download is not a fake. It is swept once seeded, like a non-upgrade, and never removed
before it has seeded. Missing or inconsistent import history keeps the download and fails the Job.
A sweep that still lists exact-`Sample` or archive files (a partly imported pack, or a pack whose other files are not
upgrades) cannot tell whether such a file was an episode's only copy. Its ntfy line is marked for manual action and
names the files: "sample/archive-only files …; search those episodes by hand". Check those episodes in Sonarr
(Wanted, Missing) and search them; the sweep itself never requests a search.
For every eligible removal the guard also reads the newest `Grabbed` history event for that download
(`eventType=1`). Without a verified grab, it keeps the download for manual review. Sonarr deletes
client data before marking the download failed, which requires a grab event. An unreadable grab
history fails the Job.

- Remove means `DELETE /api/v3/queue/{id}?removeFromClient=true&blocklist=true` (Sonarr deletes the torrent and its data).
  Requesting a replacement search uses `skipRedownload=false` when Settings, Download Clients,
  "Redownload Failed" is on and, for an interactive-search grab, "Redownload Failed from Interactive Search" is also on.
  A disabled or unreadable setting makes the guard send `skipRedownload=true` and alert for a manual search.
  Missing or inconsistent failed-download history likewise suppresses the search and fails the Job.
- Retry cap: when an episode already has 3 failed downloads (`GUARD_MAX_FAILED`) in 30 days (`GUARD_FAILED_DAYS`, Sonarr
  history), a fake is still removed but no search starts and the message says "check by hand". The guard's own
  not-needed sweeps also count: Sonarr records every blocklisting removal as a failed download and the history does not
  say who removed it. So an episode with a few sweeps reaches the cap sooner, which only means no automatic search and an
  alert.
- At most 10 removal attempts a run (`GUARD_MAX_ACTIONS`). Executables go first, then eligible archive-only
  and sample-only fakes, then seeded sweeps, preserving queue order within each priority. The rest wait for the
  next run and are listed.
- Fail-safe: an unknown completion time or unreadable import history keeps archive and sample candidates, an unknown download age keeps sweep candidates; unreadable qBittorrent data
  (no login, an HTML error page, an entry without a hash) keeps every archive, sample and sweep candidate and fails the Job.
  A queue response that is not a page object (for example `[]` or `null`) fails the Job with "queue response unreadable".
  Malformed numeric torrent fields or out-of-range completion timestamps keep the affected candidate and fail the Job.
  A manual stop alone is insufficient evidence of seeding. Executables with verified grab history are still handled in
  that run because they need no qBittorrent data. A failed download with an unreadable date counts as recent for the retry cap. Sonarr without an HTTP answer (KEDA scaled it to 0) logs
  "Sonarr unreachable, skipping" and exits 0. Any other API error, a failed removal or a non-number setting exits 1. A failed Job
  is deleted after 55 min (`ttlSecondsAfterFinished` 3300), so `KubeJobFailed` stops unless the next run fails too.
- Live runs report removals, failed attempts, manual-review entries and items deferred by the run limit in one ntfy
  message (topic `downloads`). A run sends it only when it removed a download or a removal failed. The guard keeps
  no state, so a run with only manual-review entries (no download id, no verified grab) logs them and sends nothing;
  otherwise the same ntfy would repeat every hour. The Job log has a `keep` line for each and a `no ntfy` line.
  The title counts only successful removals. Manual-review entries, manual-action entries after removal and failed
  attempts take precedence over removal and run-limit lines within a 3900 UTF-8 byte budget. Any overflow is counted in the message, with full
  details in the Job log. An ntfy rejection or connection failure fails the Job and triggers the same
  Job-failure alert. The API key, qBittorrent password and ntfy token are never printed.

## Dry run first

`SONARR_GUARD_DRYRUN` is `"1"` in the CronJob. Anything but `0` is a dry run: the job reads Sonarr and qBittorrent and logs
"dry run, would …" lines, but removes nothing and sends no ntfy message.

```sh
kubectl -n downloads create job --from=cronjob/sonarr-queue-guard queue-guard-now
kubectl -n downloads logs -f job/queue-guard-now
kubectl -n downloads delete job queue-guard-now
```

For Sonarr 4K use `--from=cronjob/sonarr-4k-queue-guard` (and another job name).

1. After the merge, run both now as above. The first line counts queue records and blocked downloads; an HTTP 404 on `/queue`
   means the Sonarr API path changed (set `SONARR_API`). A "qBittorrent login failed" line means the store item's login is wrong.
2. Compare each `keep` / `would` line with Activity, Queue in Sonarr (or Sonarr 4K). Every "would remove" must be a release you would remove by hand.
3. Check Settings, Download Clients, "Redownload Failed" and the separate interactive-search
   redownload setting in Sonarr and Sonarr 4K.
4. On every Sonarr and every Sonarr 4K indexer (Settings, Indexers), set "Fail Downloads" to Executables and Potentially
   Dangerous. Sonarr checks the `.torrent` file list at grab time and checks again at import.
   At grab time it blocklists an offending release and throws before recording a grab, so there is no failed-download
   event or guaranteed replacement search. At import, failed-download handling for a tracked release can blocklist it
   and request a search if the redownload settings permit it. Little or nothing may be downloaded when the file list
   is available at grab time, but magnet links have no file list then. The guard's executable branch is the backstop for magnet links and
   indexers added later without the setting. Prowlarr's sync keeps the setting. After the next Prowlarr sync, open one
   indexer again to confirm it.
5. To go live, set `SONARR_GUARD_DRYRUN` to `"0"` in [cronjob-queue-guard.yaml](../../kubernetes/apps/downloads/sonarr/app/cronjob-queue-guard.yaml) and merge
   (each CronJob has its own setting, so one instance can go live first).
   Plain Sonarr went live on Fri 1 Jan 2027; Sonarr 4K stays in dry run until a dry run lists a real candidate correctly.

## Undo

- Stop removing: set `SONARR_GUARD_DRYRUN` back to `"1"`. Pause without a PR:
  `kubectl -n downloads patch cronjob sonarr-queue-guard -p '{"spec":{"suspend":true}}'` (or `sonarr-4k-queue-guard`) (Flux does not revert it; resume with `"suspend":false`).
- A wrongly removed release: Sonarr, Activity, Blocklist, remove the entry, then search the episode again. The torrent data is gone.
- Remove the guard: delete `cronjob-queue-guard.yaml`, `externalsecret-queue-guard.yaml` and the `sonarr-queue-guard` generator from the kustomization.

## Before the first merge

The ExternalSecret reads the existing `qbittorrent` and `ntfy` store items (the qBittorrent login is also read by Homepage, the ntfy token by `radarr-guard`), so no new store item is needed. Until the Secret exists the Job's pod does not start (`CreateContainerConfigError`).
