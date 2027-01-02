# Backups: which volumes are covered

The table records cluster backup coverage, rebuildable volumes and data that needs verification outside the cluster.

Every persistent volume in the cluster is either backed up or listed here with the reason it is not. A new PVC-backed app
gets one of the first three patterns below, or a row in the table.

How each kind is covered:

- **VolSync, shared component** (`kubernetes/components/volsync`): the app's `ks.yaml` lists the component and
  sets `APP` (and `VOLSYNC_CAPACITY`, `VOLSYNC_PUID`/`VOLSYNC_PGID` where the defaults do not fit). The component
  creates the claim, a ReplicationDestination (restore on first create) and two restic ReplicationSources: local
  at 03:00 and the remote copy at 03:30 (Europe/Oslo), with ZFS snapshots as the copy method. 52 apps use it.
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
  The fleet-hooks receiver's `postgres-fleet-hooks` backs up to the shared postgres bucket the same way.
  To prove a backup restores, without touching the live cluster, follow
  [Restore a CNPG database into a scratch cluster](runbooks/restore-cnpg.md).
- **Not backed up, on purpose:** caches and scratch, rebuilt by the app; NFS volumes, which live on the NAS and
  are not VolSync's concern (the NAS owns their backup).

To restore an app's volume from VolSync, follow the [VolSync app restore runbook](runbooks/restore-volsync.md).

Control-plane state is covered by the [Talos etcd snapshot](runbooks/restore-etcd.md), with daily encrypted uploads to R2 and 14-day expiration.

After restoring `postgres-turvis` or regenerating `turvis-scheduler-db`, restart web first. Its migration
runner sets the scheduler login password from the Secret's `password` key. Once web is healthy,
restart the scheduler and verify a successful job pass. Migration 0118 revoked job permissions from
the web login, so rolling back the scheduler image alone cannot restore those jobs.

## Coverage

| Volume | Namespace | Kind | Covered by |
| --- | --- | --- | --- |
| One claim per app, 52 apps | various | config / state | VolSync, shared component |
| `gatus` | observability | state (SQLite status history) | VolSync, sources only |
| `mkfd` | self-hosted | FreshRSS feed-filter configurations | VolSync, sources only |
| `immich-pet-tagger` | self-hosted | Pet Tagger application data | VolSync, sources only |
| `storage-loki-0` | observability | logs | VolSync, sources only |
| `immich-photos` | self-hosted | photos, NFS | NFS, outside VolSync (backup is the NAS's concern, not verified here) |
| `*-cache` (radarr, radarr-4k, sonarr, sonarr-4k, tautulli, jellyseerr, maintainerr, jellyfin) | downloads, self-hosted | cache | Not backed up: cache the app rebuilds |
| `immich-ml-cache` | self-hosted | cache (model downloads) | Not backed up: re-downloaded |
| `turvis-garage` | self-hosted | demo photos | Nightly `rclone copy` to R2 (`turvis/photos-backup`), not VolSync |
| Prometheus and Alertmanager volumes | observability | metrics, 14 days of retention | Not backed up: short-lived, rebuilt by scraping |
| `builders-work` | builders | CI scratch | Not backed up: rebuildable |
| `arc-docker-work` | actions-runners-docker | CI scratch | Not backed up: rebuildable |
| `runner-cache` (zot) | runner-cache | registry cache | Not backed up: rebuildable |
| `trivy-java-db` | security | vulnerability DB cache | Not backed up: rebuildable |
| `config` (Pi-hole StatefulSet) | network | config | Not backed up: settings are declared in Git |
| CNPG clusters | database and app namespaces | databases | Barman Cloud plugin |
| NFS mounts (downloads, media, plex-courses, plex-music-videos) | downloads | media | NFS, outside VolSync (backup is the NAS's concern, not verified here) |

## App state outside cluster PVCs

| App | State location | Covered by |
| --- | --- | --- |
| Authentik | CloudNativePG and Git blueprints | Barman Cloud and Git |
| Afterword, Joplin, Slektly, Umami | CloudNativePG | Barman Cloud |
| Homepage | Git-backed ConfigMaps | Git |
| Draw.io | Client-managed diagram files | Client storage |
| Nextcloud, Home Assistant, Zigbee2MQTT | External services reached through Kubernetes routes | External backup ownership, not yet verified: [#1904](https://github.com/TorStava/home-ops/issues/1904) |

The Immich photo library (`immich-photos`) is mounted from the NAS; there is no app-data claim. The old direct VolSync manifest is disabled in the
app's Kustomize resources. Confirm the NAS snapshot policy covers the photo dataset and check the
latest successful snapshot and any configured replication; that check is tracked in
[#1904](https://github.com/TorStava/home-ops/issues/1904). Immich's database is covered by Barman Cloud.

## VolSync alerts

Three alerts in `volsync-prometheusrule.yaml` (`kube-prometheus-stack`) watch the ReplicationSources. They read
kube-state-metrics series built from each ReplicationSource's spec, metadata and status
(`volsync_replicationsource_*`, defined in the `customResourceState` block of the kube-prometheus-stack
HelmRelease). The mover alert also reads the `volsync-src-*` pod phase (`kube_pod_status_phase`). The stale and never-synced alerts skip sources
without `spec.trigger.schedule` (manual triggers).

| Alert | Fires when | Severity |
| --- | --- | --- |
| `VolSyncMoverFailing` | the mover result is `Failed`, or a `volsync-src-*` pod keeps failing, for 30 minutes | warning |
| `VolSyncBackupStale` | a scheduled source's last completed sync is over 26 hours old (for 15 minutes) | critical |
| `VolSyncNeverSynced` | a scheduled source created over 48 hours ago has never completed a sync (for 15 minutes) | warning |

`VolSyncBackupStale` needs a `status.lastSyncTime`, so a source that never synced is invisible to it;
`VolSyncNeverSynced` covers that case and ages the source from its creation time. What to check:

1. `kubectl -n <ns> describe replicationsource <name>`: `status.latestMoverStatus` holds the mover's last log lines.
2. The `volsync-src-<name>-*` pod's logs. A restic "repository is already locked" (a stale lock, for example after
   a reboot killed the mover) clears when `spec.restic.unlock` is set to a new string; the next sync removes it.
3. For a source that never synced: the restic secret (`<app>-volsync-local-secret` or `<app>-volsync-remote-secret`) exists and its
   ExternalSecret is synced, and the snapshot class and source claim exist.
4. The VolSync controller logs in `volsync-system`.

Fixtures: `scripts/tests/volsync-alerts.yaml` (see [alert rule tests](alert-rule-tests.md)).

## Adding sources to an existing claim

1. Add `../../../../components/volsync/sources` and a dependency on `volsync` to the app's Flux Kustomization.
   Set `APP` to the claim name and match `VOLSYNC_PUID`, `VOLSYNC_PGID` and the ZFS record size to the workload
   and claim. Use a separate Flux Kustomization for an additional claim when the app already uses `APP`.
2. After the first scheduled runs, check each source's last sync, Successful mover result, and new restic
   snapshot. For this rollout, check `mkfd-local`, `mkfd-remote`, `immich-pet-tagger-local` and
   `immich-pet-tagger-remote` in `self-hosted`. Check that `VolSyncMoverFailing` and `VolSyncNeverSynced` (a
   source whose first backup never succeeds; `VolSyncBackupStale` cannot see it) stay clear for those sources,
   and `VolSyncBackupStale` after the first sync.
