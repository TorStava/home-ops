# Restore a CNPG database

This runbook has two parts. Steps 1 to 7 prove that a CloudNativePG backup can be restored, without touching the
live cluster: you copy one cluster's backup settings into a throwaway namespace, recover a one-instance cluster there
from the object store, compare row counts with the source, then delete the namespace.
[Roll back a Turvis pin](#roll-back-a-turvis-pin) is different: it restores a backup into a new production cluster
and moves Turvis onto it, so it changes live data.

For an in-place restore that replaces a live cluster, use the `cnpg/restore` component instead (see
[the cnpg component README](../../kubernetes/components/cnpg/README.md) and the commented recovery patch in
`kubernetes/apps/self-hosted/turvis/ks.yaml`). That path deletes data. The scratch restore of steps 1 to 7 does not.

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

This section changes production. Use it when a Turvis pin shipped a migration, the new image is unusable and fixing
forward is not possible. The previous image cannot run on the migrated schema, so re-pinning it alone does not help.
You restore the backup taken before the pin into a new, Flux-managed cluster, pin the old images back and point the
app at the new cluster. The backup is named `turvis-pre-<sha>`, where `<sha>` is the pin being rolled back.

`postgres-turvis` holds two databases, `turvis` and `keycloak`. Both roll back together.

Why a new cluster and not the in-place `cnpg/restore` path that the `postgres-turvis` comment in
`kubernetes/apps/self-hosted/turvis/ks.yaml` describes: in place, the live cluster and its volume are deleted before
the restore, so there is nothing to go back to if the restore is wrong. The base Cluster also carries
`cnpg.io/skipEmptyWalArchiveCheck: enabled`, so a restored cluster with the same name archives its new timeline into
the path it restores from. A new cluster with its own name has its own archive path and keeps the old cluster until
step 9.

### What you lose

Everything written after the backup is lost, in both databases: Turvis data, and Keycloak users, sessions and
changes. Step 4 exports what you need from the old cluster. The export cannot be loaded into the restored database
blindly, because the schemas differ. Read it and re-enter what matters.

Outside the database:

- **Bilder.** A bilde uploaded after the backup still has its files in the Garage bucket, but no row. The
  scheduler's bilde sweep lists the bucket and removes files that no row names once they are older than its grace
  period (60 minutes), so it deletes those files on its first run. A bilde deleted after the backup comes back as a
  row whose files are gone; the sweep reports such rows and never deletes them. The nightly `turvis-photos-backup`
  copy (`turvis/photos-backup/helmrelease.yaml`) never deletes, so it may still hold the files of both.
- **E-post.** An e-post that was queued at the backup time and sent afterwards is `queued` again in the restored
  `email_log`. The scheduler's e-post queue sweep then sends it a second time (or fails it, if it has been queued for
  more than a day). Mail sent after the backup leaves no record in the restored database.

The scheduler therefore stays at 0 from step 5 until step 8.

### What comes back

A restore brings back the old state of Keycloak's and Turvis's access records. This is a security matter, not only
lost data:

- **Passwords.** Keycloak changes a password in place: the credential keeps its id, and gets a new secret and a new
  `created_date`. A password changed, revoked or leaked after the backup therefore comes back as the old hash. A
  person who reset a password after the backup can no longer sign in with the new one, and anyone who knew the old
  one can.
- **Users.** A user deleted after the backup comes back. A user disabled after the backup comes back enabled.
- **Identity provider links** removed after the backup come back.
- **Role mappings.** Direct role mappings of a user, and group role mappings, removed after the backup come back.
- **Group memberships** removed after the backup come back, with the access of the group.
- **Turvis access.** Company memberships (`memberships`) and platform admins (`platform_admins`) removed after the
  backup come back, and so do Turvis sessions (`sessions`) ended after it.

The restored database has none of this history. Only the old cluster does, and it survives until step 9. Step 4 reads
it there and step 7 compares. No script does this for you. Public sign-in stays closed until step 7 is done.

### Before you start

- Work from a branch and a PR for every Git change below. Flux applies `main`, and resuming a suspended object
  reapplies what is in Git: a route deleted by hand, or a Deployment scaled by hand, comes back on the next reconcile.
