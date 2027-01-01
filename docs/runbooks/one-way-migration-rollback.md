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
  hand, step 5) so Flux recreates it from the backup.
- **Pick a `recoveryTarget`, then prove it.** Without one, recovery replays all archived WAL up to the end, which
  includes the migration. Set `recoveryTarget.targetTime` (RFC 3339, UTC) to a moment before the migration started,
  taken from the migration job log or the deploy time. The recovery window and `ContinuousArchiving=True` do not show
  that archived WAL reaches that time: if WAL runs out first, PostgreSQL stops with "recovery ended before configured
  recovery target was reached" and the cluster never comes up. Step 1 restores the exact target into a scratch
  namespace before anything live is touched.
- **Everything that runs is stopped.** Every Kustomization in this procedure lives in `self-hosted`, not
  `flux-system`. A Flux CLI call with the wrong `-n` reports the object missing and still exits 0, so every command
  below passes `-n "$ns"` and step 2 checks `spec.suspend` on the objects. The HelmReleases are suspended too: a
  suspended Kustomization does not stop a HelmRelease's own upgrade, retry or remediation.
- **A manual `Backup` and the timeline before deletion.** WAL alone cannot rebuild a deleted volume; it needs a base
  backup on the same timeline. Step 5 takes an on-demand `Backup` of the live cluster, records its id and the current
  timeline, and waits for the last WAL segment to be archived, before anything is deleted.

Variables used below (adjust per app):

```sh
ns=self-hosted
cluster=postgres-turvis
ks_db=postgres-turvis
ks_apps="turvis turvis-keycloak"            # every Kustomization that dependsOn the database
hr_apps="turvis turvis-keycloak"            # their HelmReleases
deploys="turvis-web turvis-scheduler turvis-keycloak"   # every Deployment that connects to the database
ks_file=kubernetes/apps/self-hosted/turvis/ks.yaml
db_path=kubernetes/apps/self-hosted/turvis/db
target='2026-01-01T12:00:00Z'               # before the migration, UTC
work="$(mktemp -d)"
```

The `turvis` HelmRelease renders two Deployments, `turvis-web` and `turvis-scheduler` (app-template names each
controller `<release>-<controller>`); there is no Deployment named `turvis`. `turvis-keycloak` has one, of the same
name.

## 0. Check the backup

```sh
kubectl -n "$ns" get objectstores.barmancloud.cnpg.io "$cluster" -o jsonpath='{.status.serverRecoveryWindow}' | jq .
kubectl -n "$ns" get cluster "$cluster" -o json | jq '.status.conditions[] | select(.type=="ContinuousArchiving")'
```

The output has one entry per server name. With the barman-cloud plugin the recovery window is on the `ObjectStore`,
not on the Cluster. `firstRecoverabilityPoint` must be earlier than `$target`, and `ContinuousArchiving` must be
`True`. If not, stop: there is nothing to restore to. Both are necessary, not sufficient: step 1 is the proof.

## 1. Prove the target with a scratch restore

Follow the [CNPG scratch restore](restore-cnpg.md) with `src_ns="$ns"` and `src="$cluster"`, and in its step 5 add
`"recoveryTarget": {"targetTime": "<$target>"}` to `bootstrap.recovery` in `$work/cluster.json` before applying it.
That runbook copies the R2 keys and the `ObjectStore` into a throwaway namespace and leaves `spec.plugins` off, so the
scratch cluster only reads the bucket.

Run it in a **separate terminal or a subshell** (`( … )`), not in this shell. It sets its own `work="$(mktemp -d)"`,
its step 6 ends with `rm -rf "$work"`, and its row-count loop leaves `ns` pointing at the scratch namespace, which its
step 7 deletes. In this shell that would leave `$work` gone and `$ns` wrong: step 2 would run
`flux -n cnpg-restore-check suspend`, which exits 0 and suspends nothing. If you did run it here, re-run the variables
block above before step 2.

Use the same `targetTime` that steps 4 and 5 will use. A restore to a base backup (`backupID` with `targetImmediate`)
replays no WAL past the end of that backup, so it does not prove that archived WAL reaches a later `targetTime`.

The target is proven when:

