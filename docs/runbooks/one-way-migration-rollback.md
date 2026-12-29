# Roll back an app after a one-way database migration

Some app releases run a migration that the previous image cannot undo (new columns, functions, grants, triggers).
Re-pinning the old image alone then fails or misbehaves. The way back is to restore the app's Postgres cluster from
its Barman Cloud backup to a point before the migration, and re-pin the previous image. Every change goes through Git,
one PR at a time. Turvis (`postgres-turvis`, Kustomization `turvis`) is the worked example; the pattern fits any app
with its own cluster that uses `cnpg/backup`.

This path **deletes the live data** written after the recovery point. Use it only when forward-fixing is worse. To
rehearse without touching anything, use the [CNPG scratch restore](restore-cnpg.md).

## What to know first

- **The Keycloak database shares the cluster.** `postgres-turvis` holds both the `turvis` and the `keycloak`
  databases. A restore rolls both back to the same point: Keycloak sessions, users and clients created after it are
  lost. `turvis-keycloak` therefore stays down for the whole procedure.
- **An existing Cluster does not re-bootstrap.** CNPG reads `spec.bootstrap` only when it creates the first instance.
  Switching the component in Git changes nothing on a running cluster. You must delete the Cluster and its volume (by
  hand, step 3) so Flux recreates it from the backup.
- **Pick a `recoveryTarget`.** Without one, recovery replays all archived WAL up to the end, which includes the
  migration. Set `recoveryTarget.targetTime` (RFC 3339, UTC) to a moment before the migration started, taken from the
  migration job log or the deploy time. `targetTime` needs a base backup older than it: check
  `firstRecoverabilityPoint` in the `ObjectStore` recovery window (step 0).
- **Ordering matters.** Flux must not reconcile the app Kustomizations while the database is gone. Suspend first,
  restore, check the cluster is Ready, only then resume.
- **A manual `Backup` first.** If the current state is worth keeping for forensics, take an on-demand `Backup`
  (`spec.method: plugin`, `spec.pluginConfiguration.name: barman-cloud.cloudnative-pg.io`) before step 3 and wait for
  `completed`.

Variables used below (adjust per app):

```sh
ns=self-hosted
cluster=postgres-turvis
ks_db=postgres-turvis
ks_apps="turvis turvis-keycloak"   # every Kustomization that dependsOn the database
```

## 0. Check the backup

```sh
kubectl -n "$ns" get objectstores.barmancloud.cnpg.io "$cluster" -o jsonpath='{.status.serverRecoveryWindow}' | jq .
kubectl -n "$ns" get cluster "$cluster" -o json | jq '.status.conditions[] | select(.type=="ContinuousArchiving")'
```

The output has one entry per server name. With the barman-cloud plugin the recovery window is on the `ObjectStore`,
not on the Cluster. `firstRecoverabilityPoint` must be earlier than your target time, and `ContinuousArchiving` must be `True`. If not,
stop: there is nothing to restore to.

## 1. Stop the app, then PR 1: re-pin the previous image

Suspend first (below), so the old image does not start on the migrated schema when PR 1 merges. In one PR, before anything is deleted:

- Re-pin the previous app image (web and scheduler) in `app/helmrelease.yaml` to its last good tag and digest.
- Do not edit `ks.yaml` for the database yet.

Suspend the app Kustomizations so nothing runs against the database, scale the workloads to zero, then merge PR 1 (the suspended Kustomizations apply it on resume):

```sh
for k in $ks_apps; do flux -n flux-system suspend kustomization "$k"; done
kubectl -n "$ns" scale deploy -l 'app.kubernetes.io/name in (turvis,turvis-keycloak)' --replicas=0   # adjust the selector
```

A `dependsOn` chain would otherwise restart apps mid-restore. If an
app is scaled by KEDA, pause the ScaledObject with the pause annotation instead of scaling by hand. Confirm no pod
holds a connection:

```sh
kubectl -n "$ns" exec "${cluster}-1" -c postgres -- psql -U postgres -Atc \
  "select datname, count(*) from pg_stat_activity where datname in ('turvis','keycloak') group by 1"
```

## 2. PR 2: switch the database Kustomization to `cnpg/restore`

