# Music Assistant namespace migration

**Hold.** The running instance has one ready host-networked replica. Its
`/data` mount contains nonempty database and JSON files on a bound 5 GiB
OpenEBS ZFS ReadWriteOnce claim. The separate NFS `/media` mount stays in
place, and `/tmp` is ephemeral. A namespace change requires a new claim
and a verified restore while the original claim is still available.

## Preparation

1. Use the node-exporter namespace pattern with enforce, warn and audit set
   to privileged. Follow #1023 and #1051 for the `cluster-apps` namespace
   patch and SSA ownership handoff. Confirm that `cluster-apps` owns the
   namespace and PSA labels and that app inventories omit the Namespace.
2. Stage only the destination namespace and restore prerequisites. Keep
   the destination workload, LoadBalancer, HTTPRoute and backup sources
   absent. Recreate the VolSync ExternalSecrets through the existing
   ClusterSecretStore. Keep `APP=music-assistant` so the generated local
   and remote repository paths still point at the existing backups.
3. Rehearse a restore from a listed local restic snapshot into a disposable
   claim in the destination namespace. Check actual restore output, restored
   files, SQLite integrity and ownership for UID/GID 1000. Record the time
   for the restore and claim binding. Discard the rehearsal claim before
   creating the final claim.

## Cutover

1. Require an approved maintenance window and a tested rollback. Keep the
   source PVC and its Flux inventory intact. Use a staged GitOps revision
   that keeps the source reconciler from reversing the shutdown or pruning
   that claim. Stop the Deployment and wait for all its Pods to exit.
2. Trigger a unique manual backup on the old local ReplicationSource using
   the repo's `volsync:snapshot` task with `app=music-assistant`,
   `ns=self-hosted`, `repo=local` and the operator’s cluster context. Confirm the corresponding manual
   sync completed and list the new restic snapshot. Record its ID and
   timestamp. Pause the old local and remote backup sources before the
   destination can write to either repository.
3. Set the new ReplicationDestination to the local repository, a fresh
   manual trigger and `restic.restoreAsOf` at an inclusive cutoff that
   selects the confirmed final snapshot. Verify the selected snapshot in
   the mover output. The destination uses Snapshot copy mode with the
   OpenEBS ZFS snapshot class. Create the new 5 GiB ReadWriteOnce PVC with
   the destination as its data source. Require a fresh successful copy,
   a destination VolumeSnapshot ready to use, and a Bound PVC. Check the
   restored database, configuration and permissions before starting the app.
   Check the repository first because VolSync can report success when no
   eligible snapshot exists.
4. Remove the old HTTPRoute and LoadBalancer while retaining the old PVC.
   Confirm there are zero old Pods and that Cilium has released the old
   Service's IP before creating the new workload and Service. Keep the
   existing `lbipam.cilium.io/ips` annotation, TCP ports 8095 and 8097,
   and hostname expression. Move the CiliumNetworkPolicy with the app.
5. Verify one ready Pod, the expected address, an Accepted/ResolvedRefs
   internal HTTPS route, DNS resolution, Homepage discovery, mDNS/device
   discovery and playback. Enable the destination backup sources only
   after confirming the source backup writers are stopped.

Downtime runs from stopping the old Pod through the final backup, restore,
claim binding, IP and route handoff, and playback check. Set the window
and rollback deadline from the rehearsal and measured handoff times.
There is no measured outage duration yet.

Before accepting writes on the new instance, rollback consists of stopping
the destination, releasing its IP, and resuming the old workload, route,
Service and backup schedule on the retained PVC. After accepting writes,
take a fresh backup and plan a reverse restore to preserve the new state.
Retire the old claim only after validation and explicit approval. Baseline
enforcement in `self-hosted` belongs to a later change after live checks.