- `restore-check` reaches `Ready` (PostgreSQL aborts recovery instead if archived WAL ends before the target), and the
  recovery job log has a `recovery stopping before commit of transaction …, time …` line (or `… abort of …`), with a
  time just after `$target`. "recovery ended before configured recovery target was reached" means WAL ran out; no
  stop line at all means the target was not used. Either one fails the check:

  ```sh
  kubectl -n "$scratch" logs job/restore-check-1-full-recovery -c full-recovery | grep -iE 'recovery (stopping|ended|target)'
  ```

- on the scratch primary, the latest row in the `turvis` migrations table is the one **before** the bad migration,
  and the `keycloak` database exists with its tables (the row count step there lists both).

If either fails, pick another target or stop: nothing live has changed. Delete the scratch namespace (its step 7)
either way before you go on.

## 2. Stop the apps

Suspend the app Kustomizations and their HelmReleases, so neither Flux nor a pending Helm upgrade or remediation
starts a workload against the database:

```sh
for k in $ks_apps; do flux -n "$ns" suspend kustomization "$k"; done
for h in $hr_apps; do flux -n "$ns" suspend helmrelease "$h"; done
for k in $ks_apps; do
  [ "$(kubectl -n "$ns" get kustomizations.kustomize.toolkit.fluxcd.io "$k" -o jsonpath='{.spec.suspend}')" = true ] \
    || echo "!! Kustomization $k is not suspended: stop"
done
for h in $hr_apps; do
  [ "$(kubectl -n "$ns" get helmreleases.helm.toolkit.fluxcd.io "$h" -o jsonpath='{.spec.suspend}')" = true ] \
    || echo "!! HelmRelease $h is not suspended: stop"
  echo "$h: $(helm -n "$ns" status "$h" -o json | jq -r .info.status)"
done
```

Suspending does not cancel a Helm operation already running. Each release must report `deployed` (or `failed`); while
one says `pending-upgrade`, `pending-install` or `pending-rollback`, wait and run the last loop again.

Then scale every Deployment to zero and check that nothing runs:

```sh
for d in $deploys; do kubectl -n "$ns" scale deploy "$d" --replicas=0; done
kubectl -n "$ns" get deploy $deploys
kubectl -n "$ns" get pods -l 'app.kubernetes.io/instance in (turvis,turvis-keycloak)'   # must list nothing
```

Neither HelmRelease sets `driftDetection`, so a resume that runs no Helm upgrade does not undo `kubectl scale`. A Helm
upgrade does: the `turvis` HelmRelease sets no `replicas`, so the PR 1 upgrade in step 7 would set both Deployments back
to 1 and start them. PR 1 therefore pins `replicas: 0` on both controllers; step 7 checks the images, then scales by
hand. An app scaled by KEDA would undo a plain scale: annotate its ScaledObject with
`autoscaling.keda.sh/paused-replicas: "0"` instead (the plain pause annotation keeps the current replica count), check
that the Deployment shows `0/0`, and remove the annotation in step 7. Turvis has no ScaledObject.

Confirm no pod holds a connection:

```sh
primary=$(kubectl -n "$ns" get pod -l cnpg.io/cluster="$cluster",cnpg.io/instanceRole=primary -o name)
kubectl -n "$ns" exec "$primary" -c postgres -- psql -U postgres -Atc \
  "select datname, count(*) from pg_stat_activity where datname in ('turvis','keycloak') group by 1"
```

It must print nothing. A row means a client still connects: find it before step 5.

## 3. PR 1: re-pin the previous image, without automatic rollback

In one PR, before anything is deleted, in `kubernetes/apps/self-hosted/turvis/app/helmrelease.yaml`:

- Re-pin the previous app image (web and scheduler) to its last good tag and digest.
- Set `replicas: 0` on both controllers (`controllers.web` and `controllers.scheduler`). Without it the chart's default
  of 1 applies, and the upgrade in step 7 starts `turvis-web` (which migrates) and the scheduler before you can check
  the images. Step 8 removes it.