In `kubernetes/apps/self-hosted/turvis/ks.yaml`, in the `postgres-turvis` Kustomization:

1. Replace `../../../../components/cnpg/backup` with `../../../../components/cnpg/restore`. The restore component
   includes the backup component, so the `ObjectStore` and `ScheduledBackup` stay.
2. Replace the `initdb` patch with the recovery patch. `database` and `owner` are required: without them CNPG names
   both `app` and the `-app` Secret points at an empty database.

   ```yaml
   - target:
       kind: Cluster
     patch: |-
       apiVersion: postgresql.cnpg.io/v1
       kind: Cluster
       metadata:
         name: not-used
       spec:
         bootstrap:
           recovery:
             database: turvis
             owner: turvis
             recoveryTarget:
               targetTime: '2026-01-01T12:00:00Z'   # before the migration, UTC
   ```

3. The recovery source reads `serverName: postgres-<app>` from the same bucket. The restored cluster archives to that
   same path on a new timeline; CNPG refuses to archive into a non-empty path unless the cluster carries
   `cnpg.io/skipEmptyWalArchiveCheck`, which the backup component sets.

Run the repo checks (`flux-local test`, and `kubectl apply --dry-run=server` on the rendered Cluster, see
[CLAUDE.md](../../CLAUDE.md)) and merge. Flux applies it, but the running Cluster is unchanged.

## 3. Delete the old cluster and recreate it from the backup

Suspend the database Kustomization so Flux does not race the deletion, delete the Cluster and its volumes, then resume:

```sh
flux -n flux-system suspend kustomization "$ks_db"
kubectl -n "$ns" delete cluster "$cluster" --wait=true
kubectl -n "$ns" delete pvc -l cnpg.io/cluster="$cluster" --wait=true   # data PVC (and WAL PVC, if any)
flux -n flux-system resume kustomization "$ks_db"
flux -n flux-system reconcile kustomization "$ks_db" --with-source
```

Watch the recovery job, then the cluster:

```sh
kubectl -n "$ns" get pods -l cnpg.io/cluster="$cluster" -w
kubectl -n "$ns" get cluster "$cluster" -o jsonpath='{.status.phase}{"\n"}'
```

Wait for `Cluster in healthy state` and condition `Ready=True`. Check the data before going on: the migration marker
(for Turvis, the latest row in the migrations table) must be the one before the bad migration, and the `keycloak`
database must exist.

## 4. Resume the apps

The previous image is already pinned (PR 1). Resume:

```sh
for k in turvis-keycloak turvis; do flux -n flux-system resume kustomization "$k"; done
```

Resume Keycloak first; the app dependsOn it. Check the app health endpoint and a login. Reset anything you scaled or
paused by hand (replicas, KEDA annotation) if Flux does not do it.

## 5. PR 3: restore `cnpg/backup` and the `initdb` patch

Once the cluster is Ready, open the last PR, **and merge it before anything else touches the database**:

- Put `../../../../components/cnpg/backup` back in `components`.
- Put the original `initdb` patch back, and keep the recovery patch as the commented block it was.

After the first successful bootstrap, `spec.bootstrap` is not read again, so this PR changes nothing on the running
cluster. It matters for the next rebuild: leaving `cnpg/restore` in place would silently restore an old backup the
next time the Cluster is recreated. Confirm Flux shows no drift (`flux-local diff kustomization`) and that the next
`ScheduledBackup` completes. The old timeline's WAL stays in the bucket until retention removes it.

## 6. Afterwards

- Re-run the new release's migration only once a forward fix exists; keep the one-way image pin out of Renovate's
  reach until then.
- Tell users who signed up or changed data after the target time. That data is gone.
- Record the incident and the target time in the PR body of PR 3.

## Rollback of the rollback

Before step 3 the old data is still there: revert PR 2 **and PR 1** (the old image pin), so the image matches the
migrated schema again, then resume in order: the database Kustomization first, then Keycloak, then the app. Reverting
only PR 2 would start the old image on the migrated schema. After step 3 the old volume is deleted.
Only the manual `Backup` from "What to know first", or the bucket's WAL on the original timeline, brings it back.
