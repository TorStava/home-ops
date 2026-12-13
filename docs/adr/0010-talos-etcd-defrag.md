# ADR 0010 — Schedule Talos etcd defragmentation in Kubernetes

Talos runs the cluster's single etcd member as a system service. Run `talosctl etcd defrag` against that member from a CronJob on Sundays at 04:00 UTC, two hours after the daily snapshot starts. A live defrag can temporarily block reads and writes on the member, which can interrupt the Kubernetes API on a single-node cluster. The CronJob forbids overlapping scheduled runs, skips starts more than 15 minutes late, and gives a run at most ten minutes with no retry. The existing `KubeJobFailed` alert reports failures while Kubernetes and Prometheus are healthy.

Talos v1.14.8 authorizes defragmentation with `os:operator`. Use a dedicated expiring Talos client certificate delivered by External Secrets. This role also permits operations such as rebooting the node, so restrict access to the Secret and to workloads that can mount it. The pod uses neither a Kubernetes API token nor host mounts. Calling the Talos API keeps etcd's own certificates and data on the node.

See the [operator runbook](../runbooks/defrag-etcd.md) for credential setup and verification.
