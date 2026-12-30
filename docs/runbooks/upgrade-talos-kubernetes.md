# Upgrade Talos and Kubernetes on the single node

The step-by-step procedure for one approved version PR (label `upgrade/talos-manual`). Planning, the
support matrix and the dry run are in [Cluster upgrades](../cluster-upgrades.md); the reasons for a
manual upgrade are in [ADR 0008](../adr/0008-manual-talos-kubernetes-upgrades.md). There is one node:
every step below is a full outage of the Kubernetes API and every app.

Order: **Talos first, then Kubernetes**, one supported minor step at a time, each from its own
version PR. Finish and verify a step (section 4 or 6) before you start the next one. Tor's explicit
go for the window is required before section 3.

Run every command from an operator workstation in a checkout of `main` at the merged version PR,
with the repo's tools (`mise install`) and the operator kubeconfig and talosconfig. The examples use a
placeholder address: set your own locally, never in a file.

```sh
NODE_IP=192.0.2.10
yq '.talosVersion, .kubernetesVersion' talos/talenv.yaml
talosctl version --client
```

The client `talosctl` pinned in `.mise.toml` must not be older than the target Talos release.

## 1. Plan the window

- Pick a window outside the nightly backups so a snapshot is not cut by a reboot: CNPG base backups
  (`@daily`, 00:00 UTC), the etcd snapshot CronJob (02:00 UTC) and VolSync (03:00 and 03:30). Allow
  time for a full outage and a recovery.
- Have the out-of-band console for the node at hand: it is the only way in if the Talos API does
  not come back.

## 2. Pause

- **Renovate.** Its automerges keep landing in `main` during the window. Do not merge anything by
  hand, and leave the other `upgrade/talos-manual` PR (the next step) unmerged until this step is
  verified. The Flux pause below keeps merged changes off the cluster.
