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

## Manual steps after merge

1. In Whisparr, set the root folder to `/mnt/whisparr` (Settings > Media Management).
2. In each download client (qBittorrent, SABnzbd) enable delete after import / remove completed downloads,
   so adult downloads do not stay in the shared downloads folder once copied.
3. Check that the first import lands in `/mnt/whisparr` and the download is removed.
