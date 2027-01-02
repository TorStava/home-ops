---
paths:
  - "kubernetes/components/cnpg/**"
  - "kubernetes/components/dragonfly/**"
  - "kubernetes/components/volsync/**"
  - "kubernetes/apps/database/**"
  - "kubernetes/apps/volsync-system/**"
---

# Database and backup lessons

- CNPG `parameters` must be strings (`'"100"'`). Recovery without `database` and `owner` defaults both to `app`, so the new cluster's `-app` Secret points at an empty database.
- On a node with hugepages enabled, give Postgres pods a matching hugepages limit.
- A `ScheduledBackup` with `immediate` applied together with `spec.plugins` starts on the old pod, without the sidecar: CNPG marks it failed and never retries. Apply the plugin first, then the schedule.
- A manual CNPG `Backup` on a cluster that archives through the barman-cloud plugin needs `spec.method: plugin` and `spec.pluginConfiguration.name: barman-cloud.cloudnative-pg.io`. Without them it fails at once with "the cluster has no backup section". Wait for `completed` before a pre-deploy merge.
- `firstRecoverabilityPoint` appears only after a completed base backup. Check it before a destructive step.
- An ExternalSecret template maps provider fields to Secret keys, so the Secret never holds the provider's field names. Providers differ in how they treat `remoteRef.property` (some return the whole item): probe with `dataFrom` extract and a template that prints only lengths.
- Dragonfly operator replication uses the admin port with no password; setting a master auth variable makes AUTH fail and the rolling update waits on replica sync forever, silently. Verify after merge that an unauthenticated `PING` returns `NOAUTH`.
- An app that takes a password only inside a URI may log the URI in full at start: grep its source before you hand it one.
- VolSync reports a snapshot count at or above the previous one as Successful: check the count first. A "no users yet" claim must be re-checked in the database before a delete.
- Walk the after-merge list of a backup change against a live sibling, not only the diff. A stale-branch revert can drop a backup change: diff the paths.
- A bound PVC cannot take the component's `dataSourceRef`: for an app with an existing claim use the sources-only pattern (gatus, loki), see `docs/backups.md`.
- The Barman Cloud plugin resolves an `ObjectStore` only in the Cluster's own namespace: a restore in another namespace needs a copy of the store and its keys. Leave `spec.plugins` off a scratch restore so it never archives or prunes into the source's path (`docs/runbooks/restore-cnpg.md`).
- CNPG deletes a completed recovery Job during reconciliation: stream every pod of the Job (label `job-name=<cluster>-1-full-recovery`, container `full-recovery`) to its own file, starting before the resume (`kubectl logs -f job/<name>` follows only the first pod, and the Job retries failed pods), and wait for the old Job to be gone before recreating a Cluster of the same name. `last_archived_wal` does not prove a given segment is in the archive (the plugin archives in parallel): list that exact segment in the bucket and check `pg_wal/archive_status` has no `.ready` file. Keep backup ids and recovery targets out of Git in a public repo: a hand-made ConfigMap through `substituteFrom` (`docs/runbooks/turvis-cnpg-rollback.md`).
- A Barman Cloud WAL object is `<segment>` plus the ObjectStore's compression suffix (`.bz2` here); `<segment>.<offset>.backup` is a backup history file with the same prefix: match the exact name. A point-in-time restore brings back Keycloak access removed after the target, and Loki has no success events (`docs/logs.md`): export the access tables before deleting and diff the restored database against them (`turvis-cnpg-rollback.md`, `access-check`).
