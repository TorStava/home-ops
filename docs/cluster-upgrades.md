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

## Run the upgrade

Follow the [upgrade runbook](runbooks/upgrade-talos-kubernetes.md) for each approved version PR:
what to pause (Renovate merges, the Flux source), the preflight on Flux, backups, alerts and a fresh
etcd snapshot, the order (Talos, then Kubernetes), the checks after each step, resuming and rollback.