- Set `upgrade.remediation.retries: 0`. With the usual `3`, a failed downgrade would make Flux
  [roll back](https://fluxcd.io/flux/components/helm/helmreleases/#upgrade-remediation) to the one-way release, whose
  web pod then runs its migration against the restored database. Step 8 puts `3` back once the downgrade has run.
- Do not edit `ks.yaml` for the database yet.

Merge it. The suspended Kustomization and HelmRelease apply it only when step 7 resumes them.

## 4. PR 2: switch the database Kustomization to `cnpg/restore`

In `kubernetes/apps/self-hosted/turvis/ks.yaml`, in the `postgres-turvis` Kustomization:

1. Replace `../../../../components/cnpg/backup` with `../../../../components/cnpg/restore`. The restore component
   includes the backup component, so the `ObjectStore` and `ScheduledBackup` stay.
2. Replace the `initdb` patch with the recovery patch, with the target proven in step 1. `database` and `owner` are
   required: without them CNPG names both `app` and the `-app` Secret points at an empty database.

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
               targetTime: '2026-01-01T12:00:00Z'   # = $target, proven in step 1
   ```

3. The recovery source reads `serverName: postgres-<app>` from the same bucket. The restored cluster archives to that
   same path on a new timeline; CNPG refuses to archive into a non-empty path unless the cluster carries
   `cnpg.io/skipEmptyWalArchiveCheck`, which the backup component sets.

Run the repo checks (`flux-local test`, see [CLAUDE.md](../../CLAUDE.md)). Then validate the change against the live
Cluster as Flux would apply it: server-side, as `kustomize-controller`. A client-side dry run keeps the live `initdb`
next to `recovery`, which CNPG rejects, so it proves nothing:

```sh
flux build kustomization "$ks_db" -n "$ns" --path "$db_path" --kustomization-file "$ks_file" \
  | yq 'select(.kind == "Cluster")' > "$work/cluster.yaml"
kubectl apply --server-side --field-manager=kustomize-controller --dry-run=server -f "$work/cluster.yaml"
```

`flux build` without `--dry-run` queries the cluster API but does not read the live `cluster-secrets`: the local
`ks.yaml` has no `substituteFrom` (`cluster-apps` patches it in only on the live object), so variables render null.
That is harmless for the Cluster, which holds no substituted value. If the dry run reports a field conflict with another manager, read which fields it names before adding
`--force-conflicts`.

Merge. Merging does not mean Flux has applied the new `postgres-turvis` spec: `cluster-apps` applies `ks.yaml` on its
own interval. Until it has, resuming the database Kustomization would recreate the Cluster from the old spec, with
`initdb`, as an empty database. Make it apply now and check the live spec:

```sh
flux -n flux-system reconcile kustomization cluster-apps --with-source
kubectl -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io cluster-apps -o jsonpath='{.status.lastAppliedRevision}{"\n"}'
git rev-parse origin/main    # after git fetch: the same commit
kubectl -n "$ns" get kustomizations.kustomize.toolkit.fluxcd.io "$ks_db" -o json \
  | jq -r '.spec.components[], (.spec.patches[].patch | select(test("initdb:|recovery:")))'
```

The output must name `components/cnpg/restore` and show the recovery patch with `targetTime` equal to `$target`, and
no `initdb` patch. Do not go on until it does. The running Cluster is unchanged by this.

## 5. Delete the old cluster and recreate it from the backup

Suspend the database Kustomization so Flux does not race the deletion, and check it:

```sh
flux -n "$ns" suspend kustomization "$ks_db"
[ "$(kubectl -n "$ns" get kustomizations.kustomize.toolkit.fluxcd.io "$ks_db" -o jsonpath='{.spec.suspend}')" = true ] \
  || echo "!! $ks_db is not suspended: stop"
```

Record what a way back needs (see "Rollback of the rollback"): the current timeline, a completed base backup of the
current state, and the last WAL segment in the archive.

```sh
orig_tli=$(kubectl -n "$ns" get cluster "$cluster" -o jsonpath='{.status.timelineID}'); echo "timeline $orig_tli"
kubectl -n "$ns" create -f - <<EOF
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  name: ${cluster}-before-rollback
spec:
  cluster:
    name: ${cluster}
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
EOF
kubectl -n "$ns" get backups.postgresql.cnpg.io "${cluster}-before-rollback" -w   # wait for completed, then Ctrl-C
kubectl -n "$ns" get backups.postgresql.cnpg.io "${cluster}-before-rollback" -o jsonpath='{.status.backupId}{"\n"}'

primary=$(kubectl -n "$ns" get pod -l cnpg.io/cluster="$cluster",cnpg.io/instanceRole=primary -o name)
kubectl -n "$ns" exec "$primary" -c postgres -- psql -U postgres -Atc "select pg_walfile_name(pg_switch_wal())"
kubectl -n "$ns" exec "$primary" -c postgres -- psql -U postgres -Atc \
  "select last_archived_wal, last_failed_wal from pg_stat_archiver"
```

Write the timeline and the backup id into the PR body of PR 3. Run the last command again until `last_archived_wal`
is at or past the segment the switch printed. A `failed` backup or a WAL segment that does not arrive: stop here; the
old volume is still there.

Then delete the Cluster and its volumes, resume, and reconcile:

```sh
kubectl -n "$ns" delete cluster "$cluster" --wait=true
kubectl -n "$ns" delete pvc -l cnpg.io/cluster="$cluster" --wait=true   # data PVC (and WAL PVC, if any)
flux -n "$ns" resume kustomization "$ks_db"
flux -n "$ns" reconcile kustomization "$ks_db" --with-source
```

Watch the recovery job, then the cluster:

```sh
kubectl -n "$ns" get pods -l cnpg.io/cluster="$cluster" -w
kubectl -n "$ns" get cluster "$cluster" -o jsonpath='{.status.phase}{"\n"}'
kubectl -n "$ns" get cluster "$cluster" -o json | jq '.spec.bootstrap.recovery.recoveryTarget'
```

Wait for `Cluster in healthy state` and condition `Ready=True`, and check that the recovery target is `$target`.
Check the data before going on: the migration marker (for Turvis, the latest row in the migrations table) must be
the one before the bad migration, as in step 1, and the `keycloak` database must exist.

## 6. PR 3: restore `cnpg/backup` and the `initdb` patch

Once the cluster is Ready, and **before step 7 starts any app**, open and merge the last database PR:

- Put `../../../../components/cnpg/backup` back in `components`.
- Put the original `initdb` patch back, and keep the recovery patch as the commented block it was.
- In the PR body: the incident, `$target`, and the original timeline and backup id from step 5.

After the first successful bootstrap, `spec.bootstrap` is not read again, so this PR changes nothing on the running
cluster. It matters for the next rebuild: leaving `cnpg/restore` in place would silently restore an old backup the
next time the Cluster is recreated. Before merging, compare with the live objects:

```sh
flux build kustomization "$ks_db" -n "$ns" --path "$db_path" --kustomization-file "$ks_file" \
  | yq 'select(.kind == "Cluster")' \
  | kubectl diff --server-side --field-manager=kustomize-controller -f -
```

Only the Cluster is diffed. `flux diff kustomization` renders from the local `ks.yaml`, which has no
`substituteFrom`, so the `ObjectStore` `endpointURL` renders null and always shows as a change: that is a render
artefact, not a finding. Expect changes only under the Cluster's `spec.bootstrap` (recovery back to `initdb`) and
`spec.externalClusters`. Anything else (storage, image): stop and find out why. After the merge, check that the next
`ScheduledBackup` completes. The old timeline's WAL stays in the bucket until retention removes it.

## 7. Resume the apps

Keycloak first. PR 1 changes nothing in `turvis-keycloak`, so its reconcile runs no Helm upgrade and it stays at 0
until you scale it. Its Kustomization has no `healthChecks`, so wait for the rollout yourself:

```sh
flux -n "$ns" resume kustomization turvis-keycloak
flux -n "$ns" resume helmrelease turvis-keycloak
kubectl -n "$ns" scale deploy turvis-keycloak --replicas=1
kubectl -n "$ns" rollout status deploy turvis-keycloak --timeout=15m
```

Then Turvis. The `turvis` Kustomization has neither `wait` nor `healthChecks`, and its Deployments still hold the
one-way image until Helm upgrades them: scaling before the upgrade would start that image and rerun its migration on
the restored database. Resuming the HelmRelease runs the upgrade to the PR 1 values, which pin the old image and
`replicas: 0`, so the upgrade starts no pod. Resume, check that both Deployments are at 0 with the PR 1 images, then
scale:

```sh
flux -n "$ns" resume kustomization turvis
flux -n "$ns" resume helmrelease turvis     # runs the upgrade to the PR 1 values and waits for it
helm -n "$ns" status turvis -o json | jq -r '.info.status'   # deployed
for d in turvis-web turvis-scheduler; do
  echo "$d replicas=$(kubectl -n "$ns" get deploy "$d" -o jsonpath='{.spec.replicas}')"
  kubectl -n "$ns" get deploy "$d" -o json \
    | jq -r '.spec.template.spec | [(.initContainers // [])[], .containers[]] | .[] | "  \(.name) \(.image)"'
done
```

Both must show `replicas=0`, and every image must be the tag and digest PR 1 pinned. A Deployment above 0, a one-way
digest left on either Deployment, or a release that is not `deployed`: stop, scale that Deployment to 0, and find out
why before anything starts. If both are right, start web (it migrates, which on the old image is a no-op) and then the scheduler:

```sh
kubectl -n "$ns" scale deploy turvis-web --replicas=1
kubectl -n "$ns" rollout status deploy turvis-web --timeout=10m
kubectl -n "$ns" scale deploy turvis-scheduler --replicas=1
kubectl -n "$ns" rollout status deploy turvis-scheduler --timeout=10m
```

Check the app health endpoint and a login. Reset anything else you paused by hand (a KEDA annotation); Flux does not.
Until PR 4 removes `replicas: 0`, any Helm upgrade of `turvis` can scale both Deployments back to 0; scale them again
as above.

## 8. Afterwards

- PR 4: put `upgrade.remediation.retries: 3` back in the `turvis` HelmRelease and remove `replicas: 0` from both
  controllers (the chart default of 1 then matches the live count), once the downgraded release has run without
  trouble.
- Re-run the new release's migration only once a forward fix exists; keep the one-way image pin out of Renovate's
  reach until then.
- Tell users who signed up or changed data after the target time. That data is gone.

## Rollback of the rollback

**Before step 5 deletes anything**, the old data is still there. Revert PR 2 **and PR 1** (the old image pin and the
remediation setting), so the image matches the migrated schema again. Reverting only PR 2 would start the old image on
the migrated schema. Reconcile `cluster-apps` with `--with-source` and check the live `postgres-turvis` spec names
`cnpg/backup` again, as in step 4. Then resume in order, with `-n "$ns"`: the database Kustomization if it is
suspended, then Keycloak as in step 7, then the `turvis` Kustomization and HelmRelease. With PR 1 reverted the
`turvis` HelmRelease matches the live release, so the reconcile runs no upgrade; check the images as in step 7, then
scale `turvis-web` and `turvis-scheduler` back to 1.

**After step 5** the old volume is gone. The way back is a second restore, to the end of the original timeline:

Everything written on the restored timeline (after step 7 of the first pass) is **lost** in this second restore. Step 5
of the second pass takes a backup of that timeline first: it is the only copy, so keep it until you are sure.

1. Stop the apps again (step 2).
2. A PR that reverts PR 1 (the one-way image goes back, with `retries: 0` and `replicas: 0` re-added if PR 4 already
   merged) and, in `postgres-turvis`, puts `cnpg/restore` back with a recovery patch that **drops the earlier `targetTime`** and
   instead sets the base backup and timeline recorded in step 5:

   ```yaml
   recoveryTarget:
     backupID: <backup id from step 5>
     targetTLI: '<original timeline from step 5>'
   ```

   Without `targetTLI`, recovery follows the latest timeline, which is now the restored cluster's. With it and no
   other target, recovery replays the original timeline's archived WAL to its end. Prove it first with a scratch
   restore (step 1, in a separate terminal or subshell, same `recoveryTarget`), but with these pass rules, because a restore to the end of the timeline
   logs no `recovery stopping before commit` line and has no "before the bad migration" row: `restore-check` is
   `Ready`; the recovery log has `archive recovery complete` and no `recovery ended before configured recovery target
   was reached`; the newest `turvis` migrations row is the one-way migration; and the `keycloak` database exists.
3. Steps 4 to 7 again: check the live spec, record the current timeline and take a backup, delete and recreate,
   restore `cnpg/backup` and `initdb`, then resume the apps on the migrated schema with the one-way image.
4. Step 8 again: PR 4 puts `retries: 3` back and removes `replicas: 0`.

Do this before retention (30 days) removes the old timeline's WAL and the step 5 backup.
