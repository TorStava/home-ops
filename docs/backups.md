# Backups: which volumes are covered

The table records cluster backup coverage, rebuildable volumes and data that needs verification outside the cluster.

How each kind is covered:

- **VolSync, shared component** (`kubernetes/components/volsync`): the app's `ks.yaml` lists the component and
  sets `APP` (and `VOLSYNC_CAPACITY`, `VOLSYNC_PUID`/`VOLSYNC_PGID` where the defaults do not fit). The component
  creates the claim, a ReplicationDestination (restore on first create) and two restic ReplicationSources: local
  at 03:00 and the remote copy at 03:30, with ZFS snapshots as the copy method.
- **VolSync, sources only** (`kubernetes/components/volsync/sources`): adds the same scheduled sources and
  repository credentials to an existing claim. Set `APP` to the claim name. Loki and Gatus use the earlier
  sources-only pattern and patch `sourcePVC`. Use this when the claim already exists and holds data:
  a PVC's `dataSourceRef` cannot change after it is bound, so adopting the full component would mean deleting and
  restoring the claim. See [Loki backups](logs-backup.md) for Loki's variant.
- **Database backup:** CloudNativePG clusters back up to object storage with the Barman Cloud plugin, not with VolSync.
  Two alerts watch them (`cnpg-prometheusrule.yaml` in `kube-prometheus-stack`): `CNPGBackupStale` (no completed base
  backup for 36 hours) and `CNPGWalArchiveFailing` (WAL archive failures for 30 minutes). Next to them,
  `DatabaseFailedBackup` and `LastFailedArchiveTime` live in the `cnpg` app. Unit tests: `tests/promtool/run.sh`
  (needs Docker and `yq`); extend `tests/promtool/*.test.yaml` when you change an expression.
- **Rebuildable data:** apps recreate caches and scratch data. The NAS owns backup for its NFS exports.

Control-plane state is covered by the [Talos etcd snapshot](runbooks/restore-etcd.md), with daily encrypted uploads to R2 and 14-day expiration.

After restoring `postgres-turvis` or regenerating `turvis-scheduler-db`, restart web first. Its migration
runner sets the scheduler login password from the Secret's `password` key. Once web is healthy,
restart the scheduler and verify a successful job pass. Migration 0118 revoked job permissions from
the web login, so rolling back the scheduler image alone cannot restore those jobs.

## Coverage

| Volume | Namespace | Kind | Covered by |
| --- | --- | --- | --- |
| One claim per app using the full component | various | config / state | VolSync, shared component |
| `gatus` | observability | state (SQLite status history) | VolSync, sources only |
| `mkfd` | self-hosted | FreshRSS feed-filter configurations | VolSync, sources only |
| `immich-pet-tagger` | self-hosted | Pet Tagger application data | VolSync, sources only |
| `storage-loki-0` | observability | logs | VolSync, sources only |
| `immich-photos` | self-hosted | photos, NFS | NAS-side backup requires operator verification |
| `*-cache` (radarr, radarr-4k, sonarr, sonarr-4k, tautulli, jellyseerr, maintainerr, calibre-web-automated, jellyfin) | downloads, self-hosted | cache | Not backed up: cache the app rebuilds |
| `immich-ml-cache` | self-hosted | cache (model downloads) | Not backed up: re-downloaded |
| `turvis-garage` | self-hosted | demo photos | Nightly `rclone copy` to R2 (`turvis/photos-backup`), not VolSync |
| Prometheus and Alertmanager volumes | observability | metrics, 14 days of retention | Not backed up: short-lived, rebuilt by scraping |
| `config` (Pi-hole StatefulSet) | network | config | Not backed up: settings are declared in Git |
| CNPG clusters | database and app namespaces | databases | Barman Cloud plugin |
| NFS mounts (downloads, media, plex-courses) | downloads | media | NFS, outside VolSync (backup is the NAS's concern, not verified here) |

## App state outside cluster PVCs

| App | State location | Covered by |
| --- | --- | --- |
| Authentik | CloudNativePG and Git blueprints | Barman Cloud and Git |
| Afterword, Joplin, Slektly, Umami | CloudNativePG | Barman Cloud |
| Homepage | Git-backed ConfigMaps | Git |
| Draw.io | Client-managed diagram files | Client storage |
| Nextcloud, Home Assistant, Zigbee2MQTT | External services reached through Kubernetes routes | External backup ownership. Verify retention and recovery with the service operator. |

The Immich photo library is mounted from the NAS. The old direct VolSync manifest is disabled in the
app's Kustomize resources. Confirm the NAS snapshot policy covers the photo dataset and check the
latest successful snapshot and any configured replication. Immich's database is covered by Barman Cloud.

## Adding sources to an existing claim

1. Add `../../../../components/volsync/sources` and a dependency on `volsync` to the app's Flux Kustomization.
   Set `APP` to the claim name and match `VOLSYNC_PUID`, `VOLSYNC_PGID` and the ZFS record size to the workload
   and claim. Use a separate Flux Kustomization for an additional claim when the app already uses `APP`.
2. After the first scheduled runs, check each source's last sync, Successful mover result, and new restic
   snapshot. For this rollout, check `mkfd-local`, `mkfd-remote`, `immich-pet-tagger-local` and
   `immich-pet-tagger-remote` in `self-hosted`. Check that `VolSyncMoverFailing` and `VolSyncBackupStale`
   stay clear for those sources.
