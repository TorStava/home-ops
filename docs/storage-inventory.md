# Storage inventory

A read-only snapshot of every PersistentVolumeClaim in the cluster: class, requested against used size, owner app
and VolSync coverage, with orphans and shrink candidates flagged. Nothing was deleted or resized. Taken Thu 10 Dec 2026
(issue #1374). Repeat it with the commands at the end.

## Summary

- 78 PVCs outside the VolSync cache volumes. 76 are on ZFS storage classes (`zfs-128k` for all but two, `zfs-256k`
  for the two Immich volumes) and one is the NFS photo library (`immich-nfs`, 1 TiB requested).
- Excluding the NFS volume: about 903 GiB requested, about 119 GiB used (13%).
- 106 more PVCs named `volsync-src-<app>-{local,remote}-cache` hold the restic caches of the 53 VolSync sources:
  872 GiB requested in total, 8 GiB each except Tdarr's 20 GiB. No pod mounts them between runs, so they have no
  usage figure.
- All six ZFS classes have `allowVolumeExpansion: true`. A PVC cannot shrink in place: a smaller volume means a new
  claim and a restore from VolSync.
- No PersistentVolume is Released or Failed; every PV is Bound.

## Orphans (follow-up issue needs Tor's go)

| PVC | Why it looks orphaned |
| --- | --- |
| `network/config-pihole-1` | Left from a second Pi-hole replica. The StatefulSet has one replica; no pod mounts the claim. |
| `self-hosted/browserless` | Created by the shared VolSync component, but the app's `persistence` is an `emptyDir` only. VolSync snapshots an empty volume nightly. |

## Backup gaps

These two volumes have no VolSync source and no row in [Backups](backups.md):

- `self-hosted/mkfd` (the claim sits in the FreshRSS app folder, `pvc-mkfd.yaml`).
- `self-hosted/immich-pet-tagger`.

Whether either needs a backup is for Tor to decide; the follow-up issue asks. `backups.md` also says 48 apps use
the VolSync component; the cluster has 53 sources.

## Shrink candidates (follow-up issue needs Tor's go)

Requested size far above use, ordered by size of the request. Do not shrink a volume below what it may grow into:
the figures are one sample, not a trend.

| PVC | Requested (GiB) | Used (GiB) | Remark |
| --- | ---: | ---: | --- |
| `self-hosted/paperless` | 50 | 0.60 | Documents may grow; check the media path first. |
| `downloads/tdarr` | 50 | 1.23 | Its VolSync cache volumes are 20 GiB each, also oversized. |
| `self-hosted/forgejo` | 50 | 1.24 | Repository data grows with use. |
| `observability/prometheus-…` | 50 | 7.12 | 14 days of retention; a retention or size limit decides the right size. |
| `observability/storage-loki-0` | 50 | 2.75 | Sized with the Loki retention in [Logs](logs.md). |
| `downloads/radarr-4k` | 30 | 0.01 | Almost empty. |
| `downloads/tubearchivist-web` | 30 | 1.32 | |
| `self-hosted/bambu-studio` | 20 | 0.49 | |
| `self-hosted/penpot` | 20 | 0.45 | |
| `downloads/jellyseerr-cache`, `downloads/tautulli-cache` | 15 each | 0.96, 0.04 | Caches, not backed up. |
| `downloads/maintainerr-cache`, `downloads/sonarr-4k-cache`, `downloads/sonarr-cache` | 10 each | 0.00 to 0.05 | Caches, not backed up. |

Also candidates, though small: the 8 GiB VolSync cache volumes of apps whose data is under 1 GiB (most of them).
The 106 cache volumes request 872 GiB. Whether the pool is thin-provisioned decides how much of that is real; this
snapshot did not read the ZFS pool, so the gain from any shrink is unknown.

Volumes close to full (above 60%): `config-pihole-0` 76%, `immich-ml-cache` 74%, `tubearchivist-elasticsearch` 68%,
`calibre` 64%, `bookorbit` 61%. None needs action now; watch the Pi-hole, Elasticsearch and Calibre claims.

## Full inventory

Used size is `kubelet_volume_stats_used_bytes` at the time of the snapshot; `0.00` means under 10 MiB. "VolSync"
means a ReplicationSource has the claim as its source. CNPG volumes are covered by the Barman Cloud plugin
instead, see [Backups](backups.md). Cache and metrics volumes are not backed up on purpose.

| Namespace | PVC | Class | Requested (GiB) | Used (GiB) | Used % | VolSync | Mounted | Note |
| --- | --- | --- | ---: | ---: | ---: | --- | --- | --- |
| database | `pgadmin` | zfs-128k | 2 | 0.01 | 0 | yes | yes |  |
| database | `postgres-cluster-1` | zfs-128k | 20 | 6.68 | 33 | no | yes | CNPG, Barman Cloud |
| database | `postgres-cluster-5` | zfs-128k | 20 | 6.58 | 33 | no | yes | CNPG, Barman Cloud |
| downloads | `bazarr` | zfs-128k | 1 | 0.06 | 6 | yes | yes |  |
| downloads | `bazarr-4k` | zfs-128k | 1 | 0.00 | 0 | yes | yes |  |
| downloads | `jellyseerr` | zfs-128k | 5 | 0.29 | 6 | yes | yes |  |
| downloads | `jellyseerr-cache` | zfs-128k | 15 | 0.96 | 6 | no | yes | cache |
| downloads | `lidarr` | zfs-128k | 30 | 6.77 | 23 | yes | yes |  |
| downloads | `maintainerr` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| downloads | `maintainerr-cache` | zfs-128k | 10 | 0.00 | 0 | no | yes | cache |
| downloads | `prowlarr` | zfs-128k | 1 | 0.03 | 3 | yes | yes |  |
| downloads | `qbittorrent` | zfs-128k | 2 | 0.02 | 1 | yes | yes |  |
| downloads | `radarr` | zfs-128k | 30 | 3.02 | 10 | yes | yes |  |
| downloads | `radarr-4k` | zfs-128k | 30 | 0.01 | 0 | yes | yes |  |
| downloads | `radarr-4k-cache` | zfs-128k | 10 | 0.25 | 3 | no | yes | cache |
| downloads | `radarr-cache` | zfs-128k | 10 | 4.46 | 45 | no | yes | cache |
| downloads | `recyclarr` | zfs-128k | 1 | 0.14 | 14 | yes | yes |  |
| downloads | `sabnzbd` | zfs-128k | 2 | 0.01 | 0 | yes | yes |  |
| downloads | `sonarr` | zfs-128k | 5 | 0.06 | 1 | yes | yes |  |
| downloads | `sonarr-4k` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| downloads | `sonarr-4k-cache` | zfs-128k | 10 | 0.00 | 0 | no | yes | cache |
| downloads | `sonarr-cache` | zfs-128k | 10 | 0.05 | 0 | no | yes | cache |
| downloads | `tautulli` | zfs-128k | 5 | 0.23 | 5 | yes | yes |  |
| downloads | `tautulli-cache` | zfs-128k | 15 | 0.04 | 0 | no | yes | cache |
| downloads | `tdarr` | zfs-128k | 50 | 1.23 | 2 | yes | yes |  |
| downloads | `tdarr-inform` | zfs-128k | 2 | 0.00 | 0 | yes | yes |  |
| downloads | `tubearchivist-elasticsearch` | zfs-128k | 5 | 3.40 | 68 | yes | yes |  |
| downloads | `tubearchivist-web` | zfs-128k | 30 | 1.32 | 4 | yes | yes |  |
| home-automation | `esphome` | zfs-128k | 10 | 0.00 | 0 | yes | yes |  |
| home-automation | `node-red` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| music-assistant | `music-assistant` | zfs-128k | 5 | 0.24 | 5 | yes | yes |  |
| network | `config-pihole-0` | zfs-128k | 2 | 1.52 | 76 | no | yes |  |
| network | `config-pihole-1` | zfs-128k | 2 | - | - | no | no | ORPHAN: StatefulSet runs 1 replica |
| observability | `alertmanager-kube-prometheus-stack-db-…` | zfs-128k | 1 | 0.00 | 0 | no | yes | metrics, rebuilt |
| observability | `gatus` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| observability | `prometheus-kube-prometheus-stack-db-…` | zfs-128k | 50 | 7.12 | 14 | no | yes | metrics, rebuilt |
| observability | `storage-loki-0` | zfs-128k | 50 | 2.75 | 5 | yes | yes |  |
| self-hosted | `actual` | zfs-128k | 5 | 0.02 | 0 | yes | yes |  |
| self-hosted | `affine` | zfs-128k | 10 | 0.00 | 0 | yes | yes |  |
| self-hosted | `audiobookshelf` | zfs-128k | 5 | 0.12 | 2 | yes | yes |  |
| self-hosted | `bambu-studio` | zfs-128k | 20 | 0.49 | 2 | yes | yes |  |
| self-hosted | `bookorbit` | zfs-128k | 5 | 3.03 | 61 | yes | yes |  |
| self-hosted | `browserless` | zfs-128k | 2 | - | - | yes | no | ORPHAN: app uses only emptyDir |
| self-hosted | `calibre` | zfs-128k | 1 | 0.64 | 64 | yes | yes |  |
| self-hosted | `calibre-web-automated` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| self-hosted | `calibre-web-automated-cache` | zfs-128k | 10 | 0.00 | 0 | no | yes | cache |
| self-hosted | `docmost` | zfs-128k | 10 | 0.00 | 0 | yes | yes |  |
| self-hosted | `firefly-iii` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| self-hosted | `forgejo` | zfs-128k | 50 | 1.24 | 2 | yes | yes |  |
| self-hosted | `freshrss` | zfs-128k | 2 | 0.02 | 1 | yes | yes |  |
| self-hosted | `frigate` | zfs-128k | 5 | 0.03 | 1 | yes | yes |  |
| self-hosted | `homebox` | zfs-128k | 2 | 0.00 | 0 | yes | yes |  |
| self-hosted | `immich-ml-cache` | zfs-256k | 25 | 18.60 | 74 | no | yes | cache |
| self-hosted | `immich-pet-tagger` | zfs-256k | 10 | 0.00 | 0 | no | yes | No backup, not in backups.md |
| self-hosted | `immich-photos` | immich-nfs | 1024 | 868.76 | 85 | no | yes | NFS, backup is the NAS |
| self-hosted | `jellyfin` | zfs-128k | 20 | 7.68 | 38 | yes | yes |  |
| self-hosted | `jellyfin-cache` | zfs-128k | 5 | 0.00 | 0 | no | yes | cache |
| self-hosted | `karakeep` | zfs-128k | 5 | 0.03 | 1 | yes | yes |  |
| self-hosted | `kavita` | zfs-128k | 2 | 0.17 | 8 | yes | yes |  |
| self-hosted | `komga` | zfs-128k | 2 | 0.01 | 1 | yes | yes |  |
| self-hosted | `linkwarden` | zfs-128k | 50 | 27.68 | 55 | yes | yes |  |
| self-hosted | `localai` | zfs-128k | 30 | 9.72 | 32 | yes | yes |  |
| self-hosted | `mkfd` | zfs-128k | 1 | 0.00 | 0 | no | yes | No backup, not in backups.md |
| self-hosted | `n8n` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| self-hosted | `ntfy` | zfs-128k | 2 | 0.00 | 0 | yes | yes |  |
| self-hosted | `ollama` | zfs-128k | 30 | 12.46 | 42 | yes | yes |  |
| self-hosted | `outline` | zfs-128k | 5 | 0.14 | 3 | yes | yes |  |
| self-hosted | `paperless` | zfs-128k | 50 | 0.60 | 1 | yes | yes |  |
| self-hosted | `penpot` | zfs-128k | 20 | 0.45 | 2 | yes | yes |  |
| self-hosted | `postgres-immich-1` | zfs-128k | 5 | 1.86 | 37 | no | yes | CNPG, Barman Cloud |
| self-hosted | `postgres-immich-2` | zfs-128k | 5 | 1.87 | 37 | no | yes | CNPG, Barman Cloud |
| self-hosted | `postgres-slektly-1` | zfs-128k | 5 | 0.12 | 2 | no | yes | CNPG, Barman Cloud |
| self-hosted | `postgres-slektly-2` | zfs-128k | 5 | 0.12 | 2 | no | yes | CNPG, Barman Cloud |
| self-hosted | `postgres-turvis-1` | zfs-128k | 2 | 0.02 | 1 | no | yes | CNPG, Barman Cloud |
| self-hosted | `tandoor` | zfs-128k | 5 | 0.07 | 1 | yes | yes |  |
| self-hosted | `turvis-garage` | zfs-128k | 5 | 0.00 | 0 | no | yes |  |
| self-hosted | `vikunja` | zfs-128k | 5 | 0.00 | 0 | yes | yes |  |
| self-hosted | `watchstate` | zfs-128k | 5 | 0.27 | 5 | yes | yes |  |

## Reproduce

Read-only, from a machine with cluster access:

```sh
kubectl get pvc -A -o json
kubectl get replicationsource -A -o json   # .spec.sourcePVC
kubectl get pods -A -o json                # volumes[].persistentVolumeClaim.claimName, to find unmounted claims
kubectl get pv                             # anything not Bound
# used size: Prometheus query kubelet_volume_stats_used_bytes, by namespace and persistentvolumeclaim
```
