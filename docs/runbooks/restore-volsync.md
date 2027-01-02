# Restore one app's volume from VolSync

Use this runbook to put an app's PVC back to the state of a VolSync backup. It covers:

- `task volsync:restore`, the normal path ([`.taskfiles/volsync/Taskfile.yaml`](../../.taskfiles/volsync/Taskfile.yaml))
- the same steps by hand, for when the task cannot run or the app does not fit the task's limits
- a restore into a new, separate claim, to inspect or copy files without touching the live volume

What is backed up, and how, is in [Backups](../backups.md).

## What the backups are

The shared component [`kubernetes/components/volsync`](../../kubernetes/components/volsync/) gives every app
(`APP` in its `ks.yaml`):

| Object | Name | What it does |
| --- | --- | --- |
| PVC | `<app>` | The app's volume. Its `dataSourceRef` points at `<app>-dst`, so a new claim starts from the latest local backup. |
| ReplicationSource | `<app>-local` | restic backup at 03:00 to the local repository, ZFS snapshot as copy method. Keeps 24 hourly and 14 daily. |
| ReplicationSource | `<app>-remote` | restic backup at 03:30 to the remote repository on Cloudflare R2. Keeps 14 daily. |
| Secret | `<app>-volsync-local-secret`, `<app>-volsync-remote-secret` | restic settings for each repository (`RESTIC_REPOSITORY`, `RESTIC_PASSWORD`, S3 keys), from ExternalSecrets. |
| ReplicationDestination | `<app>-dst` | Fills a newly created claim once (`trigger.manual: restore-once`). It does not touch a claim that already exists. |

