# Restore a CNPG database into a scratch cluster

This runbook proves that a CloudNativePG backup can be restored, without touching the live cluster. You copy one
cluster's backup settings into a throwaway namespace, recover a one-instance cluster there from the object store,
compare row counts with the source, then delete the namespace.

For an in-place restore that replaces a live cluster, use the `cnpg/restore` component instead (see
[the cnpg component README](../../kubernetes/components/cnpg/README.md) and the commented recovery patch in
`kubernetes/apps/self-hosted/turvis/ks.yaml`). That path deletes data. This one does not.

## How the backups work

Each cluster uses the `cnpg/backup` component (`kubernetes/components/cnpg/backup/`):

- An `ObjectStore` (`barmancloud.cnpg.io/v1`) named `postgres-<app>`, in the cluster's namespace. It holds the bucket
  path, the endpoint and the name of the Secret with the R2 keys (`<app>-cnpg-secret`).
- The Barman Cloud plugin archives WAL and takes base backups. The `serverName` is `postgres-<app>`, so every
  backup lives under `s3://<bucket>/postgres-<app>/`.
- A `ScheduledBackup` takes a base backup every day. Retention is 30 days.

| Cluster | Namespace | Notes |
| --- | --- | --- |
| `postgres-cluster` | `database` | Shared cluster, several databases |
| `postgres-immich` | `self-hosted` | vectorchord image, `shared_preload_libraries` |
| `postgres-slektly` | `self-hosted` | Own bucket |
| `postgres-turvis` | `self-hosted` | Own bucket in the EU jurisdiction, databases `turvis` and `keycloak` |

The plugin resolves an `ObjectStore` only in the namespace of the Cluster that uses it. A scratch cluster in another
namespace needs its own copy of the `ObjectStore` and of the two R2 keys. Steps 3 and 4 create both.

The scratch cluster has no `spec.plugins` section, so it never archives WAL and never applies a retention policy. It
only reads from the bucket. Do not add `spec.plugins` to it. If you did, its new timeline could be written into the
production archive.

## Before you start

- You need `kubectl` with admin access to the cluster and `jq`. In the repo's primary checkout, mise points
  `KUBECONFIG` at `./kubeconfig`.
- The scratch PVC is as large as the source's (`spec.storage.size`) and uses the same storage class. Check that the ZFS
  pool has room (see [storage inventory](../storage-inventory.md)).
- The scratch pod asks for the source's CPU, memory and hugepages. A large source can stay `Pending` on a busy node. If
  it does, wait or scale down something non-critical first.
- Never print secret values. The commands below copy Secret data with `jq` without showing it.

Set the variables once in the shell you use for every step:

```sh
src_ns=database               # self-hosted for immich, slektly, turvis
src=postgres-cluster          # the source Cluster
scratch=cnpg-restore-check    # throwaway namespace, must not exist yet
work="$(mktemp -d)"           # local folder for row counts
```

## 1. Check the backups

Look at the recovery window. `firstRecoverabilityPoint` appears only after a completed base backup. If it is missing,
there is nothing to restore yet.

```sh
kubectl -n "$src_ns" get objectstores.barmancloud.cnpg.io "$src" \
  -o jsonpath='{.status.serverRecoveryWindow}' | jq .
```

The output has one entry per server name, for example
`{"postgres-cluster": {"firstRecoverabilityPoint": "…", "lastSuccessfulBackupTime": "…"}}`.

List the base backups, newest last:

```sh
kubectl -n "$src_ns" get backups.postgresql.cnpg.io -o json \
  | jq -r --arg c "$src" '["NAME","PHASE","STOPPED","BACKUP_ID"],
      (.items | map(select(.spec.cluster.name == $c)) | sort_by(.status.stoppedAt // "")[]
       | [.metadata.name, .status.phase, .status.stoppedAt, .status.backupId]) | @tsv'

```

The plugin removes `Backup` objects whose backup is no longer in the bucket, so this list follows the object store. A
`failed` entry has its reason in `.status.error`.

To test a backup taken right now, start one and wait for it to finish:

```sh
kubectl -n "$src_ns" create -f - <<EOF
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  generateName: ${src}-restore-check-
spec:
  cluster:
    name: ${src}
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
EOF
kubectl -n "$src_ns" get backups.postgresql.cnpg.io -w   # wait for phase completed, then Ctrl-C
```

A manual `Backup` needs `method: plugin` and the plugin name. Without them it fails at once with "the cluster has no
backup section".

