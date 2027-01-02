# Roll Turvis back after a one-way migration (CNPG restore)

A Turvis release can ship a migration the previous image cannot undo (new columns, functions, grants). Re-pinning the
old image alone then fails or misbehaves. The way back is to restore `postgres-turvis` from its Barman Cloud backup to
a moment before the migration, and run the previous image on it. This runbook covers Turvis only. Other apps with their
own CNPG cluster get their own runbook.

This path **deletes every write made after the recovery point**, in both databases of the cluster. Use it only when a
forward fix is worse. To practise without touching anything, use the [CNPG scratch restore](restore-cnpg.md) or the
rehearsal at the end of this page.

## What to know first

- **Two databases roll back together.** `postgres-turvis` holds `turvis` and `keycloak`. Keycloak users, password
  changes, role changes and sessions made after the recovery point are lost, and access removed after it comes back.
  So step 6 saves Keycloak's access records before anything is deleted, and public sign-in stays closed until step 9
  has reconciled the restored database against them and ended every session.
- **A running Cluster does not re-bootstrap.** CNPG reads `spec.bootstrap` only when it creates the first instance.
  Switching the component in Git changes nothing on a running cluster: step 6 deletes the Cluster and its volume by
  hand, and Flux then creates it from the backup.
- **Nothing that identifies the backup goes into Git.** The repo is public. The recovery target, the backup id and
  the timeline live in the ConfigMap `postgres-turvis-recovery` (made by hand, read through Flux substitution) and in a
  private state file on your machine. PR text and commit messages name neither.
- **Flux 2.10.2 CLI exit codes.** `flux suspend` and `flux resume` exit 0 when the object does not exist (a wrong
  `-n`, a typo). `flux reconcile` exits non-zero when the object is missing or the reconcile fails. So every suspend is
  followed by a check of `.spec.suspend`, and a failed `flux reconcile` is a stop. `flux resume` waits for the
  reconcile it starts (health checks included) and fails on its timeout.
- **Save the recovery log while the Job exists.** CNPG deletes a completed recovery Job during reconciliation, and the
  Job retries a failed pod. Step 6 streams every pod's log to a file, starting before the resume.

The commands need `kubectl` with admin access, `flux`, `helm`, `jq`, `yq` and bash (not zsh: the blocks rely on
bash's word splitting of `$ks_apps` and `$deploys`). Set these once, in every shell you use (a new terminal: run this
block again; it reloads what earlier steps recorded). Its first line turns off history expansion: in an interactive
shell, `!!` inside double quotes (the stop lines) would otherwise be replaced by the previous command, and the block
would run something else:

```sh rehearse=vars
set +H                                  # no history expansion: the "!! ..." stop lines stay as written
ns=self-hosted
cluster=postgres-turvis                 # the Cluster, its ObjectStore and its Kustomization share this name
ks_apps="turvis-keycloak turvis"        # Kustomizations and HelmReleases of the same name that use the database
deploys="turvis-web turvis-scheduler turvis-keycloak"
ks_file=kubernetes/apps/self-hosted/turvis/ks.yaml
db_path=kubernetes/apps/self-hosted/turvis/db
first_bad=''                            # set after this block before step 1; step 1 saves it in the state file
work="$HOME/turvis-rollback"            # private: never inside the repo
state="$work/state.env"                 # what the steps record (first_bad, target, backup, timeline, checks)
mkdir -p "$work"; chmod 700 "$work"
[ -f "$state" ] && . "$state"
```

The state file is appended to, never edited: the last line for a name wins when it is loaded, and the earlier ones
stay as a record. In the first shell, set `first_bad` (the one-way release's first migration file, for example
`first_bad=0234_example.sql`) after this block; step 1 saves it with the target, so a new shell gets both back.

Run the repo commands (`flux build`) from an up-to-date checkout of `main`.

## 1. Pick the target

The target is one second before the first one-way migration started. Each Turvis migration runs in its own
transaction and records its start in `schema_migrations.applied_at`:

```sh rehearse=target
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
kubectl -n "$ns" exec "$primary" -c postgres -- psql -d turvis -qAtX -F ' ' \
  -c "SELECT name, applied_at FROM schema_migrations ORDER BY applied_at DESC, name DESC LIMIT 5"
target="$(kubectl -n "$ns" exec -i "$primary" -c postgres -- psql -d turvis -qAtX -v ON_ERROR_STOP=1 -v m="$first_bad" <<'SQL'
SELECT to_char((applied_at - interval '1 second') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
FROM schema_migrations WHERE name = :'m';
SQL
)"
case "$first_bad" in
  '' | *[!A-Za-z0-9_.-]*) echo "!! first_bad '$first_bad' is not a migration file name: set it and run this block again" ;;
  *) case "$target" in
       ????-??-??T??:??:??Z) printf 'first_bad=%s\ntarget=%s\n' "$first_bad" "$target" >> "$state"; echo "target=$target" ;;
       *) echo "!! no migration named '$first_bad': set first_bad and run this block again" ;;
     esac ;;
esac
```

Writes between the target and the migration are lost too. The web pod is the only writer and it migrates before it
serves, so that window is normally empty.

## 2. Check the archive and prove the target

The recovery window must start before the target, and WAL archiving must work:

```sh rehearse=window
kubectl -n "$ns" get objectstores.barmancloud.cnpg.io "$cluster" -o jsonpath='{.status.serverRecoveryWindow}' | jq .
kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o json \
  | jq -r '.status.conditions[] | select(.type == "ContinuousArchiving") | "\(.type)=\(.status) \(.message // "")"'
first="$(kubectl -n "$ns" get objectstores.barmancloud.cnpg.io "$cluster" -o json \
  | jq -r --arg c "$cluster" '.status.serverRecoveryWindow[$c].firstRecoverabilityPoint // empty')"
if [ -z "$first" ] || [ "$(printf '%s\n%s\n' "$first" "$target" | sort | head -n 1)" != "$first" ]; then
  echo "!! the recovery window starts at '${first:-nothing}', not before $target: stop"
fi
```

Both are needed, neither is proof: they do not show that archived WAL reaches the target. Prove it with the
[CNPG scratch restore](restore-cnpg.md), in a **subshell** so its variables and its `rm -rf "$work"` stay there:

```sh
( src_ns="$ns" src="$cluster" scratch=cnpg-restore-check target="$target" target_backup='' work="$(mktemp -d)"
  # run restore-cnpg.md steps 2 to 5 here, then the prove block below, then its step 7
)
```

Its step 5 puts `target` into `recoveryTarget.targetTime` and saves the recovery log. The target is proven when:

- the scratch cluster is `Ready` and the log of the pod that finished has `recovery stopping before commit of
  transaction …, time …` with a time after the target. `recovery ended before configured recovery target was reached`
  in every pod means WAL ran out; no `recovery stopping` line means the target was not used. Either one fails the
  proof.
