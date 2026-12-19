# Keep Talos and Kubernetes upgrades operator-triggered

Status: accepted for the single-node cluster (#1349).

## Context

Renovate proposes version changes in [`talos/talenv.yaml`](../../talos/talenv.yaml).
The version PRs (#939 and #614) are the entry point for reviewing release order and scheduling downtime.
The sole node runs the Kubernetes API, etcd, storage workloads and any in-cluster upgrade controller.

## Evaluation

Tuppr supports both upgrade kinds, cron-based maintenance windows, CEL checks over Kubernetes resources,
and explicit suspension. Its Talos upgrade path accounts for single-node drain behavior. The window
controls when work may start, and a separate approval gate would be needed for each version bump.
[Tuppr Talos upgrades](https://github.com/home-operations/tuppr/blob/703c5c5bd14a2ac10e46de393a1aa6820c7b0ed3/docs/src/content/docs/talos-upgrades.md)
· [Kubernetes upgrades](https://github.com/home-operations/tuppr/blob/703c5c5bd14a2ac10e46de393a1aa6820c7b0ed3/docs/src/content/docs/kubernetes-upgrades.md)
· [Suspension and recovery](https://github.com/home-operations/tuppr/blob/703c5c5bd14a2ac10e46de393a1aa6820c7b0ed3/docs/src/content/docs/operations.md)

Flux readiness can be checked through the Kubernetes API. Backup and alert gates also need to prove
coverage and freshness. For example, a disappeared backup metric can leave a stale-backup query empty,
and a Kubernetes object health check alone doesn't establish whether Prometheus has a firing critical alert.
An automated gate would have to fail closed when data or monitoring is unavailable.

Tuppr's documented setup grants its Kubernetes namespace access to Talos `os:admin`. Running the upgrade
from inside the cluster would add that privileged path and place its controller and Jobs on the same node
as the services they are upgrading. An external operator can still reach the Talos API or use the console
when Kubernetes is down. [Tuppr prerequisites](https://github.com/home-operations/tuppr/blob/703c5c5bd14a2ac10e46de393a1aa6820c7b0ed3/docs/src/content/docs/requirements.md)

## Decision

Defer Tuppr. Keep the Renovate version PR as the trigger to plan an upgrade. Its merge records the
reviewed version. Tor gives the go for a specific maintenance window and starts each upgrade from
outside the cluster after checking Flux, backups and alerts. Use [Cluster upgrades](../cluster-upgrades.md) and its [runbook](../runbooks/upgrade-talos-kubernetes.md)
for preflight, ordering and recovery.

Revisit if the cluster gains an independent execution location or another node. Before adopting a
controller, demonstrate per-version approval, fail-closed health gates, and recovery from a lost API
in a disposable cluster. Include the configured installer image and the single-node outage in that exercise.