## 2. Read the source settings

These values come from the live Cluster, so the scratch cluster matches it: the same server name and image (same
Postgres major and extensions), and the same database and owner for the `-app` Secret.

```sh
server="$(kubectl -n "$src_ns" get clusters.postgresql.cnpg.io "$src" \
  -o jsonpath='{.spec.plugins[?(@.name=="barman-cloud.cloudnative-pg.io")].parameters.serverName}')"
server="${server:-$src}"
read -r db owner < <(kubectl -n "$src_ns" get clusters.postgresql.cnpg.io "$src" -o json \
  | jq -r '.spec.bootstrap | (.initdb // .recovery // {}) | "\(.database // "app") \(.owner // "app")"')
echo "server=$server db=$db owner=$owner"
```

Recovery without `database` and `owner` defaults both to `app`. The data still comes back, but the scratch cluster's
`-app` Secret then points at a database that may not exist.

## 3. Create the namespace and copy the R2 keys

```sh
kubectl create namespace "$scratch"
kubectl label namespace "$scratch" pod-security.kubernetes.io/enforce=baseline
```

Copy only the two keys the `ObjectStore` uses, into a Secret named `restore-s3`:

```sh
kubectl -n "$src_ns" get objectstores.barmancloud.cnpg.io "$src" -o json \
  | jq -r '.spec.configuration.s3Credentials
      | "\(.accessKeyId.name) \(.accessKeyId.key) \(.secretAccessKey.key)"' \
  | { read -r secret akey skey
      kubectl -n "$src_ns" get secret "$secret" -o json \
        | jq --arg ns "$scratch" --arg a "$akey" --arg s "$skey" '{
            apiVersion: "v1", kind: "Secret", type: "Opaque",
            metadata: {name: "restore-s3", namespace: $ns},
            data: (.data | with_entries(select(.key == $a or .key == $s)))}' \
        | kubectl apply -f -; }
kubectl -n "$scratch" get secret restore-s3 -o json | jq '.data | keys'
```

The last command must list two keys. These are the cluster's read-write R2 keys, so the namespace is deleted in step 7.

## 4. Copy the ObjectStore

The copy keeps the bucket path, the endpoint and the compression settings. It points at `restore-s3` and leaves out
the retention policy:

```sh
kubectl -n "$src_ns" get objectstores.barmancloud.cnpg.io "$src" -o json \
  | jq --arg ns "$scratch" '{
      apiVersion, kind,
      metadata: {name: "restore-source", namespace: $ns},
      spec: {configuration: (.spec.configuration
        | .s3Credentials.accessKeyId.name = "restore-s3"
        | .s3Credentials.secretAccessKey.name = "restore-s3")}}' \
  | kubectl apply -f -
```

## 5. Create the scratch cluster

The cluster runs one instance with the source's image, Postgres settings (including `shared_preload_libraries`),
storage and resources (including the hugepages limit this node needs). It recovers from `restore-source`:

```sh
kubectl -n "$src_ns" get clusters.postgresql.cnpg.io "$src" -o json \
  | jq --arg ns "$scratch" --arg server "$server" --arg db "$db" --arg owner "$owner" '{
      apiVersion, kind,
      metadata: {name: "restore-check", namespace: $ns},
      spec: {
        instances: 1,
        imageName: .spec.imageName,
        postgresql: .spec.postgresql,
        storage: .spec.storage,
        resources: .spec.resources,
        bootstrap: {recovery: {source: "source", database: $db, owner: $owner}},
        externalClusters: [{
          name: "source",
          plugin: {
            name: "barman-cloud.cloudnative-pg.io",
            parameters: {barmanObjectName: "restore-source", serverName: $server}}}]}}' \
  > "$work/cluster.json"
kubectl apply --dry-run=server -f "$work/cluster.json" && kubectl apply -f "$work/cluster.json"
```

By default, recovery uses the latest base backup and replays all archived WAL. For an earlier point, add a recovery
target to `bootstrap.recovery` in `$work/cluster.json` before applying it, with exactly one of:

- `"recoveryTarget": {"targetTime": "2026-01-31T02:00:00Z"}`: the time must be after `firstRecoverabilityPoint`.
- `"recoveryTarget": {"backupID": "<BACKUP_ID from step 1>", "targetImmediate": true}`: stop at the end of that base
  backup.

Follow the restore. The recovery job is `restore-check-1-full-recovery`, and the plugin sidecar there is
`plugin-barman-cloud`:

