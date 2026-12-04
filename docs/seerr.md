# Seerr migration and rollback

Seerr automatically migrates the Jellyseerr configuration on first startup.
The migration is one-way: retain a pre-migration snapshot and a recent
successful VolSync backup. The `downloads/jellyseerr` PVC contains the
configuration; the cache is on a separate PVC.
The VolSync backup movers use UID/GID 1000, matching the Seerr image.

## Before merging the migration

Verify a recent successful remote VolSync backup. Suspend the Jellyseerr
HelmRelease, scale its Deployment to zero and wait for its pod to exit so
the database has no active writer. Then snapshot the configuration PVC:

```sh
kubectl apply -f - <<'YAML'
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: jellyseerr-pre-seerr
  namespace: downloads
spec:
  volumeSnapshotClassName: openebs-zfs
  source:
    persistentVolumeClaimName: jellyseerr
YAML
kubectl -n downloads wait --for=jsonpath='{.status.readyToUse}'=true \
  volumesnapshot/jellyseerr-pre-seerr --timeout=5m
```

Keep the snapshot through validation. After merge and Flux reconciliation,
resume the HelmRelease and check startup logs, login, requests, and the
Radarr and Sonarr connections. The new image uses UID/GID 1000; if existing
files are not group writable, correct their permissions before restarting.

## Rollback

Stop the app and suspend its HelmRelease. Restore the snapshot into a fresh
PVC in the same namespace with the original storage class, capacity and
access mode. Point `config.existingClaim` at that claim and pin the original
`ghcr.io/fallenbagel/jellyseerr:2.7.3@sha256:9cc9e9ee6cd5cf5a23feb45c37742ba34cfd6314d81d259cddb373a97ac92cdd`
image before resuming. If the restored PVC remains in use, update the
VolSync sources to back it up. Do not start 2.7.3 on migrated data.

See the [upstream migration guide](https://github.com/seerr-team/seerr/blob/v3.5.2/docs/migration-guide.mdx).