- Keep the old cluster until step 9. Do not print secret values.
- The exports and comparison files hold user names and ids. Keep them in a private local folder, never in the repo,
  an issue or a PR, and delete them at the end.

Set these once, in the bash shell you use for every step:

```sh
set +H
ns=self-hosted
old=postgres-turvis
new=postgres-turvis-r1        # the new cluster; a second attempt takes a new name (r2)
work="$(mktemp -d)"           # private: exports and comparisons
primary() { kubectl -n "$ns" get clusters.postgresql.cnpg.io "$1" -o jsonpath='{.status.currentPrimary}'; }
# q <cluster> <database> [psql args] < file.sql : read-only queries as the postgres OS user
q() { c="$1" d="$2"; shift 2
      kubectl -n "$ns" exec -i "$(primary "$c")" -c postgres -- \
        psql -qAtX -v ON_ERROR_STOP=1 -F ' ' -d "$d" "$@" -f -; }
```

### Steps

1. **Close public sign-in, in Git.** Two routes attach Turvis to the `external` gateway (listener `https-turvis`):
   `route.app` of the `turvis` HelmRelease (`turvis/app/helmrelease.yaml`, the app host) and `route.app` of the
   `turvis-keycloak` HelmRelease (`turvis/keycloak/helmrelease.yaml`, the auth host). In a PR, set
   `enabled: false` on both and leave their `parentRefs` as they are, so `scripts/external-routes.allowlist` and the
   external-routes check stay unchanged. The Keycloak `route.admin` (internal gateway, LAN only) stays, step 7 needs
   it. The `turvis-apex` redirect stays too; it only points at the closed app host. Merge, then check from outside
   that both hosts answer 404 from the gateway. The two Gatus external checks fail until step 7: expected.
2. **Stop the app.** Suspend the Kustomizations `turvis` and `turvis-keycloak` and their HelmReleases, then scale
   the Deployments `turvis-web`, `turvis-scheduler` and `turvis-keycloak` to 0. Check that no login holds a
   connection to the old cluster; this must print `0`:

   ```sh
   echo "SELECT count(*) FROM pg_stat_activity
         WHERE usename IN ('turvis', 'turvis_app', 'turvis_scheduler', 'keycloak')" | q "$old" postgres
   ```

   From here the old cluster no longer changes.