- **Flux.** First let Flux apply the merged version PR: its group also bumps the `talosctl` image of
  the etcd snapshot CronJob, which must match the node release. Wait until the `flux-system`
  source shows the merge commit and every Kustomization is Ready, then stop Flux from pulling `main`:

  ```sh
  flux get sources git -n flux-system
  flux suspend source git flux-system -n flux-system
  flux get sources git -n flux-system   # SUSPENDED True
  ```

  The controllers keep running and keep the cluster at that revision. Nothing else needs pausing:
  the Talos upgrade task runs without a drain (`--drain=false`), and the reboot stops every pod.

  One exception: fence the Docker runner jobs before the reboot. Their scratch volumes are ZVOLs mounted in
  the pod, and a reboot with one mounted can hang the ZFS export at shutdown (see
  [Runner storage](../actions-runners.md#runner-storage)). Pause the Docker scale sets with the cluster-side
  steps in [Before any node reboot](../actions-runners.md#before-any-node-reboot). They work while the Git
  source is suspended. The pause is undone in section 7.

## 3. Preflight

Each item blocks the upgrade until it passes. If monitoring or backup data is missing, postpone.

1. Talos and the node are healthy:

   ```sh
   talosctl --nodes "$NODE_IP" health --wait-timeout 5m
   talosctl --nodes "$NODE_IP" version
   talosctl --nodes "$NODE_IP" etcd status
   kubectl get nodes -o wide
   ```

2. Flux is healthy at the current revision. Both commands must list nothing:

   ```sh
   flux get kustomizations -A --status-selector ready=false
   flux get helmreleases -A --status-selector ready=false
   ```

3. VolSync backups are recent. Every ReplicationSource in the [backup inventory](../backups.md) must
   show a `lastSyncTime` within 26 hours (the `VolSyncBackupStale` threshold) and `Successful`:

   ```sh
   kubectl get replicationsources -A -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,LAST:.status.lastSyncTime,RESULT:.status.latestMoverStatus.result'
   ```

4. CNPG backups are recent. Each cluster needs a completed base backup within 36 hours
   (`CNPGBackupStale`) and `ContinuousArchiving` True:

   ```sh
   kubectl get backups.postgresql.cnpg.io -A --sort-by=.status.stoppedAt
   kubectl get clusters.postgresql.cnpg.io -A -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,STATUS:.status.phase,ARCHIVING:.status.conditions[?(@.type=="ContinuousArchiving")].status'
   ```

5. The off-node etcd backup is recent (within 26 hours of the 02:00 UTC run):

   ```sh
   kubectl -n kube-system get cronjob etcd-backup -o jsonpath='{.status.lastSuccessfulTime}{"\n"}'
   ```

6. No critical alert fires. In Prometheus, `ALERTS{alertstate="firing",severity="critical"}` returns
   nothing, and the scrape targets are up.
7. Take a fresh etcd snapshot and keep it off the node, next to the recovery machine config and
   credentials. Note the current Talos and Kubernetes versions and the installer image for rollback.

   ```sh
   umask 077
   talosctl --nodes "$NODE_IP" etcd snapshot ./pre-upgrade.etcd
   ```

## 4. Upgrade Talos

Right before the upgrade, repeat the pod and PVC check from [Before any node reboot](../actions-runners.md#before-any-node-reboot):
no Docker runner pod and no `openebs-zfs-xfs-16k` claim may exist, and the sets must still be paused.

```sh
task talos:upgrade-node IP="$NODE_IP"
```

The task reads the installer image for the node from `talos/talconfig.yaml` and the tag from
`talos/talenv.yaml`, and upgrades with `--drain=false --timeout=10m`. The node reboots. Then check:

```sh
talosctl --nodes "$NODE_IP" health --wait-timeout 15m
talosctl --nodes "$NODE_IP" version          # Server Tag is the target
talosctl --nodes "$NODE_IP" etcd status
kubectl get --raw='/readyz?verbose'
kubectl get nodes -o wide                    # Ready, OS image shows the target
cilium status --wait
kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded
kubectl get clusters.postgresql.cnpg.io -A   # each "Cluster in healthy state"
```

Wait for pods to settle (CNPG, Dragonfly and the VolSync-backed apps take a few minutes). Check the
critical alerts again. Then prove that the etcd snapshot client works against the new release:

```sh
job="etcd-backup-post-upgrade-$(date -u +%s)"
kubectl -n kube-system create job --from=cronjob/etcd-backup "$job"
kubectl -n kube-system wait --for=condition=Complete --timeout=21m "job/$job"
```

If any check fails, stop and go to [Rollback](#rollback). A Kubernetes step that needs this Talos
release starts only after these checks pass.

## 5. Upgrade Kubernetes

Merge the Kubernetes version PR only now and pull `main`. It changes only `talos/talenv.yaml`, which
Flux does not read, so the Flux source stays suspended. Repeat the dry run from
[Cluster upgrades](../cluster-upgrades.md#dry-run) against the upgraded node. Run the short
preflight again (items 1, 2, 6 and 7 of section 3), then:

```sh
task talos:upgrade-k8s
```

The task reads `kubernetesVersion` from `talos/talenv.yaml` and runs `talosctl upgrade-k8s`, which
rolls the API server, controller manager, scheduler, kube-proxy (if enabled) and kubelet in turn.

## 6. Check after Kubernetes

```sh
kubectl version                              # Server Version is the target
kubectl get nodes -o wide                    # Ready, kubelet version is the target
kubectl get --raw='/readyz?verbose'
talosctl --nodes "$NODE_IP" health --wait-timeout 10m
kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded
kubectl get clusters.postgresql.cnpg.io -A
```

Check the critical alerts once more.

## 7. Resume

First read what Renovate merged during the window, because it all applies at once when you resume
(`git log --oneline <version-PR-merge>..origin/main`, after `git fetch`). Then:

```sh
flux resume source git flux-system -n flux-system
# undo the Docker runner pause: resume the suspended HelmReleases and the ResourceSet
# (steps in actions-runners.md, "Before any node reboot")
task reconcile
flux get kustomizations -A --status-selector ready=false
flux get helmreleases -A --status-selector ready=false
```

Both `flux get` commands must list nothing. The next nightly VolSync, CNPG and etcd backups must
succeed; check them the next morning as in section 3.

## Rollback

- **Talos upgrade failed.** Stop. Check the running version first: a failed boot can already have
  fallen back to the previous slot. If the new release is running and the previous slot is there,
  roll back (the node reboots). First repeat the Docker runner check from section 4: no Docker pod or
  `openebs-zfs-xfs-16k` claim, sets still paused (re-run the pause if Flux or ARC resumed them):

  ```sh
  talosctl --nodes "$NODE_IP" rollback
  ```

  If the Talos API does not answer, use the out-of-band console to inspect the boot and recover the
  previous installation.
- **Kubernetes upgrade failed.** Stop and inspect the API server, etcd and the component versions
  (`talosctl --nodes "$NODE_IP" logs kubelet`, `talosctl --nodes "$NODE_IP" service`). Kubernetes does
  not support a downgrade: when the cause can be fixed, complete the upgrade with Tor's go. For a
  control plane that cannot recover, follow Talos disaster recovery with the pre-upgrade machine
  config, compatible versions and the snapshot from section 3. Once the node is ready to bootstrap a
  fresh etcd, restore it:

  ```sh
  talosctl --nodes "$NODE_IP" bootstrap --recover-from=./pre-upgrade.etcd
  ```

  The [etcd recovery runbook](restore-etcd.md) covers the full procedure and the off-node snapshots.
  Restoring etcd returns the Kubernetes state to the snapshot time; restore volume and database
  contents separately from the [backup inventory](../backups.md) if needed.
- **After any rollback**, run the checks from section 4 or 6, then revert the version bump in Git so
  `talos/talenv.yaml` matches the running cluster (a revert changes the pin only), and resume Flux
  (section 7).

[Talos OS upgrade and rollback](https://docs.siderolabs.com/talos/v1.13/configure-your-talos-cluster/lifecycle-management/upgrading-talos)
· [Talos disaster recovery](https://docs.siderolabs.com/talos/v1.13/build-and-extend-talos/cluster-operations-and-maintenance/disaster-recovery)
· [Talos CLI snapshot recovery](https://github.com/siderolabs/talos/blob/v1.13.12/cmd/talosctl/cmd/talos/bootstrap.go)