- the newest `turvis` migration on the scratch cluster sorts before `$first_bad`, and the `keycloak` database is
  there:

```sh rehearse=prove
dst="$(kubectl -n "$scratch" get clusters.postgresql.cnpg.io restore-check -o jsonpath='{.status.currentPrimary}')"
newest="$(kubectl -n "$scratch" exec "$dst" -c postgres -- psql -d turvis -qAtX -c "SELECT max(name) FROM schema_migrations")"
kc="$(kubectl -n "$scratch" exec "$dst" -c postgres -- psql -qAtX -c "SELECT count(*) FROM pg_database WHERE datname = 'keycloak'")"
echo "newest migration: $newest, keycloak databases: $kc"
grep -q 'recovery stopping before' "$work/recovery.log" || echo "!! no 'recovery stopping' line: the target was not reached"
if [ "$kc" != 1 ] || [ -z "$newest" ] || [ "$(printf '%s\n%s\n' "$newest" "$first_bad" | sort | head -n 1)" != "$newest" ] \
  || [ "$newest" = "$first_bad" ]; then
  echo "!! the scratch restore does not stop before $first_bad: pick another target"
fi
```

If the proof fails, pick another target or stop: nothing live has changed. A migration less than five minutes old may
not be in the archive yet (CNPG closes a WAL segment at least every five minutes): `recovery ended before configured
recovery target was reached` then means "too early", so wait and run the proof again. Delete the scratch namespace
either way.

## 3. Stop the apps and the database Kustomization

Suspend the three Kustomizations and both HelmReleases: a suspended Kustomization leaves its HelmRelease free to
upgrade, retry and remediate. The database Kustomization is suspended too, so PR 2 reaches the running Cluster only
when step 6 recreates it:

```sh rehearse=suspend
for k in $ks_apps "$cluster"; do flux -n "$ns" suspend kustomization "$k"; done
for h in $ks_apps; do flux -n "$ns" suspend helmrelease "$h"; done
for k in $ks_apps "$cluster"; do
  [ "$(kubectl -n "$ns" get kustomizations.kustomize.toolkit.fluxcd.io "$k" -o jsonpath='{.spec.suspend}')" = true ] \
    || echo "!! Kustomization $k is not suspended: stop"
done
for h in $ks_apps; do
  [ "$(kubectl -n "$ns" get helmreleases.helm.toolkit.fluxcd.io "$h" -o jsonpath='{.spec.suspend}')" = true ] \
    || echo "!! HelmRelease $h is not suspended: stop"
  echo "$h: $(helm -n "$ns" status "$h" -o json | jq -r .info.status)"
done
```

Suspending does not cancel a Helm operation already running. Each release must say `deployed` (or `failed`); while
one says `pending-upgrade`, `pending-install` or `pending-rollback`, wait and run the block again.

Scale the Deployments to zero and check that no pod and no client connection is left. A pod list or a connection
query that fails is a stop, not "nothing left":

```sh rehearse=scale-down
for d in $deploys; do kubectl -n "$ns" scale deploy "$d" --replicas=0; done
kubectl -n "$ns" wait --for=delete pods -l 'app.kubernetes.io/instance in (turvis,turvis-keycloak)' --timeout=5m 2>/dev/null
stopped=yes
if left="$(kubectl -n "$ns" get pods -l 'app.kubernetes.io/instance in (turvis,turvis-keycloak)' -o name)"; then
  [ -z "$left" ] || { stopped=''; echo "!! pods still running: $left"; }
else
  stopped=''; echo "!! the pods could not be listed: stop"
fi
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
if [ -n "$primary" ] && conns="$(kubectl -n "$ns" exec "$primary" -c postgres -- psql -qAtX -v ON_ERROR_STOP=1 \
  -c "SELECT datname, usename, application_name FROM pg_stat_activity
      WHERE datname IN ('turvis', 'keycloak') AND usename NOT IN ('postgres', 'streaming_replica')")"; then
  [ -z "$conns" ] || { stopped=''; echo "!! still connected: $conns"; }
else
  stopped=''; echo "!! the connections could not be read (primary '${primary:-none}'): stop"
fi
if [ -n "$stopped" ]; then echo "no pods and no client connections"; fi
```

Neither HelmRelease sets `driftDetection`, so the scale holds while Helm does not upgrade. A Helm upgrade would scale
back to the chart's value; PR 1 makes that value 0. Turvis has no KEDA ScaledObject.

Turvis release pins land on `main` by themselves. Hold Turvis releases until PR 4: a new pin would put a newer image
over PR 1. Step 9 checks the images, so a pin that slips through stops there.

## 4. PR 1: previous image, held at zero, public sign-in closed

One PR, before anything is deleted. The suspended HelmReleases apply it when step 9 resumes them.

In `kubernetes/apps/self-hosted/turvis/app/helmrelease.yaml`:

- Every image of both controllers (web, scheduler and the scheduler's init container) back to the last good
  `tag@digest`, from `git log -p` of this file.
- `replicas: 0` on `controllers.web` and `controllers.scheduler`. Without it the chart's default of 1 applies, and the
  upgrade in step 9 starts the web pod, which migrates, before you have checked the images.
- `upgrade.remediation.retries: 0`. With `3`, a failed downgrade makes Flux roll back to the one-way release, whose web
  pod then migrates the restored database.

In `kubernetes/apps/self-hosted/turvis/keycloak/helmrelease.yaml`:

- `route.app.enabled: false`: the public route (`auth.${SECRET_DOMAIN_TURVIS}`) goes, the LAN-only admin route stays.
- `replicas: 0` on `controllers.turvis-keycloak`. Without it the chart's default of 1 applies, and the upgrade in step 9
  starts Keycloak on the restored database before the route check (the rehearsal showed this).
- `upgrade.remediation.retries: 0` (it already is, at the time of writing). A rollback of a failed upgrade would bring
  the public route back.

```yaml
# turvis: app/helmrelease.yaml (only the changed keys)
spec:
  upgrade:
    remediation:
      retries: 0 # rollback: no automatic rollback to the one-way release (docs/runbooks/turvis-cnpg-rollback.md)
  values:
    controllers:
      web:
        replicas: 0 # rollback: started by hand after the image check
      scheduler:
        replicas: 0
---
# turvis-keycloak: keycloak/helmrelease.yaml
spec:
  values:
    controllers:
      turvis-keycloak:
        replicas: 0 # rollback: started by hand after the route check
    route:
      app:
        enabled: false # rollback: public sign-in closed until access is reconciled
```

**These safeguards stay until PR 4, whatever else merges.** A later PR that changes the image again (for example to go
back to the one-way release, below) keeps `replicas: 0`, `retries: 0` and the closed route, or adds them back. Never a
plain `git revert` of PR 1.

## 5. PR 2: restore from the backup

First make the ConfigMap with the target. It is the only place the target lives in the cluster. The value is quoted
inside, so substitution gives a string:

```sh rehearse=configmap
kubectl -n "$ns" create configmap postgres-turvis-recovery \
  --from-literal=ROLLBACK_TARGET_TIME="\"$target\"" --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "$ns" get configmap postgres-turvis-recovery -o json | jq '.data | keys'
```

Then one PR with two changes:

1. In `kubernetes/apps/self-hosted/turvis/ks.yaml`, in the `postgres-turvis` Kustomization, replace
   `../../../../components/cnpg/backup` with `../../../../components/cnpg/restore` (it includes the backup component,
   so the `ObjectStore` and `ScheduledBackup` stay), and replace the `initdb` patch with:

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
             # From the ConfigMap postgres-turvis-recovery (docs/runbooks/turvis-cnpg-rollback.md).
             recoveryTarget:
               targetTime: $${ROLLBACK_TARGET_TIME:=missing}
   ```

   `database` and `owner` are required: without them CNPG names both `app`, and `postgres-turvis-app` points at an
   empty database. The double `$` matters: `cluster-apps` substitutes variables in `ks.yaml` itself, before
   `postgres-turvis` reads the ConfigMap, and would put the default in. `$$` leaves `${…}` for `postgres-turvis`. The
   default `missing` makes CNPG refuse the Cluster if the key is absent; with an empty value the recovery would replay
   all WAL, migration included.

2. In `kubernetes/flux/cluster/ks.yaml`, add a patch to `cluster-apps` after the one that sets `substituteFrom`,
   the same way as the `music-assistant` one:

   ```yaml
   - # Turvis rollback: the recovery target, kept out of Git (docs/runbooks/turvis-cnpg-rollback.md).
     target:
       group: kustomize.toolkit.fluxcd.io
       kind: Kustomization
       name: postgres-turvis
       namespace: self-hosted
     patch: |-
       - op: add
         path: /spec/postBuild/substituteFrom/-
         value:
           kind: ConfigMap
           name: postgres-turvis-recovery
   ```

Run the repo checks (`flux-local test`, see [CLAUDE.md](../../CLAUDE.md)) and merge. Merging does not mean Flux has
applied it. Apply it now and check the live Kustomization, including that its recovery patch still holds the
`${ROLLBACK_…}` variables. Then render the Cluster from the live spec with the ConfigMap's values and validate it as
a new object, which it will be:

```sh rehearse=verify-pr2
flux -n flux-system reconcile kustomization flux-system --with-source || echo "!! flux-system did not reconcile"
flux -n flux-system reconcile kustomization cluster-apps || echo "!! cluster-apps did not reconcile"
kubectl -n flux-system get gitrepositories.source.toolkit.fluxcd.io,buckets.source.toolkit.fluxcd.io \
  -o custom-columns=SOURCE:.metadata.name,REVISION:.status.artifact.revision 2>/dev/null
kubectl -n "$ns" get kustomizations.kustomize.toolkit.fluxcd.io "$cluster" -o json > "$work/ks-live.json"
jq -r '"components: \(.spec.components | join(" "))",
  "substituteFrom: \([.spec.postBuild.substituteFrom[]? | "\(.kind)/\(.name)"] | join(" "))",
  "suspend: \(.spec.suspend)"' "$work/ks-live.json"
jq -e '(.spec.components | any(test("components/cnpg/restore$")))
  and ([.spec.patches[].patch | select(test("recovery:"))] | length == 1)
  and ([.spec.patches[].patch | select(test("initdb:"))] | length == 0)
  and ([.spec.patches[].patch | select(test("recovery:"))] | all(test("[$][{]ROLLBACK_")))
  and ([.spec.postBuild.substituteFrom[]? | select(.kind == "ConfigMap" and .name == "postgres-turvis-recovery")] | length == 1)
  and .spec.suspend == true' "$work/ks-live.json" >/dev/null \
  || echo "!! the live $cluster Kustomization is not the PR 2 spec (or not suspended): do not go on"
kubectl -n "$ns" get configmap postgres-turvis-recovery -o json | jq '.data' > "$work/recovery-vars.json"
jq --slurpfile v "$work/recovery-vars.json" '{apiVersion, kind, metadata: {name: .metadata.name,
  namespace: .metadata.namespace}, spec: (.spec | .postBuild.substitute += $v[0])}' "$work/ks-live.json" \
  | yq -P > "$work/ks-render.yaml"
flux build kustomization "$cluster" -n "$ns" --path "$db_path" --kustomization-file "$work/ks-render.yaml" --dry-run \
  | yq 'select(.kind == "Cluster")' > "$work/cluster.yaml"
yq '.spec.bootstrap' "$work/cluster.yaml"
rt="$(yq -o json '.spec.bootstrap.recovery.recoveryTarget // {}' "$work/cluster.yaml")"
case "$(jq -r 'keys | join(",")' <<< "$rt")" in
  targetTime) [ "$(jq -r .targetTime <<< "$rt")" = "$target" ] \
    || echo "!! the rendered targetTime is not $target: fix the ConfigMap" ;;
  backupID,targetTLI) [ "$(jq -r .backupID <<< "$rt")" = "$backup_id" ] && [ "$(jq -r .targetTLI <<< "$rt")" = "$orig_tli" ] \
    || echo "!! the rendered backupID and targetTLI are not the ones in $state: fix the ConfigMap" ;;
  *) echo "!! unexpected recoveryTarget: fix the recovery patch" ;;
esac
yq '.metadata.name += "-dry-run" | del(.metadata.namespace)' "$work/cluster.yaml" \
  | kubectl -n "$ns" create --dry-run=server -f - || echo "!! CNPG refuses the rendered Cluster"
```

The render uses the live spec (with the `cluster-apps` patches) and puts the ConfigMap's values inline in a copy, as
`--dry-run` reads no Secret or ConfigMap; Flux substitutes inline and `substituteFrom` values the same way. The server
dry run checks the types, including the quoted strings. The running Cluster is not changed.

## 6. Back up, delete and recover

Record the timeline and take a **fresh** base backup of the current state. `generateName` gives every run its own
name, and the block waits for exactly that Backup. It runs only on a `Ready` cluster, and first voids what an earlier
attempt recorded (backup, timeline, WAL check, access export): the delete block then needs all of it again, from this
attempt.

```sh rehearse=fresh-backup
ready="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')"
tli="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.timelineID}')"
if [ "$ready" != True ] || [ -z "$tli" ]; then
  echo "!! $cluster is not Ready (or has no timeline): no backup taken, the state file is unchanged"
