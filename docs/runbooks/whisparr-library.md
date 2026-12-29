# Whisparr library

Whisparr keeps its library in a separate NAS dataset, not in the shared data share.

- **Mounts.** `/mnt/whisparr` is the library (an NFS volume at `${NAS_PATH}/whisparr`). `/mnt/data` is the
  shared data share, mounted as Sonarr does so the completed-download path matches qBittorrent's. The library
  is never under `/mnt/data`, and no other app mounts the whisparr path.
- **Who can open it.** Only the owner, through their own login. The protection is the file mode on the
  dataset and a separate, hidden share, not a hard boundary against a pod in the cluster: a workload that
  mounts the export can read it.
- **Copy, not hard link.** Downloads and library are different filesystems, so an import copies the file.
  Without delete-after-import the download stays in the shared downloads folder as well.

## Setup from Git (`whisparr-setup`)

Whisparr and Prowlarr keep their settings in their own databases, so a Job sets up what Whisparr needs. It is
the `whisparr-setup` CronJob in `kubernetes/apps/downloads/whisparr/app/` (script `whisparr-setup.sh` in a
ConfigMap), plus a one-off Job `whisparr-setup-initial` that runs on deploy. The CronJob then repeats every
6 hours (`concurrencyPolicy: Forbid`). It talks to the apps over their Service URLs and, in this order:

1. Waits for Whisparr and Prowlarr to answer (about 5 minutes).
2. Root folder `/mnt/whisparr` (added when no root folder has that path).
3. Download clients qBittorrent and SABnzbd, each with category `whisparr` and "remove completed downloads"
   on, so a copied download does not stay in the shared downloads folder. A client counts as present when one
   has the same type or the same name, so a renamed client is not duplicated.
4. Whisparr in Prowlarr Apps (sync level Full Sync). Only when it was added, one application indexer sync runs.

It **never overwrites or deletes**: a setting you changed in the UI (host, category, a removed client) is left
alone. Something you deleted on purpose counts as missing and is added again on the next run; to stop that,
suspend the CronJob (`spec.suspend`) in Git. qBittorrent and SABnzbd are reached at their Service names
on port 80. qBittorrent is added without credentials (the repo holds none); if it needs a login, set it once
in Whisparr, and the job leaves it. The job's API keys come from the `whisparr-setup` Secret (an
ExternalSecret reading the existing `whisparr`, `prowlarr` and `sabnzbd` store items) and are never logged.

Run it once by hand, and read the result:

```sh
kubectl -n downloads create job --from=cronjob/whisparr-setup whisparr-setup-manual
kubectl -n downloads logs job/whisparr-setup-manual
kubectl -n downloads delete job whisparr-setup-manual
```

A failed run exits non-zero with one line `FAILED: <reason>` (so `KubeJobFailed` fires). Typical reasons:
Whisparr or Prowlarr did not answer, or an API refused the write (HTTP code in the line).

## Check after merge

Check that the first import lands in `/mnt/whisparr` and the download is removed. Test the connection of both
download clients in Whisparr (Settings > Download Clients) once; the job creates them without testing a login.

The script's tests: `sh scripts/tests/whisparr-setup-test.sh` (needs `jq`; a stub `curl` plays the APIs).