3. **Find the backup.** Follow [step 1](#1-check-the-backups) for `postgres-turvis` in `self-hosted` and note the
   `BACKUP_ID` and the `STOPPED` time of the `turvis-pre-<sha>` backup:

   ```sh
   backup_id='<BACKUP_ID>'
   since_ms="$(date -u -d '<STOPPED>' +%s)000"   # Keycloak stores times in epoch milliseconds
   ```

4. **Export from the old cluster, before step 5.** Save what "What you lose" names (for example `pg_dump -Fc` of
   both databases, or of the tables in question) into `$work`. Then save the access records. These are read-only.

   ```sh
   cat > "$work/kc-access.sql" <<'SQL'
   SELECT 'user', r.name, u.id, u.username, u.enabled
     FROM user_entity u JOIN realm r ON r.id = u.realm_id;
   SELECT 'password', r.name, u.id, c.id, c.created_date
     FROM credential c JOIN user_entity u ON u.id = c.user_id JOIN realm r ON r.id = u.realm_id
    WHERE c.type = 'password';
   SELECT 'idp-link', r.name, fi.user_id, fi.identity_provider, fi.federated_user_id
     FROM federated_identity fi JOIN realm r ON r.id = fi.realm_id;
   SELECT 'user-role', r.name, m.user_id, kr.name, coalesce(kr.client, '')
     FROM user_role_mapping m JOIN keycloak_role kr ON kr.id = m.role_id
     JOIN user_entity u ON u.id = m.user_id JOIN realm r ON r.id = u.realm_id;
   SELECT 'user-group', r.name, g.user_id, kg.name
     FROM user_group_membership g JOIN keycloak_group kg ON kg.id = g.group_id JOIN realm r ON r.id = kg.realm_id;
   SELECT 'group-role', r.name, kg.name, kr.name, coalesce(kr.client, '')
     FROM group_role_mapping gr JOIN keycloak_group kg ON kg.id = gr.group_id
     JOIN keycloak_role kr ON kr.id = gr.role_id JOIN realm r ON r.id = kg.realm_id;
   SQL
   cat > "$work/kc-changed.sql" <<'SQL'
   SELECT r.name, u.username, to_timestamp(c.created_date / 1000)
     FROM credential c JOIN user_entity u ON u.id = c.user_id JOIN realm r ON r.id = u.realm_id
    WHERE c.type = 'password' AND c.created_date > :since_ms
    ORDER BY 1, 2;
   SQL
   cat > "$work/turvis-access.sql" <<'SQL'
   SELECT 'membership', tenant_id, user_id, role FROM memberships;
   SELECT 'platform-admin', user_id FROM platform_admins;
   SELECT 'email-queued', id FROM email_log WHERE status = 'queued';
   SQL
   q "$old" keycloak < "$work/kc-access.sql" | sort > "$work/old.kc-access.txt"
   q "$old" turvis < "$work/turvis-access.sql" | sort > "$work/old.turvis-access.txt"
   q "$old" keycloak -v since_ms="$since_ms" < "$work/kc-changed.sql" > "$work/passwords-changed.txt"
   wc -l "$work"/*.txt
   ```

   `passwords-changed.txt` lists every account whose password changed after the backup. The query leaves out the
   link token of `federated_identity` on purpose. Also write the `count.sql` file of
   [step 6](#6-compare-row-counts) into `$work`.
5. **The rollback PR.** One PR, merged while the objects of step 2 stay suspended:
   - **The new cluster.** In `turvis/ks.yaml`, add a Kustomization `postgres-turvis-r1`: a copy of
     `postgres-turvis` with `APP: turvis-r1`, `path: ./kubernetes/apps/self-hosted/turvis/db-r1`, the component
     `../../../../components/cnpg/restore` instead of `cnpg/backup`, and its health checks on the Cluster
     `postgres-turvis-r1` and the Database `postgres-turvis-r1-keycloak`. Keep the `S3_POSTGRES_BUCKET`, the
     `CNPG_*` substitutes and the ObjectStore and `.*-cnpg` ExternalSecret patches as they are. Replace the
     `initdb` patch with:

     ```yaml
     bootstrap:
       recovery:
         source: source
         database: turvis
         owner: turvis
         recoveryTarget:
           backupID: "<BACKUP_ID>"
           targetImmediate: true
     externalClusters:
       - name: source
         plugin:
           name: barman-cloud.cloudnative-pg.io
           parameters:
             barmanObjectName: postgres-turvis   # the old cluster's ObjectStore
             serverName: postgres-turvis
     ```

     The component then gives the new cluster its own ObjectStore `postgres-turvis-r1` in the same bucket, with
     archive `serverName: postgres-turvis-r1`, its own R2 Secret `turvis-r1-cnpg-secret` and a ScheduledBackup
     `postgres-turvis-r1-daily-backup`, whose first backup starts at once. Without `database` and `owner` both
     default to `app`. Roles and the `keycloak` database come back with the data.
   - **`turvis/db-r1/`**: a `kustomization.yaml` and a copy of `db/keycloak.yaml` with `passwordSecret.name` set to
     `turvis-keycloak-db` (not `${APP}-keycloak-db`). The ExternalSecrets in `db/externalsecret.yaml`
     (`turvis-app-db`, `turvis-scheduler-db`, `turvis-keycloak-db`) are named after `APP: turvis`, not after the
     cluster, so they stay where they are and keep their values.
   - **Order.** In `turvis/ks.yaml`, change `dependsOn` `postgres-turvis` to `postgres-turvis-r1` in the
     Kustomizations `turvis-keycloak` and `turvis`. They have no health checks of their own; the Cluster and
     Database checks sit on the database Kustomization they depend on.
   - **Connections.** In `turvis/app/helmrelease.yaml`: `POSTGRES_HOST` of the `web` and of the `scheduler`
     container, from `postgres-turvis-rw.self-hosted.svc.cluster.local` to
     `postgres-turvis-r1-rw.self-hosted.svc.cluster.local`, and the two `secretKeyRef` names `postgres-turvis-app`
     (web's `POSTGRES_USER` and `POSTGRES_PASSWORD`) to `postgres-turvis-r1-app`. In
     `turvis/keycloak/helmrelease.yaml`: the host in `KC_DB_URL` (Keycloak has no `POSTGRES_HOST`).
   - **Images.** Set back to the tag and digest they had before the pin: `ghcr.io/torstava/turvis-web`
     (`controllers.web.containers.app.image`), `ghcr.io/torstava/turvis-scheduler` (the `&schedulerImage` anchor at
     `controllers.scheduler.initContainers.wait-for-web.image`, which the scheduler container reuses) and, only if
     the pin changed it, `ghcr.io/torstava/turvis-keycloak`. `git show <sha>^:<file>` has the old values. A Keycloak
     rollback has its own caveats: read the comment at `upgrade.remediation` in that HelmRelease first.
   - **Scheduler off.** `controllers.scheduler.replicas: 0` (see "What you lose").

   Render with `flux build kustomization postgres-turvis-r1 … --dry-run` and server-dry-run the Cluster (see
   `.claude/rules/cluster.md`), and run flux-local. Then merge. Flux creates the new cluster; the apps stay
   stopped.
6. **Check the new cluster before any app runs.**

   ```sh
   kubectl -n "$ns" wait "clusters.postgresql.cnpg.io/$new" --for=condition=Ready --timeout=60m
   echo "SELECT datname FROM pg_database WHERE datname IN ('turvis', 'keycloak') ORDER BY 1" | q "$new" postgres
   echo "SELECT max(name) FROM schema_migrations" | q "$new" turvis
   for d in turvis keycloak; do
     q "$old" "$d" < "$work/count.sql" > "$work/old.$d.count"
     q "$new" "$d" < "$work/count.sql" > "$work/new.$d.count"
     echo "== $d"; diff "$work/old.$d.count" "$work/new.$d.count"
   done
   kubectl -n "$ns" get backups.postgresql.cnpg.io -o json \
     | jq -r --arg c "$new" '.items[] | select(.spec.cluster.name == $c) | [.metadata.name, .status.phase] | @tsv'
   ```

   - Both `keycloak` and `turvis` exist.
   - The newest `schema_migrations` name is the last file in `packages/db/migrations/` of the Turvis commit the
     previous pin built. A later name means the restore is past the backup you wanted: stop.
   - Each table's count on the new side is at or below the old side's. A table only on the old side was created by
     the migration you roll back. A higher count on the new side means rows deleted after the backup, or a table
     that migration rewrote: check each one.
   - A Backup of `postgres-turvis-r1` is `completed`, and the Cluster's `ContinuousArchiving` condition is `True`.
     If the first backup failed, take one with the command in [step 1](#1-check-the-backups) (`src_ns=self-hosted`,
     `src=postgres-turvis-r1`) and wait for `completed`.

   Then resume `turvis-keycloak` (Kustomization, then HelmRelease), then `turvis`. Through a port-forward, while
   public sign-in is still closed: the Turvis health endpoint answers, Keycloak starts and its realm loads, and the
   web log shows no migration running. The scheduler stays at 0.
7. **Fix the access records, then reopen.** Compare the old history with the restored state:

   ```sh
   q "$new" keycloak < "$work/kc-access.sql" | sort > "$work/new.kc-access.txt"
   q "$new" turvis < "$work/turvis-access.sql" | sort > "$work/new.turvis-access.txt"
   diff "$work/old.kc-access.txt" "$work/new.kc-access.txt"
   diff "$work/old.turvis-access.txt" "$work/new.turvis-access.txt"
   ```

   A `>` line is only on the new cluster: it was removed after the backup and came back. A `<` line is only on the
   old cluster: it was added after the backup and is lost. In the Keycloak admin console (the internal host), or in
   Turvis:
   - reset the password of every account in `passwords-changed.txt`, of every account whose `password` line
     differs, and of every account whose password may have leaked;
   - delete or disable again every `user` that came back (`>`), or came back enabled;
   - remove every `idp-link`, `user-role`, `user-group` and `group-role` that came back;
   - remove every `membership` and `platform-admin` that came back;
   - end all sessions of the `turvis` realm (and of `master`, if its users changed), and end all Turvis sessions
     with `DELETE FROM sessions;` in the `turvis` database of the new cluster (everyone signs in again);
   - re-enter what matters from the export of step 4.

   Then take a manual Backup of `postgres-turvis-r1` ([step 1](#1-check-the-backups), with `src_ns=self-hosted` and `src=postgres-turvis-r1`)
   and wait for `completed`. Only then reopen public sign-in: a separate PR that removes the two `enabled: false`
   lines of step 1. Check both hosts from outside and that the Gatus checks recover.
8. **Start the scheduler.** First re-upload the bilder the export shows were added after the backup, and deal with
   every `email-queued` line that came back (`>`): it was sent or failed on the old cluster, and the scheduler
   would send it again. Then a PR that removes `controllers.scheduler.replicas: 0`. After its first run, read the
   scheduler log for bilder reported with missing files.
9. **Clean up the old cluster**, when the new one has run well for as long as you judge needed. Removing
   `postgres-turvis` from Git prunes everything in its inventory, including the ExternalSecrets the apps still use,
   so it takes two PRs:
   1. Add the annotation `kustomize.toolkit.fluxcd.io/prune: disabled` to the Password generator and the three
      ExternalSecrets in `db/externalsecret.yaml`. Merge, and check that the live objects carry it.
   2. Move `db/externalsecret.yaml` into `db-r1/` (list it in `db-r1/kustomization.yaml`) with every `${APP}`
      written out as `turvis`, so the names stay the same. Delete the `postgres-turvis` Kustomization from
      `turvis/ks.yaml` and the `db/` folder, and update the comments there and the table at the top of this
      runbook. On merge Flux deletes the Cluster `postgres-turvis` and its volume, the DatabaseRole and Database
      `postgres-turvis-keycloak`, the ObjectStore `postgres-turvis`, the ScheduledBackup
      `postgres-turvis-daily-backup` (which still targets the old cluster) with its Backup objects, and the
      ExternalSecret `turvis-cnpg` with the Secret `turvis-cnpg-secret`. The annotated ExternalSecrets stay, and
      `postgres-turvis-r1` takes them over with their values.

   After this the new cluster reads only its own ObjectStore. Its `externalClusters` entry still names
   `postgres-turvis`; CNPG reads it only at bootstrap. The old backups under `postgres-turvis/` in the bucket stay,
   and nothing applies the 30-day retention to them any more. Remove them by hand once you no longer want a way back.

### If the new cluster does not become Ready

This part has not been rehearsed. The old cluster is untouched, and the apps are still stopped. Read the recovery
job's log (`<new>-1-full-recovery`, container `plugin-barman-cloud`, as in [step 5](#5-create-the-scratch-cluster))
and the Cluster's status. CNPG does not bootstrap an existing Cluster again, and a cluster that got as far as
archiving has written into its own `serverName` path. So do not edit and reuse `postgres-turvis-r1`: in a new PR,
replace it with `postgres-turvis-r2` (new `APP`, new folder, the fix) and point `dependsOn` and the app settings at
that name. Flux prunes the failed cluster and its volume. Remove its path in the bucket by hand if it wrote one.

### Rolling the rollback back

Until step 9 the old cluster still exists, with its data up to the moment you stopped the app in step 2. If the new
cluster turns out to be wrong: close public sign-in again (step 1), stop the app (step 2), and revert the PR of
step 5 (and the scheduler PR of step 8, if merged). The revert also removes the `postgres-turvis-r1` Kustomization,
so Flux deletes the new cluster and its volume: export what was written to it first, if it matters. Its backups
under `postgres-turvis-r1/` in the bucket stay. Resume, then reopen. The app then runs on the old cluster again,
with the migration you wanted to leave. After step 9 there is no old cluster, and the only way back is another
restore from the archive.