else
  printf 'orig_tli=\nbackup=\nbackup_id=\nwal_ok=\naccess_ok=\n' >> "$state"
  backup="$(kubectl -n "$ns" create -o jsonpath='{.metadata.name}' -f - <<EOF
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  generateName: ${cluster}-before-restore-
spec:
  cluster:
    name: ${cluster}
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
EOF
  )"
  echo "backup ${backup:-(not created)}, timeline $tli"
  phase='' backup_id=''
  for _ in $(seq 1 180); do
    [ -n "$backup" ] || break
    phase="$(kubectl -n "$ns" get backups.postgresql.cnpg.io "$backup" -o jsonpath='{.status.phase}')"
    case "$phase" in completed|failed) break ;; esac
    sleep 10
  done
  [ "$phase" = completed ] \
    && backup_id="$(kubectl -n "$ns" get backups.postgresql.cnpg.io "$backup" -o jsonpath='{.status.backupId}')"
  if [ -n "$backup_id" ]; then
    printf 'orig_tli=%s\nbackup=%s\nbackup_id=%s\n' "$tli" "$backup" "$backup_id" >> "$state"
    echo "$backup completed"
  else
    echo "!! ${backup:-the backup} is '${phase:-unknown}': stop, the old volume is still there"
  fi
fi
```

Then close the current WAL segment and prove that **this** segment is in the archive. `pg_stat_archiver` alone does
not prove it: the plugin archives several segments in parallel. The block also waits until Postgres has nothing left
to archive (a failed read of `archive_status` is a stop, not "nothing left"), then lists the segment in the bucket
from a short-lived pod with the cluster's own R2 keys. The segment's archived name is exact (its name plus the
ObjectStore's WAL compression suffix): a backup history file (`<segment>.<offset>.backup`) starts with the same name
and is not the segment. The check is recorded against the fresh backup's name:

```sh rehearse=wal
. "$state"
printf 'wal_ok=\n' >> "$state"
bphase="$([ -n "$backup" ] && kubectl -n "$ns" get backups.postgresql.cnpg.io "$backup" -o jsonpath='{.status.phase}')"
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
seg="$(kubectl -n "$ns" exec "$primary" -c postgres -- psql -qAtX -c "SELECT pg_walfile_name(pg_switch_wal())")"
echo "switched segment: $seg"
listed='' ready='(archive_status not read)'
for _ in $(seq 1 60); do
  if status="$(kubectl -n "$ns" exec "$primary" -c postgres -- ls -1 /var/lib/postgresql/data/pgdata/pg_wal/archive_status/)"; then
    listed=yes ready="$(grep '\.ready$' <<< "$status")"
    [ -z "$ready" ] && break
  else
    listed='' ready='(archive_status could not be read)'
  fi
  sleep 5
done
[ -n "$listed" ] && [ -z "$ready" ] || echo "!! segments still waiting for the archive: $ready"
store="$(kubectl -n "$ns" get objectstores.barmancloud.cnpg.io "$cluster" -o json)" || store='{}'
case "$(jq -r '.spec.configuration.wal.compression // ""' <<< "$store")" in
  '') suffix='' ;; gzip) suffix=.gz ;; bzip2) suffix=.bz2 ;; snappy) suffix=.snappy ;;
  xz) suffix=.xz ;; lz4) suffix=.lz4 ;; zstd) suffix=.zst ;; *) suffix='(unknown compression)' ;;
esac
server="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" \
  -o jsonpath='{.spec.plugins[?(@.name=="barman-cloud.cloudnative-pg.io")].parameters.serverName}')"
dest="$(jq -r '.spec.configuration.destinationPath // "" | sub("^s3://"; "") | sub("/$"; "")' <<< "$store")"
pod="$(jq -n --argjson s "$store" --arg path "$dest/$server/wals/${seg:0:16}/" --arg seg "$seg" '{
  apiVersion: "v1", kind: "Pod", metadata: {generateName: "wal-check-"},
  spec: {restartPolicy: "Never",
    securityContext: {runAsNonRoot: true, runAsUser: 65534, seccompProfile: {type: "RuntimeDefault"}},
    containers: [{name: "rclone",
      image: "docker.io/rclone/rclone:1.76.1@sha256:62dae32d3bf7a5d665b6bdb184ae8a154f94a4ef3481de0172d9f25768166134",
      args: ["lsf", ("s:" + $path), "--include", ($seg + "*")],
      securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: ["ALL"]}},
      env: [{name: "RCLONE_CONFIG", value: "/tmp/rclone.conf"},
        {name: "RCLONE_CONFIG_S_TYPE", value: "s3"}, {name: "RCLONE_CONFIG_S_PROVIDER", value: "Other"},
        {name: "RCLONE_CONFIG_S_ENDPOINT", value: $s.spec.configuration.endpointURL},
        {name: "RCLONE_CONFIG_S_ACCESS_KEY_ID", valueFrom: {secretKeyRef: $s.spec.configuration.s3Credentials.accessKeyId}},
        {name: "RCLONE_CONFIG_S_SECRET_ACCESS_KEY", valueFrom: {secretKeyRef: $s.spec.configuration.s3Credentials.secretAccessKey}}]}]}}' \
  | kubectl -n "$ns" create -o jsonpath='{.metadata.name}' -f -)"
pphase=''
: > "$work/wal-check.txt"
if [ -n "$pod" ]; then
  for _ in $(seq 1 60); do
    pphase="$(kubectl -n "$ns" get pod "$pod" -o jsonpath='{.status.phase}')"
    case "$pphase" in Succeeded|Failed) break ;; esac
    sleep 5
  done
  kubectl -n "$ns" logs "$pod" > "$work/wal-check.txt"; cat "$work/wal-check.txt"
  kubectl -n "$ns" delete pod "$pod" --wait=false
fi
if [ "$bphase" = completed ] && [ -n "$seg" ] && [ -n "$listed" ] && [ -z "$ready" ] && [ "$pphase" = Succeeded ] \
  && grep -qxF "$seg$suffix" "$work/wal-check.txt"; then
  printf 'wal_ok=%s\n' "$backup" >> "$state"; echo "segment $seg$suffix is in the archive"
else
  echo "!! segment '$seg$suffix' is not in the archive (fresh backup: ${bphase:-none}, list pod: ${pphase:-not run}): stop, the old volume is still there"
fi
```

Keep a row count of both databases, to compare with if the recovery fails (section 7):

```sh rehearse=counts-before
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
cat > "$work/count.sql" <<'SQL'
SELECT format('%I.%I', schemaname, relname),
       (xpath('/row/c/text()', query_to_xml(
          format('SELECT count(*) AS c FROM %I.%I', schemaname, relname), false, true, '')))[1]::text
FROM pg_stat_user_tables ORDER BY 1;
SQL
for d in turvis keycloak; do
  kubectl -n "$ns" exec -i "$primary" -c postgres -- psql -qAtX -v ON_ERROR_STOP=1 -F ' ' -d "$d" -f - \
    < "$work/count.sql" > "$work/before.$d.txt" || echo "!! could not count $d"
  echo "$d: $(wc -l < "$work/before.$d.txt") tables"
