# Talos and Kubernetes upgrades

Review the Renovate version PR and the upstream release notes. Check the Talos support matrix and
plan one supported minor step at a time, using separate Talos and Kubernetes version bumps. If the
Kubernetes target needs a newer Talos release, finish and verify Talos first. Record the proposed
maintenance window in UTC and allow time for a full outage and recovery. A version PR merge updates
[`talos/talenv.yaml`](../talos/talenv.yaml). Tor's explicit go in the agreed window is required before
running either upgrade task. See [ADR 0008](adr/0008-manual-talos-kubernetes-upgrades.md).

## Dry run

Review from a checkout of the proposed version PR, with the usual operator kubeconfig and Talos
credentials. Set `NODE_IP` locally to the control plane's management address.

- **Talos Linux.** Run `talosctl --nodes "$NODE_IP" version` and
  `task --dry talos:upgrade-node IP="$NODE_IP"`. Review the generated task for the selected node,
  the configured Image Factory installer and target tag, and `--drain=false` for the single node.
  Use a registry manifest inspection to verify the target installer exists for the node architecture.
  The task dry run prints the planned command. Talos 1.13's OS upgrade has no read-only upgrade-plan flag.
- **Kubernetes.** Run the upstream CLI in dry-run mode against the current control plane, using the
  version proposed in the PR. Review the control plane, kubelet and manifest plan. Run this again
  after any prerequisite Talos upgrade.

  ```sh
  KUBERNETES_VERSION=$(yq -e '.kubernetesVersion' talos/talenv.yaml) &&
    talosctl --nodes "$NODE_IP" upgrade-k8s --to "$KUBERNETES_VERSION" --dry-run
  ```

[Talos OS upgrade guide](https://docs.siderolabs.com/talos/v1.13/configure-your-talos-cluster/lifecycle-management/upgrading-talos)
· [Kubernetes CLI dry-run flag](https://github.com/siderolabs/talos/blob/v1.13.12/cmd/talosctl/cmd/talos/upgrade-k8s.go)

## Before each live step

1. Confirm Tor's go and the open maintenance window. From an operator workstation, verify Talos API
   access and follow `talosctl health`. Have the out-of-band console available.
2. Check `flux get kustomizations --all-namespaces`. Every Kustomization must be Ready at its current
   generation. Wait for reconciliation to finish and investigate anything suspended or unhealthy.
3. Check backup freshness for every expected source in the [backup inventory](backups.md). Compare
   each VolSync ReplicationSource's `status.lastSyncTime` against the 26-hour alert threshold and
   check the last result. For each backed-up CNPG cluster, confirm a successful Barman base backup
   within 36 hours and verify WAL archiving is healthy. Missing timestamps, missing expected sources,
   or errors block the upgrade.
4. In Prometheus, confirm monitoring and its scrapes are healthy and query
   `ALERTS{alertstate="firing",severity="critical"}`. Resolve every result before proceeding. If
   monitoring or backup data is unavailable, postpone.
5. Save a fresh etcd snapshot to protected storage off the node using
   `talosctl --nodes "$NODE_IP" etcd snapshot pre-upgrade.etcd`. Confirm the snapshot succeeded and
   that the recovery machine config and credentials are available off-node. Keep the previous
   version and installer reference for recovery.

From the merged revision of the approved version PR, run `task talos:upgrade-node IP="$NODE_IP"`
for Talos or `task talos:upgrade-k8s` for Kubernetes. After either command, check the running
version, node readiness, Flux readiness, app availability and alerts before declaring it complete.
Repeat preflight and obtain approval for the next version PR.

## Rollback and recovery

- **Talos upgrade failed.** Stop the sequence. Check the running version first because a failed
  boot can already have fallen back. If the new OS is running and the prior boot slot is available,
  run `talosctl --nodes "$NODE_IP" rollback` from the operator workstation. If the API is unreachable,
  use the out-of-band console to inspect boot and recover the prior installation.
- **Kubernetes upgrade failed.** Stop the sequence and inspect the API server, etcd and component
  versions. If the supported upgrade can be completed safely, fix the cause and complete it with
  Tor's approval. For an unrecoverable control plane, follow Talos disaster recovery with the
  pre-upgrade machine configuration, compatible versions and off-node etcd snapshot. Once the
  recovery node is configured and ready to bootstrap a fresh etcd instance, use
  `talosctl --nodes "$NODE_IP" bootstrap --recover-from=pre-upgrade.etcd`. Restoring etcd returns
  Kubernetes state to the snapshot time. Recover application data separately if needed.
- After recovery, verify versions, node and Flux readiness, application health and backup status.
  If the approved version was abandoned, revert its version bump through Git so the repo matches the
  recovered state. A Git revert changes the pin only.

[Talos OS rollback guide](https://docs.siderolabs.com/talos/v1.13/configure-your-talos-cluster/lifecycle-management/upgrading-talos)
· [Talos CLI snapshot recovery](https://github.com/siderolabs/talos/blob/v1.13.12/cmd/talosctl/cmd/talos/bootstrap.go)
