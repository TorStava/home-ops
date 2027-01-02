# ADR 0014 — Sonarr queue guard

**Status** Accepted

## Context

Sonarr blocks some downloads at import (queue state `importBlocked`): executables or archives
(fake releases), non-upgrades, and sample-only releases. Sonarr's "Remove Completed" only clears
imported downloads, so these stay in qBittorrent for good (#1942). The Radarr import guard
([runbook](../runbooks/radarr-import-guard.md)) is a Custom Script connection on import, but a blocked
download is never imported, so that hook never runs for these.

## Decision

One hourly CronJob per instance, `sonarr-queue-guard` (Sonarr) and `sonarr-4k-queue-guard` (Sonarr 4K,
which shares qBittorrent and the import blocking, as `radarr-sweep` covers both Radarr instances),
reads that instance's queue through the API and acts on `importBlocked` downloads only:

- Fake releases with a verified `Grabbed` history event are removed from the client and blocklisted.
  The guard requests a replacement search (`DELETE /queue/{id}` with `blocklist` and
  `skipRedownload=false`) when the retry cap and Sonarr settings permit it. A fake is Sonarr's executable or
  dangerous-file rejection (at once), or a torrent whose results are only archives or only Sonarr's exact
  `Sample` rejection, once qBittorrent's `completion_on` is 6 h old (Unpackerr extracts real archived
  releases first), and only when Sonarr's history has no `DownloadFolderImported` event for the
  download. In a pack Sonarr lists only the files it did not import, so a pack whose episodes imported
  but that still waits for one more episode shows only its sample; with imports in its history it is
  handled as not-needed (below), never as a fake. Sample plus any other rejection is not sample-only.
  The queue's `added` field is the grab date, so it is not used for this grace; a
  download without a readable completion time (including usenet) is kept. "Unable to determine if file
  is a sample" (no MediaInfo) is an unknown reason and keeps the download. After 3 failed downloads of an
  episode in 30 days the search is skipped and an alert asks for a manual look; the guard's own sweeps
  count as failed downloads in Sonarr's history, so they can bring that point forward (fail-safe: no search, an alert).
  A failed download with an unreadable date counts toward the cap. Missing or inconsistent
  failure history and unreadable settings suppress the search, alert for manual action and fail the Job.
  Disabled Redownload Failed, including the separate interactive-search setting for interactive grabs,
  also suppresses the search and alerts for manual action.
- Downloads blocked for a reason that needs no import (not an upgrade, already imported) are removed
  and blocklisted without a new search, but only after 72 h and once qBittorrent reports the torrent
  seeded (72 h of actual seeding, or a stopped completed torrent with evidence that its effective
  ratio or seeding-time limit was reached). Stopped or paused state alone is insufficient. When such a
  sweep also lists exact-`Sample` or archive files, the alert names them and asks for a manual search of
  those episodes, since a sample may have been an episode's only file. qBittorrent
  is only read, accepting both the 204 and legacy 200 login responses.
- Every removal, including a sweep, requires a verified `Grabbed` history event for the download.
  Sonarr deletes client data before marking the download failed, and marking it failed throws without
  that event. Untracked downloads stay for manual review. Malformed import history or torrent data
  keeps the affected download and fails the Job.
- Anything else stays for the operator. It starts in dry run, like the Radarr guard, and attempts at
  most 10 removals a run: executables first, then other eligible fakes, then seeded sweeps, in queue
  order within each priority.

It is a stdlib Python script in the pinned Python image (testable with pytest; no Sonarr image
dependency). Live state is only Sonarr's history and blocklist; the job keeps no state of its own.

## Alternatives

- Sonarr's per-indexer "Fail Downloads" (Executables, Potentially Dangerous, User Defined Extensions).
  Sonarr checks a `.torrent` file's list at grab time (`TorrentClientBase.ValidateFileNames`) and again
  at import (`RejectedImportService`). At grab time, validation blocklists the release and throws
  before a grab is recorded, without a failed-download event or a guaranteed replacement search.
  Little or nothing is downloaded at that point. At import, a rejected tracked download can follow
  failed-download handling, which blocklists it and can request a search, subject to Sonarr's settings.
  Adopted as the first line: it is enabled on every Sonarr indexer as a post-merge step, in Sonarr and
  Sonarr 4K (Prowlarr's indexer sync keeps it: Prowlarr only overwrites its own sync fields and retains other fields). It does not replace the guard: it misses magnet links (no file list at grab),
  indexers added later without it, archive-only and sample-only releases and the non-upgrade sweep. The
  guard's executable branch stays as a backstop.
- A Custom Script on import, like the Radarr guard: never runs for a blocked download.

## Consequences

- In live mode a fake is eligible for removal within an hour of being blocked or of the unpack grace ending,
  subject to the run limit.
- Sonarr's queue status texts are matched by pattern; a Sonarr release that rewords them makes the
  guard keep more, never remove more (unknown reasons are kept).
- Dry run logs only (an hourly job would repeat the same ntfy message every hour). Live runs send one
  ntfy summary covering removals, manual review of untracked candidates, failed removal attempts and items deferred
  by the run limit, and only when the run removed a download or a removal failed: the guard keeps no state, so
  manual-review entries alone are logged, not sent, for the same reason. The title counts
  successful removals. Manual-review, manual-action and removal-failure entries take precedence within a
  3900 UTF-8 byte budget, with an overflow count and complete details in the Job log.
  Rejected or unreachable ntfy delivery fails the Job.