done
```

Save Keycloak's access records as they are now, the authoritative state that step 9 reconciles the restored
database against: every account (enabled or not), credential (id and date, no secret), role mapping, group
membership and client (a hash of its secret), plus a full `pg_dump` of both databases. Loki is no record of this: the
Keycloak event logger logs no success events at the cluster's log level ([logs](../logs.md)), so a password change or a
disabled account leaves no line there. The files stay in the private state folder; they hold account names and
password hashes, so they never go anywhere else:

```sh rehearse=access-export
. "$state"
printf 'access_ok=\n' >> "$state"
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
cat > "$work/access.sql" <<'SQL'
SELECT 'time ' || (extract(epoch FROM now()) * 1000)::bigint
UNION ALL SELECT 'user ' || id || ' ' || enabled || ' ' || coalesce(username, '-') FROM user_entity
UNION ALL SELECT 'cred ' || id || ' ' || user_id || ' ' || coalesce(created_date, 0) || ' ' || coalesce(type, '-')
  FROM credential
UNION ALL SELECT 'role ' || user_id || ' ' || role_id FROM user_role_mapping
UNION ALL SELECT 'group ' || user_id || ' ' || group_id FROM user_group_membership
UNION ALL SELECT 'client ' || id || ' ' || enabled || ' ' || md5(coalesce(secret, '')) || ' ' || client_id FROM client
ORDER BY 1;
SQL
out="$work/access-${backup:-none}"
if [ -n "$backup" ] && [ -n "$primary" ] \
  && kubectl -n "$ns" exec -i "$primary" -c postgres -- psql -d keycloak -qAtX -v ON_ERROR_STOP=1 -f - \
    < "$work/access.sql" > "$out.txt" \
  && kubectl -n "$ns" exec "$primary" -c postgres -- pg_dump -Fc -d keycloak > "$out.keycloak.dump" \
  && kubectl -n "$ns" exec "$primary" -c postgres -- pg_dump -Fc -d turvis > "$out.turvis.dump" \
  && grep -q '^time ' "$out.txt" && [ -s "$out.keycloak.dump" ] && [ -s "$out.turvis.dump" ]; then
  chmod 600 "$out".*
  printf 'access_file=%s\naccess_ok=%s\n' "$out.txt" "$backup" >> "$state"
  echo "access records of keycloak saved: $(grep -c '^user ' "$out.txt") users, $(grep -c '^cred ' "$out.txt") credentials, $(grep -c '^client ' "$out.txt") clients; dumps in $work"
else
  echo "!! the access records could not be saved (fresh backup '${backup:-none}'): stop, nothing is deleted without them"
fi
```

Now the point of no return. The block refuses unless the state file has, all from the same attempt: a fresh backup
that is `completed` with the recorded backup id, the segment check and the access export of that backup. It deletes
the volumes only once the Cluster is confirmed gone:

```sh rehearse=delete
. "$state"
live="$(kubectl -n "$ns" get backups.postgresql.cnpg.io "${backup:-none}" -o json)" || live='{}'
if [ -n "$backup" ] && [ -n "$backup_id" ] && [ -n "$orig_tli" ] && [ "$wal_ok" = "$backup" ] \
  && [ "$access_ok" = "$backup" ] && jq -e --arg id "$backup_id" --arg c "$cluster" \
    '.status.phase == "completed" and .status.backupId == $id and .spec.cluster.name == $c' <<< "$live" >/dev/null; then
  if kubectl -n "$ns" delete clusters.postgresql.cnpg.io "$cluster" --ignore-not-found --wait=true --timeout=10m \
    && gone="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" --ignore-not-found -o name)" && [ -z "$gone" ]; then
    kubectl -n "$ns" delete pvc -l cnpg.io/cluster="$cluster" --wait=true --timeout=10m
    pvcs="$(kubectl -n "$ns" get pvc -l cnpg.io/cluster="$cluster" -o name)" && [ -z "$pvcs" ] \
      || echo "!! a PVC of $cluster is left (or the PVCs could not be listed): $pvcs"
  else
    echo "!! the Cluster $cluster is not confirmed gone: its PVCs are untouched; run this block again"
  fi
else
  echo "!! no completed fresh backup with its segment check and access export in $state: nothing deleted"
fi
```

Resume the database Kustomization and follow the recovery. The Job retries a failed pod, and CNPG deletes the Job
once the cluster is up, so the block streams every pod's log to its own file while it runs. The capture starts before
the resume, because `flux resume` waits for the Kustomization's health checks, by which time a quick recovery's Job is
gone. The Job counts as failed
at its `Failed` condition or at the third failed pod (the same error each time). One failed pod followed by a good
one is not a failure: read both logs.

```sh rehearse=recover
job="${cluster}-1-full-recovery"
logs="$work/recovery-$(date -u +%Y%m%dT%H%M%S)"; mkdir -p "$logs"
( seen=''   # every pod of the Job, each streamed to its own file while it runs; started before the resume
  for _ in $(seq 1 120); do kubectl -n "$ns" get job "$job" >/dev/null 2>&1 && break; sleep 5; done
  while [ ! -f "$logs/stop" ] && kubectl -n "$ns" get job "$job" >/dev/null 2>&1; do
    for p in $(kubectl -n "$ns" get pods -l job-name="$job" -o name); do
      case " $seen " in *" $p "*) continue ;; esac
      seen="$seen $p"
      kubectl -n "$ns" logs -f "$p" -c full-recovery --pod-running-timeout=30m > "$logs/${p#pod/}.log" 2>&1 &
    done
    sleep 3
  done
  wait ) &
flux -n "$ns" resume kustomization "$cluster" \
  || echo "the resume waits for the health checks (5 minutes): a timeout here is not a failure"
