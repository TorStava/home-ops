# ADR 0005 — Schedule Talos etcd snapshots in Kubernetes

The Kubernetes API state lives on the single Talos node. An off-node etcd snapshot preserves this state for a control-plane rebuild.

Run a Kubernetes CronJob daily at 02:00 UTC. The init container runs `talosctl etcd snapshot` with an `os:etcd:backup` client identity. External Secrets supplies that identity and a separate bucket-scoped R2 credential. The workload needs neither an admin Talos certificate nor a Kubernetes API token. The snapshot stays in a memory-backed volume until the upload container encrypts its contents and filename with rclone crypt and sends it to the existing R2 service over HTTPS. The decryption material must also be available outside the cluster.

Configure R2 to expire objects under `etcd/` after 14 days. Expiration then continues even during a cluster outage. Failed jobs use the existing `KubeJobFailed` alert, and the CronJob retains the most recent failed Job for inspection. The in-cluster schedule shares the cluster's availability. A prolonged outage stops new snapshots, and the failed-Job alert requires Kubernetes and Prometheus to be running. A Taskfile and systemd timer on an operator host would require a separate scheduler, secret delivery path, and alert integration.

See the [etcd recovery runbook](../runbooks/restore-etcd.md) for provisioning, validation, and recovery.
