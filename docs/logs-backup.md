# Logs: backup of Loki's volume

The 50Gi volume of Loki (`storage-loki-0`, the StatefulSet's own claim) is backed up with VolSync, local and
remote, like the other apps: `loki-local` at 03:00 and `loki-remote` at 03:30, 14 daily kept (the local copy
also keeps 24 hourly), restic, ZFS snapshot as copy method. The restic repositories are `volsync/loki` on both sides.
They show up in the Homepage "Backups" card and the Grafana VolSync dashboard like the others.

It uses the shared component's secrets and ReplicationSources from `kubernetes/components/volsync`
(see `kubernetes/apps/observability/loki/app/kustomization.yaml`) but not its `pvc.yaml` or
ReplicationDestination: that component creates a claim named after the app and restores into it,
while Loki's claim is created by the StatefulSet and must not be replaced. The mover runs as UID/GID 10001, as Loki does.

The snapshot is taken while Loki runs: it holds the WAL, so Loki replays what was not flushed to chunks on start.

## Restore test

Scratch objects, none committed, all in `observability`. Use the local repository; swap `loki-volsync-remote-secret` to test the R2 copy too.

1. Scratch volume and the restore of the latest backup into it (`copyMethod: Direct` writes straight into the claim, so `storage-loki-0` is never touched):
   ```sh
   kubectl -n observability apply -f - <<'YAML'
   apiVersion: v1
   kind: PersistentVolumeClaim
   metadata:
     name: loki-restore-test
   spec:
     accessModes: [ReadWriteOnce]
     storageClassName: openebs-zfs-128k
     resources:
       requests:
         storage: 20Gi
   ---
   apiVersion: volsync.backube/v1alpha1
   kind: ReplicationDestination
   metadata:
     name: loki-restore-test
   spec:
     trigger:
       manual: restore-test-1
     restic:
       repository: loki-volsync-local-secret
       copyMethod: Direct
       destinationPVC: loki-restore-test
       cacheStorageClassName: openebs-zfs-128k
       cacheAccessModes: [ReadWriteOnce]
       cacheCapacity: 8Gi
       moverSecurityContext: {runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001}
       enableFileDeletion: true
       cleanupCachePVC: true
   YAML
   kubectl -n observability get replicationdestination loki-restore-test -w   # wait for lastSyncTime
   ```
2. Throwaway Loki on the restored volume. It has its own minimal config: no memberlist (it must not join the live ring), no compactor retention (it must not delete anything), no caches:
   ```sh
   kubectl -n observability apply -f - <<'YAML'
   apiVersion: v1
   kind: ConfigMap
   metadata:
     name: loki-restore-test
   data:
     config.yaml: |
       auth_enabled: false
       server:
         http_listen_port: 3100
         grpc_listen_port: 9095
       common:
         path_prefix: /var/loki
         replication_factor: 1
         ring:
           kvstore:
             store: inmemory
         storage:
           filesystem:
             chunks_directory: /var/loki/chunks
             rules_directory: /var/loki/rules
       schema_config:
         configs:
           - from: "2024-04-01"
             store: tsdb
             object_store: filesystem
             schema: v13
             index:
               prefix: loki_index_
               period: 24h
       ingester:
         wal:
           flush_on_shutdown: true
   ---
   apiVersion: v1
   kind: Pod
   metadata:
     name: loki-restore-test
   spec:
     securityContext: {runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001, runAsNonRoot: true}
     containers:
       - name: loki
         image: docker.io/grafana/loki:3.7.10   # same version as the chart (appVersion of 21.3.1)
         args: [-config.file=/etc/loki/config.yaml, -target=all]
         ports: [{containerPort: 3100}]
         volumeMounts:
           - {name: data, mountPath: /var/loki}
           - {name: config, mountPath: /etc/loki}
           - {name: tmp, mountPath: /tmp}
     volumes:
       - {name: data, persistentVolumeClaim: {claimName: loki-restore-test}}
       - {name: config, configMap: {name: loki-restore-test}}
       - {name: tmp, emptyDir: {}}
   YAML
   kubectl -n observability port-forward pod/loki-restore-test 3517:3100
   ```
3. Find a Slektly line from a day you know (pick a day after #931 was deployed: older lines carry only `job`/`service_name`, not `app`; and older than a few hours, so it is in chunks, not only the WAL):
   ```sh
   curl -sG localhost:3517/loki/api/v1/query_range \
     --data-urlencode 'query={namespace="self-hosted", app="slektly"}' \
     --data-urlencode "start=$(date -d '<day> 00:00' +%s)000000000" \
     --data-urlencode "end=$(date -d '<day> 23:59' +%s)000000000" --data-urlencode limit=5 | jq '.data.result[].values'
   ```
   Expect lines from that day. `curl -sG localhost:3517/loki/api/v1/labels --data-urlencode "start=<same start as the query>"` should list (without `start` only the last 6 h are searched, and the restored data ends at about 03:00) `namespace, pod, container, app`.
4. Clean up: `kubectl -n observability delete pod/loki-restore-test cm/loki-restore-test replicationdestination/loki-restore-test pvc/loki-restore-test`.

A real restore into the live volume overwrites `storage-loki-0` (`enableFileDeletion` makes it irreversible), so:

1. Stop Flux and Helm putting Loki back mid-restore: `flux -n observability suspend ks loki` and `flux -n observability suspend hr loki`.
2. Snapshot the volume first (class `openebs-zfs`):
   ```sh
   kubectl -n observability apply -f - <<'YAML'
   apiVersion: snapshot.storage.k8s.io/v1
   kind: VolumeSnapshot
   metadata:
     name: storage-loki-0-before-restore
   spec:
     volumeSnapshotClassName: openebs-zfs
     source:
       persistentVolumeClaimName: storage-loki-0
   YAML
   ```
3. `kubectl -n observability scale sts/loki --replicas=0`, then restore into the claim:
   ```sh
   kubectl -n observability apply -f - <<'YAML'
   apiVersion: volsync.backube/v1alpha1
   kind: ReplicationDestination
   metadata:
     name: loki-restore-live
   spec:
     trigger:
       manual: restore-live-1
     restic:
       repository: loki-volsync-local-secret
       copyMethod: Direct
       destinationPVC: storage-loki-0
       cacheStorageClassName: openebs-zfs-128k
       cacheAccessModes: [ReadWriteOnce]
       cacheCapacity: 8Gi
       moverSecurityContext: {runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001}
       enableFileDeletion: true
       cleanupCachePVC: true
   YAML
   ```
4. When `lastSyncTime` is set: delete `replicationdestination/loki-restore-live`, then `kubectl -n observability scale sts/loki --replicas=1`, then `flux -n observability resume hr loki` and `flux -n observability resume ks loki`.