result='!! not Ready after 60 minutes'
for i in $(seq 1 240); do
  if [ "$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" \
    -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}')" = True ]; then result=ready; break; fi
  jobstate="$(kubectl -n "$ns" get job "$job" 2>/dev/null \
    -o jsonpath='{.status.conditions[?(@.type=="Failed")].status} {.status.failed}')"
  case "$jobstate" in
    True*|*' '[3-9]|*' '[1-9][0-9]*) result='!! the recovery Job failed: go to section 7'; break ;;
  esac
  case "$i" in *0) echo "$(date -u +%H:%M:%S) phase: $(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" \
    -o jsonpath='{.status.phase}'), job failed pods: ${jobstate#* }" ;; esac
  sleep 15
done
touch "$logs/stop"
wait
echo "$result; $(find "$logs" -name '*.log' | wc -l) recovery pod log(s) in $logs"
grep -oE '(recovery stopping|recovery ended before|archive recovery complete|FATAL)[^"]*' "$logs"/*.log
```

The cluster is good when it is `Ready`, the log has `recovery stopping before commit …` at a time after the target,
and the data matches the scratch proof:

```sh rehearse=check-recovery
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
echo "timeline $(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.timelineID}')"
newest="$(kubectl -n "$ns" exec "$primary" -c postgres -- psql -d turvis -qAtX -c "SELECT max(name) FROM schema_migrations")"
kc="$(kubectl -n "$ns" exec "$primary" -c postgres -- psql -qAtX -c "SELECT count(*) FROM pg_database WHERE datname = 'keycloak'")"
echo "newest migration: $newest, keycloak databases: $kc"
if [ "$kc" != 1 ] || [ -z "$newest" ] || [ "$newest" = "$first_bad" ] \
  || [ "$(printf '%s\n%s\n' "$newest" "$first_bad" | sort | head -n 1)" != "$newest" ]; then
  echo "!! the restored cluster is not before $first_bad: go to section 7"
fi
```

Then go on with step 8.

## 7. If the recovery fails

A failed recovery Job, a cluster that is not `Ready`, or data that is not what the proof showed. The old volume is
gone and there is no working primary, so nothing live can be backed up. Everything comes from the fresh backup and the
timeline step 6 recorded. The apps stay suspended and at zero the whole time; nothing in this section resumes them.

1. Keep the recovery log. Suspend the database Kustomization again and check it:

   ```sh rehearse=suspend-db
   flux -n "$ns" suspend kustomization "$cluster"
   [ "$(kubectl -n "$ns" get kustomizations.kustomize.toolkit.fluxcd.io "$cluster" -o jsonpath='{.spec.suspend}')" = true ] \
     || echo "!! $cluster is not suspended: stop"
   ```

   Then delete the failed Cluster and its PVC:

   ```sh rehearse=failed-delete
   if kubectl -n "$ns" delete clusters.postgresql.cnpg.io "$cluster" --ignore-not-found --wait=true --timeout=10m \
     && gone="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" --ignore-not-found -o name)" && [ -z "$gone" ]; then
     kubectl -n "$ns" wait --for=delete "job/${cluster}-1-full-recovery" --timeout=5m 2>/dev/null
     kubectl -n "$ns" delete pvc -l cnpg.io/cluster="$cluster" --wait=true --timeout=10m
     pvcs="$(kubectl -n "$ns" get pvc -l cnpg.io/cluster="$cluster" -o name)" && [ -z "$pvcs" ] \
       || echo "!! a PVC of $cluster is left (or the PVCs could not be listed): $pvcs"
     jobs="$(kubectl -n "$ns" get job "${cluster}-1-full-recovery" --ignore-not-found -o name)" && [ -z "$jobs" ] \
       || echo "!! the old recovery Job is left (or could not be read)"
   else
     echo "!! the failed Cluster $cluster is not confirmed gone: its PVCs are untouched; run this block again"
   fi
   ```

   The old Job goes with the Cluster. The `recover` block would otherwise find it and report the old failure. The
   volumes go only once the Cluster is confirmed gone: a PVC deleted under a Cluster that is still there is recreated
   or left half-deleted.

2. Put the original backup and timeline in the ConfigMap (the quotes inside keep both strings):

   ```sh rehearse=failed-configmap
   . "$state"
   kubectl -n "$ns" create configmap postgres-turvis-recovery \
     --from-literal=ROLLBACK_BACKUP_ID="\"$backup_id\"" --from-literal=ROLLBACK_TARGET_TLI="\"$orig_tli\"" \
     --dry-run=client -o yaml | kubectl apply -f -
   kubectl -n "$ns" get configmap postgres-turvis-recovery -o json | jq '.data | keys'
   ```

3. A PR that changes only the `recoveryTarget` of the recovery patch:

   ```yaml
   recoveryTarget:
     backupID: $${ROLLBACK_BACKUP_ID:=missing}
     targetTLI: $${ROLLBACK_TARGET_TLI:=missing}
   ```

   With the fresh backup and no time, recovery replays the original timeline to its end: the state at step 6, one-way
   migration included. `targetTLI` keeps it on that timeline.

4. After the merge, run the `verify-pr2` block of step 5. It checks the rendered `backupID` and `targetTLI` against
   the state file.

5. Run the `recover` block of step 6 again. The log must end with `archive recovery complete` and have no `recovery
   ended before …`. Then compare the data with the counts from before the deletion:

   ```sh rehearse=compare-counts
   primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
   for d in turvis keycloak; do
     kubectl -n "$ns" exec -i "$primary" -c postgres -- psql -qAtX -v ON_ERROR_STOP=1 -F ' ' -d "$d" -f - \
       < "$work/count.sql" > "$work/after.$d.txt" || echo "!! could not count $d"
     diff -u "$work/before.$d.txt" "$work/after.$d.txt" && echo "$d: counts match" || echo "!! $d differs"
   done
   ```

The database is back where it was before step 6, on the one-way schema. Then either:

- **Try the rollback again.** Fix the cause, suspend the database Kustomization (`suspend-db` above), then step 5
  (ConfigMap with the target, the recovery patch back to `targetTime`) and step 6 from the start: a new fresh backup
  with a new name, its WAL check and access export. `fresh-backup` voids the earlier attempt's records first, so the
  delete block accepts only the new ones.
- **Stay on the one-way release.** A PR that puts the one-way images back and keeps `replicas: 0`, `retries: 0` and
  the closed route (step 4). Then steps 8 to 10.

## 8. PR 3: the backup component and `initdb` back

Once the cluster is `Ready` and **before any app starts**: put `../../../../components/cnpg/backup` back, put the
original `initdb` patch back, keep the recovery patch as the commented block it was, and remove the `cluster-apps`
patch from PR 2. The PR body describes the incident without the target, the backup or the timeline.

After the first bootstrap CNPG does not read `spec.bootstrap` again, so this changes nothing on the running cluster.
It matters for the next rebuild: with `cnpg/restore` left in place, a recreated cluster would silently restore an old
backup. Merge, then apply it and check the live Kustomization. A green `ScheduledBackup` does not prove this, it works
with either component:

```sh rehearse=verify-pr3
flux -n flux-system reconcile kustomization flux-system --with-source || echo "!! flux-system did not reconcile"
flux -n flux-system reconcile kustomization cluster-apps || echo "!! cluster-apps did not reconcile"
kubectl -n "$ns" get kustomizations.kustomize.toolkit.fluxcd.io "$cluster" -o json > "$work/ks-live.json"
if jq -e '(.spec.components | any(test("components/cnpg/backup$")))
  and (.spec.components | any(test("components/cnpg/restore$")) | not)
  and ([.spec.patches[].patch | select(test("initdb:"))] | length == 1)
  and ([.spec.patches[].patch | select(test("recovery:"))] | length == 0)
  and ([.spec.postBuild.substituteFrom[]? | select(.name == "postgres-turvis-recovery")] | length == 0)' \
  "$work/ks-live.json" >/dev/null; then
  echo "live spec: backup + initdb"
  flux -n "$ns" resume kustomization "$cluster"
  flux -n "$ns" reconcile kustomization "$cluster" || echo "!! $cluster did not reconcile"
  kubectl -n "$ns" delete configmap postgres-turvis-recovery --ignore-not-found
else
  echo "!! the live $cluster Kustomization still has the restore spec: do not resume the apps"
fi
```

The reconcile applies the backup spec to the running cluster: expect no change under `spec` except `bootstrap` and
`externalClusters`. The old timeline's WAL and the fresh backup stay in the bucket until retention (30 days) removes
them; keep the state file until then.

## 9. Resume the apps

Resume and reconcile each Kustomization first, so it applies PR 1 to the still suspended HelmRelease: a HelmRelease
resumed before its new spec arrives would run the old values. Then resume the HelmRelease.

Keycloak first. Its upgrade to the PR 1 values removes the public route and keeps Keycloak at 0. The block starts
Keycloak only when the Kustomization reconciled, the HelmRelease has the closed route, `replicas: 0` and
`upgrade.remediation.retries: 0`, its upgrade succeeded, and no HTTPRoute in any namespace sends traffic to the
Keycloak Service through a gateway other than the internal one. That last check reads every route by its backend and
its parents, not by label, so a route made by hand or by another release counts too. Anything else leaves it at 0:
Keycloak on the restored database behind a public route would bring back access removed after the target.

```sh rehearse=resume-keycloak
ok=yes
flux -n "$ns" resume kustomization turvis-keycloak
flux -n "$ns" reconcile kustomization turvis-keycloak || { ok=''; echo "!! turvis-keycloak did not reconcile: stop"; }
if [ -n "$ok" ] && kubectl -n "$ns" get helmreleases.helm.toolkit.fluxcd.io turvis-keycloak -o json \
  | jq -e '.spec.values.route.app.enabled == false and .spec.values.controllers["turvis-keycloak"].replicas == 0
      and .spec.upgrade.remediation.retries == 0' >/dev/null; then
  flux -n "$ns" resume helmrelease turvis-keycloak
  flux -n "$ns" reconcile helmrelease turvis-keycloak --timeout=20m \
    || { ok=''; echo "!! turvis-keycloak did not upgrade: stop"; }
elif [ -n "$ok" ]; then
  ok=''; echo "!! the turvis-keycloak HelmRelease does not have PR 1's closed route, replicas: 0 and retries: 0: left suspended"
fi
# Every HTTPRoute with a backend on the Keycloak Service, in any namespace and whoever made it, and any parent but
# the internal gateway.
routes="$(kubectl get httproutes.gateway.networking.k8s.io -A -o json)" \
  && public="$(jq -er --arg ns "$ns" --arg svc turvis-keycloak '[.items[] | .metadata.namespace as $rns
      | select(any(.spec.rules[]?.backendRefs[]?; (.group // "") == "" and (.kind // "Service") == "Service"
          and .name == $svc and (.namespace // $rns) == $ns))
      | select(any(.spec.parentRefs[]?; (.kind // "Gateway") != "Gateway" or .name != "internal"
          or (.namespace // $rns) != "kube-system"))
      | "\($rns)/\(.metadata.name)"] | join(" ")' <<< "$routes")" || { ok=''; public='(the routes could not be read)'; }
[ -z "$public" ] || { ok=''; echo "!! a route to Keycloak on a public gateway: $public"; }
if [ -n "$ok" ]; then
  kubectl -n "$ns" scale deploy turvis-keycloak --replicas=1
  kubectl -n "$ns" rollout status deploy turvis-keycloak --timeout=15m
else
  echo "!! turvis-keycloak stays at 0: fix the cause, then run this block again"
fi
echo "turvis-keycloak replicas=$(kubectl -n "$ns" get deploy turvis-keycloak -o jsonpath='{.spec.replicas}')"
```

Then reconcile access against the export of step 6 (`access-export`), before public sign-in opens. The block reads
the same records from the restored `keycloak` database and names every one that brings back access removed after the
target: an account deleted or disabled since, a credential replaced since (the old password works again), a role or
group membership removed since, a client whose secret or state changed since. It also lists, as `lost:`, what was
added after the target and is gone (sign-ups, new credentials): tell those users.

```sh rehearse=access-check
. "$state"
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
if [ -s "${access_file:-}" ] && [ -n "$primary" ] \
  && kubectl -n "$ns" exec -i "$primary" -c postgres -- psql -d keycloak -qAtX -v ON_ERROR_STOP=1 -f - \
    < "$work/access.sql" > "$work/access-now.txt"; then
  awk '
    function bad(m) { n++; print "!! " m }
    FNR == NR {
      if ($1 == "time") t = $2
      else if ($1 == "user") { user[$2] = $3; uname[$2] = $4 }
      else if ($1 == "cred") { cred[$2] = $3 }
      else if ($1 == "role" || $1 == "group") pair[$1 " " $2 " " $3] = 1
      else if ($1 == "client") client[$2] = $3 " " $4
      next
    }
    $1 == "user" { seen[$2] = 1
      if (!($2 in user)) { if ($3 == "true") bad("user " $4 " (" $2 ") was deleted after the target and is back: delete it") }
      else if (user[$2] == "false" && $3 == "true") bad("user " $4 " (" $2 ") was disabled after the target and is enabled again: disable it") }
    $1 == "cred" { seen["cred " $2] = 1
      if (!($2 in cred) && $4 + 0 <= t + 0) bad("credential " $2 " (" $5 ") of user " $3 " was replaced or removed after the target and is back: reset it") }
    ($1 == "role" || $1 == "group") && !(($1 " " $2 " " $3) in pair) {
      bad($1 " " $3 " of user " $2 " was removed after the target and is back: remove it") }
    $1 == "client" && (!($2 in client) || client[$2] != $3 " " $4) {
      bad("client " $5 " (" $2 ") was removed or changed after the target: set its secret and state as before step 6") }
    END {
      if (t == "") { print "!! the export has no time line: run access-export on a copy of the fresh backup"; exit }
      for (u in user) if (!(u in seen)) print "lost: user " uname[u] " (" u ") signed up after the target: tell them"
      for (c in cred) if (!(("cred " c) in seen)) print "lost: credential " c " of user " cred[c] " set after the target: that user sets it again"
      if (n) print "!! " n " access record(s) removed after the target are back: fix them on the admin console, then run this block again"
      else print "no access removed after the target is back"
    }' "$access_file" "$work/access-now.txt"
else
  echo "!! the access export or the restored keycloak database could not be read: public sign-in stays closed"
fi
```

Fix every `!!` line on the LAN-only admin console (master realm, then the `turvis` realm): delete or disable the
account, reset the credential (a new one is created after the export, so it passes), remove the role or group, set
the client's secret to the one in its Kubernetes Secret. Run the block again until its last line is `no access removed
after the target is back`. The export's `pg_dump` files hold anything else you need to compare by hand (for example
Keycloak's own event store, if it is on). Then end every session of the `turvis` realm: **Sessions**, then **Sign out
all active sessions**, then under **Revocation** set not-before to now and push it to the clients.

Turvis keeps its own sessions in the `turvis` database (8 hours; 2 for platform admins), so a session signed out after
the target is valid again. End them all before the web pod starts:

```sh rehearse=sessions
primary="$(kubectl -n "$ns" get clusters.postgresql.cnpg.io "$cluster" -o jsonpath='{.status.currentPrimary}')"
kubectl -n "$ns" exec "$primary" -c postgres -- psql -d turvis -qAtX -v ON_ERROR_STOP=1 -c "DELETE FROM sessions" \
  || echo "!! could not end the Turvis sessions"
```

Then Turvis. Resuming the HelmRelease upgrades it to the PR 1 values: the previous images and `replicas: 0`. Check both
before scaling; a one-way image left on either Deployment would migrate the restored database:

```sh rehearse=resume-turvis
flux -n "$ns" resume kustomization turvis
flux -n "$ns" reconcile kustomization turvis || echo "!! turvis did not reconcile: stop"
if kubectl -n "$ns" get helmreleases.helm.toolkit.fluxcd.io turvis -o json | jq -e '.spec.upgrade.remediation.retries == 0
  and .spec.values.controllers.web.replicas == 0 and .spec.values.controllers.scheduler.replicas == 0' >/dev/null; then
  flux -n "$ns" resume helmrelease turvis
  flux -n "$ns" reconcile helmrelease turvis --timeout=15m || echo "!! turvis did not upgrade: stop"
else
  echo "!! the turvis HelmRelease does not have PR 1's replicas: 0 and retries: 0: left suspended"
fi
echo "turvis: $(helm -n "$ns" status turvis -o json | jq -r .info.status)"
for d in turvis-web turvis-scheduler; do
  echo "$d replicas=$(kubectl -n "$ns" get deploy "$d" -o jsonpath='{.spec.replicas}')"
  kubectl -n "$ns" get deploy "$d" -o json \
    | jq -r '.spec.template.spec | [(.initContainers // [])[], .containers[]][] | "  \(.name) \(.image)"'
done
```

Both must show `replicas=0`, and every image must be a `tag@digest` from PR 1. If so, start web (it migrates, which on
the previous image is a no-op), then the scheduler:

```sh rehearse=start-turvis
kubectl -n "$ns" scale deploy turvis-web --replicas=1
kubectl -n "$ns" rollout status deploy turvis-web --timeout=10m
kubectl -n "$ns" scale deploy turvis-scheduler --replicas=1
kubectl -n "$ns" rollout status deploy turvis-scheduler --timeout=10m
```

Check the health endpoint (`/api/health`, 200 while the database answers) through a port-forward, as the app's
route is external-only too: `kubectl -n "$ns" port-forward deploy/turvis-web 3000:3000`, then
`curl -fsS http://localhost:3000/api/health`. A sign-in cannot work yet: the issuer
(`auth.${SECRET_DOMAIN_TURVIS}`) and the Turvis app are served only by the external gateway, and PR 1 closed
Keycloak's public route; the internal gateway serves only the internal domain. So web's OIDC calls fail until PR 4:
a sign-in lands on the start page with the "login unavailable" notice. The previous image still starts: the probes
check only `/api/health`, and web reads the issuer's discovery document on the first sign-in, not at start, and tries
again after a failure. Until PR 4, any Helm upgrade of `turvis` or `turvis-keycloak` scales its Deployments back to 0;
scale them again as above (Keycloak with the `resume-keycloak` block).

## 10. PR 4: open sign-in, normal safeguards

Only once `access-check` ends with `no access removed after the target is back` and the sessions are gone: set `route.app` of `turvis-keycloak` back (remove
`enabled: false`), put `upgrade.remediation.retries` of `turvis` back to `3`, remove `replicas: 0` from the three
controllers (the chart's default of 1 matches the live count), and put back Keycloak's `retries` if PR 1 changed it.
After the merge, check that the public route is back and accepted, then sign in to Turvis once (the first sign-in
since step 9; web fetches the issuer's discovery document now). Then release Turvis pins again; keep the one-way
release out until it has a forward fix. Tell the users who signed up or changed data after the target: that data is
gone.

## Going back before step 6 deletes anything

The old data is still there. Delete the ConfigMap, and revert PR 2 with its `cluster-apps` patch. For PR 1, a PR that
puts the one-way images back and keeps `replicas: 0`, `retries: 0` and the closed route (step 4). Reconcile and check
the live Kustomization as in step 8 (`verify-pr3`, which also resumes the database Kustomization). Then step 9 with the
one-way images, where the image check expects them, and step 10.

## Rehearsal

[`scripts/cnpg-rollback-rehearsal.sh`](../../scripts/cnpg-rollback-rehearsal.sh) runs this runbook's blocks (the
`rehearse=` fences) and the scratch restore's in a throwaway kind cluster: CNPG and the Barman Cloud plugin, Flux
reading a scratch bucket instead of Git, the real `postgres-turvis` Kustomization and `db/` folder, and small stand-ins
for the two HelmReleases. It does the Git steps as file edits, injects a wrong target into PR 2, follows section 7 to
the fresh backup and timeline, then retries the rollback and finishes steps 8 to 10. It never reads the live cluster.
It pastes the `suspend` block into an interactive bash, where history expansion would change the `!!` lines, leaves a
hand-made route to Keycloak on the public gateway (no Helm label) for `resume-keycloak` to find, which must keep
Keycloak at 0, and changes Keycloak access after the target (a disabled account, a password change, a removed role, a
rotated client secret) for `access-check` to find after the restore. It sets `first_bad` only for step 1, so every
later block reads it from the state file, and it starts from `initdb` even when the PR it runs on carries PR 2's
recovery patch. kubectl, flux and helm run through wrappers pinned to the kind kubeconfig (a mise shim would point
them at the live cluster), and the run stops before its first change unless the context is the kind cluster it
created; a kind cluster of the same name that already exists is neither used nor deleted. The
[block tests](../../scripts/tests/test_cnpg_rehearsal.py) run the stop checks (failed reads, stale evidence, a backup
history file in the WAL listing, a Cluster that does not go, an unlabelled route, remediation retries) against a fake
kubectl without a cluster. The
[CNPG Rollback Rehearsal](../../.github/workflows/cnpg-rollback-rehearsal.yaml) workflow runs it on a change to this
page, the script, the `cnpg` components, the CNPG operator and plugin (`kubernetes/apps/database/cnpg/`), the
`cluster-apps` Kustomization or any other file the script reads its versions from.