```sh
kubectl -n "$scratch" get pods -w        # Ctrl-C once restore-check-1 is Running
kubectl -n "$scratch" logs job/restore-check-1-full-recovery -c plugin-barman-cloud --tail=50
kubectl -n "$scratch" wait clusters.postgresql.cnpg.io/restore-check --for=condition=Ready --timeout=60m
```

If the job fails, read the logs above and `kubectl -n "$scratch" describe clusters.postgresql.cnpg.io restore-check`.
Common causes:

- A wrong `serverName`: "no target backup found".
- Missing R2 keys: an access denied error from `barman-cloud-restore`.
- A pod stuck `Pending` because of the hugepages or memory request.

## 6. Compare row counts

The SQL below counts the rows in every user table of one database (`count(*)`, not the planner's estimate). Run it for
each database on the source primary and on the scratch cluster, then compare.

```sh
cat > "$work/count.sql" <<'SQL'
SELECT format('%I.%I', schemaname, relname),
       (xpath('/row/c/text()', query_to_xml(
          format('SELECT count(*) AS c FROM %I.%I', schemaname, relname), false, true, '')))[1]::text
FROM pg_stat_user_tables
ORDER BY 1;
SQL

src_pod="$(kubectl -n "$src_ns" get clusters.postgresql.cnpg.io "$src" -o jsonpath='{.status.currentPrimary}')"
dst_pod="$(kubectl -n "$scratch" get clusters.postgresql.cnpg.io restore-check -o jsonpath='{.status.currentPrimary}')"

databases="$(kubectl -n "$src_ns" exec "$src_pod" -c postgres -- \
  psql -qAt -c "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1")"

if [ -z "$databases" ] || [ -z "$src_pod" ] || [ -z "$dst_pod" ]; then
  echo "!! empty database list or primary: stop here"
else
while IFS= read -r d; do
  for side in src dst; do
    if [ "$side" = src ]; then ns="$src_ns" pod="$src_pod"; else ns="$scratch" pod="$dst_pod"; fi
    kubectl -n "$ns" exec -i "$pod" -c postgres -- psql -qAtX -v ON_ERROR_STOP=1 -F ' ' -d "$d" -f - \
      < "$work/count.sql" > "$work/$side.$d.txt" || echo "!! $side: psql failed on database $d"
  done
  echo "== $d: $(wc -l < "$work/src.$d.txt") tables"
  diff -u "$work/src.$d.txt" "$work/dst.$d.txt" && echo "   counts match"
done <<< "$databases"
fi
```

`psql` runs as the `postgres` OS user over the local socket inside the `postgres` container, so no password is needed.
On a large database the source counts are full scans on the live primary. Run them outside busy hours.

How to read the result:

- The same tables with the same counts: the restore is good.
- A table missing on the scratch side, or a database where the scratch `psql` fails: the restore is incomplete. Keep
  the namespace and investigate.
- Different counts only on tables written after the recovery point: expected. WAL reaches the bucket at least every 5
  minutes, so a recovery to the latest point can lag the source by that much. With a `targetTime` or `backupID`, the
  source has moved on since then. Check that the scratch count fits the source's history (for example, a log table
  that only grows).

Then remove the local counts: `command rm -rf "$work"`.

## 7. Delete the scratch cluster

Deleting the namespace removes the Cluster, its PVC, the `ObjectStore` copy and the copied keys. The storage classes
use `reclaimPolicy: Delete`, so the ZFS volume goes too. The bucket is not touched.

```sh
kubectl delete namespace "$scratch" --wait --timeout=10m
kubectl get pv -o json \
  | jq -r --arg ns "$scratch" '.items[] | select(.spec.claimRef.namespace == $ns) | .metadata.name'
```

The second command must print nothing. If a PV is left (for example `Released` after a timeout), delete it by name
once you have checked that its `claimRef` names the scratch namespace.

If you took a manual `Backup` in step 1, you can keep it. Retention removes it from the bucket after 30 days, and the
plugin then removes the object.

## Roll back a Turvis pin

Use this when a Turvis pin shipped a migration, the new image is unusable and fixing forward is not possible. The
previous image cannot run on the migrated schema, so re-pinning it alone does not help. You restore the backup taken
before the pin into a new cluster, pin the old image back and point the app at the new cluster. The backup is named
`turvis-pre-<sha>`, where `<sha>` is the pin being rolled back.

`postgres-turvis` holds two databases, `turvis` and `keycloak`. Both roll back together.

### What you lose

