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

Neither HelmRelease sets `driftDetection`, so resuming a Kustomization does not undo `kubectl scale`. Step 4 scales
back by hand.

A `dependsOn` chain would otherwise restart apps mid-restore. If an
app is scaled by KEDA, pause the ScaledObject with the pause annotation instead of scaling by hand. Confirm no pod
holds a connection:

```sh
primary=$(kubectl -n "$ns" get pod -l cnpg.io/cluster="$cluster",cnpg.io/instanceRole=primary -o name)
kubectl -n "$ns" exec "$primary" -c postgres -- psql -U postgres -Atc \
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
flux -n flux-system resume kustomization turvis-keycloak
kubectl -n "$ns" scale deploy turvis-keycloak --replicas=1   # or: flux reconcile hr turvis-keycloak --force
kubectl -n "$ns" rollout status deploy turvis-keycloak
flux -n flux-system resume kustomization turvis
kubectl -n "$ns" scale deploy turvis --replicas=1            # repeat for the scheduler Deployment
```

PR 1 changes nothing in `turvis-keycloak`, so resuming it runs no Helm upgrade and Keycloak stays at 0 until you scale
it. Its Kustomization has no `healthChecks`, so wait for the Keycloak rollout yourself before resuming and scaling
`turvis`. Check the app health endpoint and a login. Reset anything else you paused by hand (KEDA annotation); Flux
does not.

## 5. PR 3: restore `cnpg/backup` and the `initdb` patch

Once the cluster is Ready, open the last PR, **and merge it before anything else touches the database**:

- Put `../../../../components/cnpg/backup` back in `components`.
- Put the original `initdb` patch back, and keep the recovery patch as the commented block it was.

After the first successful bootstrap, `spec.bootstrap` is not read again, so this PR changes nothing on the running
cluster. It matters for the next rebuild: leaving `cnpg/restore` in place would silently restore an old backup the
next time the Cluster is recreated. PR 3 changes only bootstrap-time fields. To confirm, run `flux diff kustomization postgres-turvis --path kubernetes/apps/self-hosted/turvis/db` (it compares against the cluster) and expect no drift on the running Cluster. Check also that that the next
`ScheduledBackup` completes. The old timeline's WAL stays in the bucket until retention removes it.

## 6. Afterwards

- Re-run the new release's migration only once a forward fix exists; keep the one-way image pin out of Renovate's
  reach until then.
- Tell users who signed up or changed data after the target time. That data is gone.
- Record the incident and the target time in the PR body of PR 3.

## Rollback of the rollback

Before step 3 the old data is still there: revert PR 2 **and PR 1** (the old image pin), so the image matches the
migrated schema again, then resume in order: the database Kustomization first, then Keycloak, then the app. Reverting
only PR 2 would start the old image on the migrated schema. With PR 1 reverted the `turvis` HelmRelease matches the
live release, so resuming runs no upgrade: scale Keycloak back to 1 and wait for it to be Ready, then scale `turvis`
web and scheduler back to 1, as in step 4.

After step 3 the old volume is deleted. The manual `Backup` from "What to know first" brings it back. The bucket's WAL
alone does too, but only with `recoveryTarget.targetTLI` set to the original timeline: the restored cluster archives
to the same `serverName` on a new timeline, and recovery follows the latest timeline by default. Do this before
retention removes the old timeline's WAL.
