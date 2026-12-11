# ADR 0009. Isolate automated VolSync restore tests

The monthly restore check runs in a dedicated namespace. A namespace-scoped ServiceAccount
can manage test destinations, claims and verifier pods. External Secrets supplies the local
restic configurations for the two test repositories in the same namespace as their movers.

The test creates a fresh PVC from VolSync's CSI snapshot and mounts it read-only. The Job owns
each object it creates, allowing Kubernetes to finish cleanup if the runner is interrupted.
Prometheus tracks the CronJob's last successful run and alerts when success is overdue.
Both `VolSyncRestoreTestFailed` and `KubeJobFailed` notify Pushover when a restore Job fails.
See the [operator runbook](../runbooks/volsync-restore-test.md).