Everything written after the backup is lost, in both databases: Turvis data, and Keycloak users, sessions and
changes. Before you start, export what you need from the running cluster (for example with `pg_dump` of the tables
in question, saved outside the repo). The export cannot be loaded into the restored database blindly, because the
schemas differ. Read it and re-enter what matters.

### What comes back

A restore brings back the old state of Keycloak's access records. This is a security matter, not only lost data:

- **Passwords.** Keycloak changes a password in place: the credential keeps its id, and gets a new secret and a new
  `created_date`. A password changed, revoked or leaked after the backup therefore comes back as the old hash. A
  person who reset a password after the backup can no longer sign in with the new one, and anyone who knew the old
  one can.
- **Identity provider links** removed after the backup come back.
- **Group role mappings** removed after the backup come back, so a group can have access again that you took away.

No script checks for this. You do it by hand, and public sign-in stays closed until you are done (step 7).

### Steps

Work from a branch and a PR for the Git changes. Do not print secret values. Keep the old cluster until step 8.

1. **Close public sign-in.** Take the public route or the sign-in entry point out of service, in the way the
   deployment already provides, and check from outside that it is closed. Do not reopen before step 7.
2. **Scale the app down.** Suspend the Kustomizations and HelmReleases of `turvis` and `turvis-keycloak`, then scale
   `turvis-web`, `turvis-scheduler` and `turvis-keycloak` to 0.
   Check that no pod holds a connection to `postgres-turvis-rw`. Export now what "What you lose" says you need.
3. **Find the backup.** Follow [step 1](#1-check-the-backups) for `postgres-turvis` in `self-hosted` and note the
   `BACKUP_ID` of the `turvis-pre-<sha>` backup (its `STOPPED` time is the backup time; write it down, step 7
   needs it).
4. **Restore into a new cluster.** Use the method of [steps 2 to 5](#2-read-the-source-settings), but create the
   cluster in `self-hosted` under a new name (for example `postgres-turvis-restored`), not in a scratch namespace:
   - recover from the existing `ObjectStore` `postgres-turvis` with `serverName: postgres-turvis`, with
     `recoveryTarget: {backupID: "<BACKUP_ID>", targetImmediate: true}` so it stops at the end of that backup, and
     `database: turvis`, `owner: turvis` (without them both default to `app`);
   - copy `imageName`, `postgresql`, `storage`, `resources` (including the hugepages limit) and `instances: 1`
     from the live cluster;
   - give it a **different** archive `serverName` if you add `spec.plugins` for backups. Reusing `postgres-turvis`
     would write a new timeline into the archive you are restoring from.
   Wait for `Ready`, then compare row counts as in [step 6](#6-compare-row-counts) against the backup's contents,
   and check that both `turvis` and `keycloak` exist.
5. **Pin the old image back and point the app at the new cluster.** In one PR: set the Turvis image to the previous
   pin, and change `POSTGRES_HOST` in the `turvis-web`, `turvis-scheduler` and Keycloak settings from
   `postgres-turvis-rw` to `<new-cluster>-rw`. The database secrets follow the cluster name (`<new-cluster>-app`),
   so update the references too. Render with `flux build kustomization … --dry-run` and check it, then merge and
   resume the suspended objects.
6. **Verify health.** The Turvis health endpoint answers, the scheduler runs, Keycloak starts and its realm loads,
   and the web log shows no migration running. Do this through the cluster service or a port-forward while public
   sign-in is still closed.
7. **Fix the access records, then reopen.** With the backup time from step 3:
   - reset the password of every account whose password was changed since that time, and of every account whose
     password may have leaked;
   - re-check the identity provider links of the realm and remove the ones removed since the backup;
   - re-check the group role mappings and remove the ones removed since the backup;
   - end all sessions of the realm.
   Only when this is done, reopen public sign-in.
8. **Clean up.** When the new cluster has run well for as long as you judge needed, delete the old cluster and its
   volume in a PR (the component's `prune` removes it). Until then, do not.

### Rolling the rollback back

Until step 8 the old cluster still exists, with its data up to the moment you scaled the app down. If the new
cluster turns out to be wrong, repeat steps 1 and 2, revert the PR of step 5 (old image, old `POSTGRES_HOST`), and
resume. The app then runs on the old cluster again, with the migration you wanted to leave. Anything written to the
new cluster after step 5 stays on the new cluster and is not merged back. Export it first if it matters.
After step 8 there is no old cluster. The only way back is another restore from the archive.
