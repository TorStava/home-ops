# Maintainerr upgrades

Maintainerr stores its database and application state in `/opt/data` on
the `downloads/maintainerr` PVC. The shared VolSync component backs up
that claim through the `maintainerr-local` and `maintainerr-remote`
ReplicationSources.

## Before upgrading

Suspend the Maintainerr HelmRelease and stop its Deployment. Wait for
the pod to exit so SQLite has no active writer. Verify a recent successful
remote VolSync backup and take a fresh snapshot of the stopped app's PVC.

```sh
kubectl apply -f - <<'YAML'
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: maintainerr-pre-upgrade
  namespace: downloads
spec:
  volumeSnapshotClassName: openebs-zfs
  source:
    persistentVolumeClaimName: maintainerr
YAML
kubectl -n downloads wait --for=jsonpath='{.status.readyToUse}'=true \
  volumesnapshot/maintainerr-pre-upgrade --timeout=5m
```

Use a unique snapshot name for each upgrade. Keep the snapshot through
rollout validation because the snapshot class deletes the underlying
snapshot when its VolumeSnapshot is deleted. Resume the HelmRelease
after Flux has picked up the upgrade. Check startup logs, readiness,
settings, rules, collections and integrations.

## Rollback

Keep the app stopped and reconciliation suspended while restoring.
Provision a new PVC from the snapshot using a `VolumeSnapshot`
`dataSource` in the same namespace and the original storage class, access
mode and capacity. Point the rollback HelmRelease's `config.existingClaim`
at the restored PVC and pin the previous image. Resume reconciliation
only once both changes are ready. If the replacement PVC stays in use,
update the VolSync sources to cover it.

Maintainerr 2.27.0 applies pending TypeORM migrations on startup,
including schema changes and deletion of empty rules. Use the snapshot
to roll back to 2.19.0. The project GHCR package also publishes 2.19.0.

Plan 3.x in a separate change. The 3.0 multi-media-server schema is
incompatible with 2.x and the release consolidates Overseerr and
Jellyseerr into a Seerr integration. Review the target version's release
notes and rehearse the upgrade on a restored copy with production media
services isolated. Before production rollout, take a fresh snapshot and
remote backup of the full `/opt/data` PVC. Save the working 2.x image pin
and deployment configuration with the backup record. Rollback requires
restoring the pre-3.x data before starting 2.x.
[Maintainerr 3.0 release notes](https://github.com/Maintainerr/Maintainerr/releases/tag/v3.0.0)
