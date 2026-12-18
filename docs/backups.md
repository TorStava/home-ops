# Backups: which volumes are covered

Every persistent volume in the cluster is either backed up or listed here with the reason it is not. A new
PVC-backed app gets one of the first three rows' patterns, or a row in the table below.

How each kind is covered:

- **VolSync, shared component** (`kubernetes/components/volsync`): the app's `ks.yaml` lists the component and
  sets `APP` (and `VOLSYNC_CAPACITY`, `VOLSYNC_PUID`/`VOLSYNC_PGID` where the defaults do not fit). The component
  creates the claim, a ReplicationDestination (restore on first create) and two restic ReplicationSources: local
  at 03:00 and the remote copy at 03:30 (Europe/Oslo), ZFS snapshot as copy method. 48 apps use it.
- **VolSync, sources only** (Loki, Gatus): the app's own claim is kept and only the secrets and ReplicationSources
  are taken from the component, with `sourcePVC` patched. Use this when the claim already exists and holds data:
  a PVC's `dataSourceRef` cannot change after it is bound, so adopting the full component would mean deleting and
  restoring the claim. See `docs/logs-backup.md` for Loki's variant.
- **Database backup:** CloudNativePG clusters back up to object storage with the Barman Cloud plugin, not with VolSync.
  Two alerts watch them (`cnpg-prometheusrule.yaml` in `kube-prometheus-stack`): `CNPGBackupStale` (no completed base
  backup for 36 hours) and `CNPGWalArchiveFailing` (WAL archive failures for 30 minutes). Next to them,
  `DatabaseFailedBackup` and `LastFailedArchiveTime` live in the `cnpg` app. Unit tests: `tests/promtool/run.sh`
  (needs Docker and `yq`); extend `tests/promtool/*.test.yaml` when you change an expression.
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
| One claim per app, 48 apps | various | config / state | VolSync, shared component |
| `gatus` | observability | state (SQLite status history) | VolSync, sources only (added with this page) |
| `storage-loki-0` | observability | logs | VolSync, sources only |
| `immich` (app data) | self-hosted | state | VolSync (`immich/immich/volsync.yaml`) |
| `immich-photos` | self-hosted | photos, NFS | NFS, outside VolSync (backup is the NAS's concern, not verified here) |
| `*-cache` (radarr, radarr-4k, sonarr, sonarr-4k, tautulli, jellyseerr, maintainerr, calibre-web-automated, jellyfin) | downloads, self-hosted | cache | Not backed up: cache the app rebuilds |
| `immich-ml-cache` | self-hosted | cache (model downloads) | Not backed up: re-downloaded |
| `turvis-garage` | self-hosted | demo photos | Nightly `rclone copy` to R2 (`turvis/photos-backup`), not VolSync |
| Prometheus and Alertmanager volumes | observability | metrics, 14 days of retention | Not backed up: short-lived, rebuilt by scraping |
| `config` (Pi-hole StatefulSet) | network | config | Not backed up: settings are declared in Git |
| CNPG clusters | database and app namespaces | databases | Barman Cloud plugin |
| NFS mounts (downloads, media, plex-courses) | downloads | media | NFS, outside VolSync (backup is the NAS's concern, not verified here) |

## Open gaps

Volumes that hold state and are in neither group. They are listed rather than changed here, because adopting
VolSync on a bound claim needs the sources-only pattern above and a decision per app:

- `mkfd` (freshrss): feed-filter configs, 1Gi. The `freshrss` app is covered but this second claim is not.
- `immich-pet-tagger` (immich): 10Gi `/data` volume of the pet-tagger. Its content (generated state or
  re-creatable) needs the owner's call.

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

## Adding the sources to an existing claim

1. In the app's `kustomization.yaml`, add the three component resources and the `sourcePVC` patch as in
   `kubernetes/apps/observability/gatus/app/kustomization.yaml`.
2. In `ks.yaml`, add `dependsOn: volsync` and set `VOLSYNC_PUID` / `VOLSYNC_PGID` to the pod's user.
3. After merge, check that the first ReplicationSource succeeds:
   `kubectl -n <ns> get replicationsource <app>-local <app>-remote` (a first run is due at the next 03:00 or
   03:30; trigger it earlier by setting `spec.trigger.manual`). Check the snapshot count, not only "Successful".