Both repositories are **restic** (VolSync's `restic` mover), not kopia. The restic repository path is `volsync/<app>`
on both sides. Loki, Gatus, `mkfd` and `immich-pet-tagger` take only the secrets and ReplicationSources ("sources only" in
[Backups](../backups.md)): they have no `<app>-dst` and no `dataSourceRef`, so a new claim starts empty. Read the claim
name from the ReplicationSource's `spec.sourcePVC`: for Loki it differs from `APP`; for Gatus, `mkfd` and
`immich-pet-tagger` it is the same.
`task volsync:restore` works for `immich-pet-tagger`. It cannot work for `mkfd`: the Deployment is `freshrss-mkfd`, and
the Flux objects are `mkfd-backup` and `freshrss`. Use [Restore `mkfd` (FreshRSS feed filters)](#restore-mkfd-freshrss-feed-filters).

Pick the repository:

- `local`: faster, more snapshots. Use it unless it is lost or damaged.
- `remote`: the off-site copy, daily only. Use it after losing the local repository or the node.

## Before you start

- Run the commands from the repository root. mise sets `KUBECONFIG` to the repo's `kubeconfig`; see
  [`.claude/rules/taskfiles.md`](../../.claude/rules/taskfiles.md) to use another one. `cluster` below is the
  kube context name (`kubectl config current-context`).
- Find the app's namespace and names. The examples use `ns=self-hosted app=example`:

  ```sh
  kubectl get replicationsources -A | grep example
  ```

- A restore **replaces** everything on the volume. If the current data could still matter, take a backup of it
  first, or restore into a new claim (last section) and copy what you need.
- Check that a backup exists and is recent:

  ```sh
  kubectl -n self-hosted get replicationsource example-local example-remote \
    -o custom-columns=NAME:.metadata.name,LAST:.status.lastSyncTime,RESULT:.status.latestMoverStatus.result
  ```

  `Successful` alone does not prove there is data in the repository: list the snapshots (next step).

## List the snapshots

```sh
task volsync:list cluster=<context> ns=self-hosted app=example repo=local
```

It runs `restic snapshots` in a one-off Job with the app's restic secret and prints the table, newest last, with
"N snapshots" at the end. Count back from the newest to pick `previous`: `0` is the newest, `1` the one before it.

If restic says the repository is locked (a mover was killed mid-run), clear the stale lock first:
`task volsync:unlock cluster=<context> ns=self-hosted app=example repo=local`.

## Restore with the task

```sh
task volsync:restore cluster=<context> ns=self-hosted app=example repo=local previous=0
```

> **`previous` defaults to 2**, which skips the two newest snapshots and restores the third newest. Pass
> `previous=0` for the latest one. Set it on purpose every time.

Arguments: `cluster` (required), `app` (required), `ns` (default `default`, so always pass it), `repo`
(`local` or `remote`, default `local`), `previous` (default 2), `replicas` (default: the replica count before
the restore).

What it does, in order:

1. **Checks** that the repository has more than `previous` snapshots. VolSync calls a restore with no eligible
   snapshot "Successful" and restores nothing, so the task stops here, before any change.
2. **Suspends** the Flux Kustomization and HelmRelease `<app>`, pauses every ReplicationSource of the claim (so a
   scheduled backup never snapshots a half-restored volume), pauses the KEDA ScaledObject that targets the app at
   0 replicas (KEDA would scale it back up otherwise), scales the Deployment or StatefulSet to 0 and waits for its
   pods (`app.kubernetes.io/name=<app>`) to go.
3. **Wipes** the claim with a one-off Job (`wipe-<app>-<time>`). It runs as root without `privileged`, so the
   Pod Security baseline that app namespaces enforce admits its pod; a privileged Job would be created there, but its
   pod refused (`FailedCreate`), and the task would wait until its timeout.
4. **Restores** with a temporary ReplicationDestination `<app>-<time>`: `copyMethod: Direct` into the claim, the
   cache settings and mover UID/GID copied from `<app>-<repo>`. It waits up to 2 h for the result, then deletes it.
5. **Resumes** the HelmRelease, Kustomization, ReplicationSources and KEDA, and scales the app back to its replica
   count.

If any step after the check fails, the task prints what is left paused and the command to run it again. Paused
objects stay paused on purpose, so the app never starts on an empty volume. Fix the cause and run the command the
task prints: it carries `replicas=<original count>`. Do not rerun your first command as it was: the task reads the
current count, which is 0 once the app is scaled down, and the app would come back with no replicas. Or pass
`replicas=N` yourself.

The task's limits (also at the top of the Taskfile): the Flux Kustomization, HelmRelease, controller and claim are
all named `<app>`; the app has one Deployment or StatefulSet and one backed-up claim. Apps with extra controllers
on the same `app.kubernetes.io/name` label stop at the pod wait, and a CronJob-only app is not handled. Use the
manual path for those.

## Restore by hand

The same steps as the task, for when the task is unavailable or the app does not fit it. Set the values once in
a bash shell; the templates in `.taskfiles/volsync/templates/` read them through `envsubst`.

```bash
export cluster=<context> ns=self-hosted app=example repo=local previous=0
export ts="$(date +%H%M%S)"
source="${app}-${repo}"
k() { kubectl --context "$cluster" -n "$ns" "$@"; }

export claim="$(k get replicationsource "$source" -o jsonpath='{.spec.sourcePVC}')"
export puid="$(k get replicationsource "$source" -o jsonpath='{.spec.restic.moverSecurityContext.runAsUser}')"
export pgid="$(k get replicationsource "$source" -o jsonpath='{.spec.restic.moverSecurityContext.runAsGroup}')"
export cache_sc="$(k get replicationsource "$source" -o jsonpath='{.spec.restic.cacheStorageClassName}')"
export cache_capacity="$(k get replicationsource "$source" -o jsonpath='{.spec.restic.cacheCapacity}')"
export cache_access_mode="$(k get replicationsource "$source" -o jsonpath='{.spec.restic.cacheAccessModes[0]}')"
# Every ReplicationSource of the claim (local and remote), paused during the restore
sources="$(k get replicationsources --no-headers -o custom-columns=NAME:.metadata.name,PVC:.spec.sourcePVC \
  | awk -v c="$claim" '$2 == c {print $1}')"
echo "claim=$claim uid=$puid gid=$pgid cache=$cache_sc/$cache_capacity/$cache_access_mode sources=$sources"
```

Every value must be non-empty before you go on.

1. **Check the snapshot count.** Run the list Job and read "N snapshots"; N must be greater than `previous`:

   ```bash
   envsubst < .taskfiles/volsync/templates/list.tmpl.yaml | k apply -f -
   bash .taskfiles/volsync/scripts/job.sh "list-${app}-${repo}-${ts}" "$ns" "$cluster" list 300
   ```

2. **Stop everything that writes to the claim.** Note the replica count first, to restore it later:

   ```bash
   k get deploy,sts -l "app.kubernetes.io/name=${app}"          # name and replica count of each controller
   flux --context "$cluster" -n "$ns" suspend kustomization "$app"
   flux --context "$cluster" -n "$ns" suspend helmrelease "$app"
   for s in $sources; do
     k patch replicationsource "$s" --type merge -p '{"spec":{"paused":true}}'
   done
   k get scaledobjects.keda.sh                                    # silent-<app> targets the app, if any
   k annotate scaledobjects.keda.sh "silent-${app}" autoscaling.keda.sh/paused-replicas=0 --overwrite   # only if it exists
   k scale deployment/"$app" --replicas 0                         # or statefulset/<app>; every controller that mounts the claim
   k get pods -o wide | grep "$app"                               # wait until none mounts the claim
   ```

   A KEDA ScaledObject undoes a plain `scale 0`: annotate it, do not skip that line when it exists. For an app
   with several controllers or a CronJob, scale or suspend each one that mounts the claim.

3. **Wipe the claim.** The wipe Job deletes every file on it:

   ```bash
   envsubst < .taskfiles/volsync/templates/wipe.tmpl.yaml | k apply -f -
   bash .taskfiles/volsync/scripts/job.sh "wipe-${app}-${ts}" "$ns" "$cluster" wipe 7200   # logs end with "wiped"
   ```

   `job.sh` is what the task uses: it prints the logs, stops at once on a failed Job, and deletes a Job that has not
   finished when the time runs out, so a stuck wipe cannot run later. Do not use `k wait` here: it never sees a
   failed Job, and a Job that half-wiped the claim would only be found after the full timeout.

4. **Restore.** Create the ReplicationDestination from the template and wait for its result:

   ```bash
   envsubst < .taskfiles/volsync/templates/replicationdestination.tmpl.yaml | k apply -f -
   k get replicationdestination "${app}-${ts}" -w \
     -o custom-columns=LAST:.status.lastSyncTime,RESULT:.status.latestMoverStatus.result
   k get replicationdestination "${app}-${ts}" -o jsonpath='{.status.latestMoverStatus.logs}{"\n"}'
   k delete replicationdestination "${app}-${ts}"
   ```

   The `-w` watch does not end by itself: press Ctrl-C once RESULT shows a value.

   Read the logs before you go on. `No eligible snapshots found` means nothing was restored, even when the result
   says `Successful`: go back to step 1. Always delete the ReplicationDestination, also after a failure: a
   leftover one keeps retrying into the claim.

5. **Start it again**, in this order:

   ```bash
   flux --context "$cluster" -n "$ns" resume helmrelease "$app"
   flux --context "$cluster" -n "$ns" resume kustomization "$app"
   for s in $sources; do
     k patch replicationsource "$s" --type merge -p '{"spec":{"paused":null}}'
   done
   k annotate scaledobjects.keda.sh "silent-${app}" autoscaling.keda.sh/paused-replicas-   # only if you paused it
   k scale deployment/"$app" --replicas 1                         # the count you noted in step 2
   ```

   helm-controller does not scale the app back by itself when nothing in the release changed, so the `scale` is
   needed.

## Restore into a new claim

To look at a backup, or copy a few files out of it, restore into a scratch claim instead. The app keeps running and
its claim is not touched. Use the values from "Restore by hand" and a capacity at least the size of the data
(the app's `VOLSYNC_CAPACITY`, default 10Gi). Read it from the live claim:

```bash
claim=...   # the app's live claim name, as in "Restore by hand"
capacity="$(k get pvc "$claim" -o jsonpath='{.spec.resources.requests.storage}')"
k apply -f - <<YAML
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: ${app}-restore-check
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: ${cache_sc}
  resources:
    requests:
      storage: ${capacity}
---
apiVersion: volsync.backube/v1alpha1
kind: ReplicationDestination
metadata:
  name: ${app}-restore-check
spec:
  trigger:
    manual: restore-check-1
  restic:
    repository: ${app}-volsync-${repo}-secret
    copyMethod: Direct
    destinationPVC: ${app}-restore-check
    cacheStorageClassName: ${cache_sc}
    cacheAccessModes: [${cache_access_mode}]
    cacheCapacity: ${cache_capacity}
    cleanupCachePVC: true
    previous: ${previous}
    moverSecurityContext: {runAsUser: ${puid}, runAsGroup: ${pgid}, fsGroup: ${pgid}}
YAML
k get replicationdestination "${app}-restore-check" -w \
  -o custom-columns=LAST:.status.lastSyncTime,RESULT:.status.latestMoverStatus.result
```

The claim's storage class is the app's (`openebs-zfs-<recordsize>`, the same as the cache class). Mount
`${app}-restore-check` in a throwaway pod to read it; on a single node the scratch claim can sit next to the live
one. For a worked example with a throwaway app on the restored data, see the restore test in
[Logs: backup of Loki's volume](../logs-backup.md). Delete the ReplicationDestination, the pod and the claim when
you are done:

```bash
k delete replicationdestination "${app}-restore-check"
k delete pod "${app}-restore-check-reader"   # your throwaway pod; use its name
k delete pvc "${app}-restore-check"
```

## Restore `mkfd` (FreshRSS feed filters)

`mkfd` is a second claim of the `freshrss` HelmRelease, mounted only by the `freshrss-mkfd` Deployment. Its sources
come from the `mkfd-backup` Kustomization. There is no `mkfd-dst`: each path below creates its own
ReplicationDestination from the template. Run from the repository root in bash.

1. **Set the values** (all must be non-empty):

   ```bash
   export cluster=<context> ns=self-hosted app=mkfd repo=local previous=0
   export ts="$(date +%H%M%S)"
   k() { kubectl --context "$cluster" -n "$ns" "$@"; }
   export claim="$(k get replicationsource "mkfd-${repo}" -o jsonpath='{.spec.sourcePVC}')"   # mkfd
   export puid="$(k get replicationsource "mkfd-${repo}" -o jsonpath='{.spec.restic.moverSecurityContext.runAsUser}')"    # 0
   export pgid="$(k get replicationsource "mkfd-${repo}" -o jsonpath='{.spec.restic.moverSecurityContext.runAsGroup}')"   # 0
   export cache_sc="$(k get replicationsource "mkfd-${repo}" -o jsonpath='{.spec.restic.cacheStorageClassName}')"
   export cache_capacity="$(k get replicationsource "mkfd-${repo}" -o jsonpath='{.spec.restic.cacheCapacity}')"
   export cache_access_mode="$(k get replicationsource "mkfd-${repo}" -o jsonpath='{.spec.restic.cacheAccessModes[0]}')"
   echo "claim=$claim uid=$puid gid=$pgid cache=$cache_sc/$cache_capacity/$cache_access_mode"
   ```

2. **Check the snapshot count.** "N snapshots" must be greater than `previous`:

   ```bash
   envsubst < .taskfiles/volsync/templates/list.tmpl.yaml | k apply -f -
   bash .taskfiles/volsync/scripts/job.sh "list-mkfd-${repo}-${ts}" "$ns" "$cluster" list 300
   ```

### In place

3. **Stop the writers.** Suspend both Flux objects so they do not undo the scale or the pause, then pause both
   sources and scale the feed-filter Deployment to 0. The main FreshRSS Deployment keeps running:

   ```bash
   flux --context "$cluster" -n "$ns" suspend kustomization freshrss
   flux --context "$cluster" -n "$ns" suspend kustomization mkfd-backup
   flux --context "$cluster" -n "$ns" suspend helmrelease freshrss
   k patch replicationsource mkfd-local --type merge -p '{"spec":{"paused":true}}'
   k patch replicationsource mkfd-remote --type merge -p '{"spec":{"paused":true}}'
   k scale deployment/freshrss-mkfd --replicas 0
   k wait pod --for delete -l app.kubernetes.io/name=freshrss,app.kubernetes.io/controller=mkfd --timeout=2m
   ```

4. **Wipe the claim**, so files that are not in the snapshot do not stay behind (restic restores over existing files):

   ```bash
   envsubst < .taskfiles/volsync/templates/wipe.tmpl.yaml | k apply -f -
   bash .taskfiles/volsync/scripts/job.sh "wipe-mkfd-${ts}" "$ns" "$cluster" wipe 7200   # logs end with "wiped"
   ```

5. **Restore** into `mkfd` with a one-off ReplicationDestination `mkfd-<time>`:

   ```bash
   envsubst < .taskfiles/volsync/templates/replicationdestination.tmpl.yaml | k apply -f -
   k get replicationdestination "mkfd-${ts}" -w \
     -o custom-columns=LAST:.status.lastSyncTime,RESULT:.status.latestMoverStatus.result   # Ctrl-C once RESULT is set
   k get replicationdestination "mkfd-${ts}" -o jsonpath='{.status.latestMoverStatus.logs}{"\n"}'
   k delete replicationdestination "mkfd-${ts}"
   ```

   `No eligible snapshots found` in the logs means nothing was restored: do not resume yet, go back to step 2.

6. **Resume**, in this order:

   ```bash
   flux --context "$cluster" -n "$ns" resume helmrelease freshrss
   flux --context "$cluster" -n "$ns" resume kustomization freshrss
   flux --context "$cluster" -n "$ns" resume kustomization mkfd-backup
   k patch replicationsource mkfd-local --type merge -p '{"spec":{"paused":null}}'
   k patch replicationsource mkfd-remote --type merge -p '{"spec":{"paused":null}}'
   k scale deployment/freshrss-mkfd --replicas 1
   k rollout status deployment/freshrss-mkfd --timeout=5m
   ```

   Then take fresh backups: `task volsync:snapshot cluster=<context> ns=self-hosted app=mkfd repo=local`, then
   `repo=remote`.

### Into a new claim

3. **Restore into `mkfd-restore-check`.** The app keeps running and `mkfd` is not touched. Run the block in
   [Restore into a new claim](#restore-into-a-new-claim) with the values from step 1, **without its first line**
   (`claim=...`): step 1 already exported `claim` (`mkfd`), and pasting that line would overwrite it with the literal
   `...`, so `capacity` comes out empty and the claim is rejected. Start the paste at `capacity=`. The block creates
   the claim `mkfd-restore-check` (the live claim's size, class `$cache_sc`) and the ReplicationDestination
   `mkfd-restore-check`. Wait for RESULT, then check the logs for `No eligible snapshots found`:

   ```bash
   k get replicationdestination mkfd-restore-check -o jsonpath='{.status.latestMoverStatus.logs}{"\n"}'
   ```

4. **Read or copy files** with a throwaway pod (root, as the mover; the namespace allows it):

   ```bash
   k run mkfd-restore-check-reader --image=public.ecr.aws/docker/library/busybox:latest --restart=Never \
     --overrides='{"spec":{"containers":[{"name":"r","image":"public.ecr.aws/docker/library/busybox:latest","command":["sleep","3600"],"volumeMounts":[{"name":"d","mountPath":"/data"}]}],"volumes":[{"name":"d","persistentVolumeClaim":{"claimName":"mkfd-restore-check"}}]}}'
   k wait pod/mkfd-restore-check-reader --for condition=Ready --timeout=2m
   k exec mkfd-restore-check-reader -- ls -la /data
   k cp mkfd-restore-check-reader:/data/<file> ./<file>
   ```

   To switch the app to the restored files, copy them into the live claim with the in-place steps 3 and 6 around
   the copy, or use the in-place path.

5. **Clean up:**

   ```bash
   k delete pod mkfd-restore-check-reader
   k delete replicationdestination mkfd-restore-check
   k delete pvc mkfd-restore-check
   ```

For `mkfd`, the checks in [Verify](#verify) use `-l app.kubernetes.io/name=freshrss,app.kubernetes.io/controller=mkfd`
for the pods, the `freshrss` and `mkfd-backup` Kustomizations and the `freshrss` HelmRelease, and `mkfd-local` and
`mkfd-remote`.

## Verify

After either restore path:

1. The app's pods are `Running` and ready: `kubectl -n self-hosted get pods -l app.kubernetes.io/name=example`.
2. Flux is back: `flux -n self-hosted get kustomization example` and `flux -n self-hosted get helmrelease example`
   show `Ready True` and not suspended.
3. The ReplicationSources are no longer paused:
   `kubectl -n self-hosted get replicationsource example-local example-remote -o custom-columns=NAME:.metadata.name,PAUSED:.spec.paused`
   shows `<none>`.
4. A KEDA-scaled app has no `autoscaling.keda.sh/paused-replicas` annotation left on its ScaledObject.
5. The data is what you expected: open the app and check something that changed recently, or the file dates on
   the volume.
6. Take a fresh backup of the restored state, so the next scheduled run is not the first record of it:
   `task volsync:snapshot cluster=<context> ns=self-hosted app=example repo=local`, then `repo=remote`.

## Whole cluster

On a rebuilt cluster, each claim with an `<app>-dst` is new, so `<app>-dst` fills it from the latest **local**
backup on first create; no task is needed. That path needs the local repository, and it fails in two ways:

- **Repository unreachable:** the claim stays `Pending`, because its `dataSourceRef` still points at `<app>-dst`.
- **Repository reachable but empty or re-created:** VolSync reports "No eligible snapshots found" as Successful. The
  claim is populated empty and the app starts on empty data, with no warning.

In either case, once the rebuild is done, restore each app from the remote repository:
`task volsync:restore cluster=<context> ns=<ns> app=<app> repo=remote previous=0`. Pause the app's
ReplicationSources first (or finish before 03:00, when the nightly backups run), so an empty volume is not taken as
the newest backup.

The sources-only claims have no `<app>-dst`, so a rebuild creates them **empty** and their apps start on empty
data: Gatus (`gatus`), Loki (`storage-loki-0`), `mkfd` and `immich-pet-tagger`. Their sources still run at 03:00
(local) and 03:30 (remote) and would store the empty volume as the newest snapshot, so a later `previous=0`
restore would bring back nothing. Restore each one explicitly after the rebuild, and pause its ReplicationSources
first or finish before 03:00:

- `immich-pet-tagger`: `task volsync:restore cluster=<context> ns=self-hosted app=immich-pet-tagger previous=0`
  (add `repo=remote` if the local repository is lost).
- Gatus: `task volsync:restore cluster=<context> ns=observability app=gatus previous=0`; the task reads the claim
  from `gatus-local`.
- `mkfd`: [Restore `mkfd` (FreshRSS feed filters)](#restore-mkfd-freshrss-feed-filters), in place.
- Loki: the live restore in [Logs: backup of Loki's volume](../logs-backup.md).

To restore every app on a running cluster, the Taskfile has a one-line loop above the `restore` task (4 at a time,
from the local repositories). The loop passes no `previous=`, so it restores the third newest snapshot of every app.
Add `previous=0` to its `task volsync:restore` call to restore the latest.
