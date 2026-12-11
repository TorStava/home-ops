# ADR 0005. Isolate automated VolSync restore tests

The monthly restore check runs in a dedicated namespace. A namespace-scoped ServiceAccount
can manage test destinations, claims and verifier pods. External Secrets supplies the local
restic configurations for the two test repositories in the same namespace as their movers.

The test creates a fresh PVC from VolSync's CSI snapshot and mounts it read-only. The Job owns
each object it creates, allowing Kubernetes to finish cleanup if the runner is interrupted.
Prometheus and Alertmanager use Job completion and failure states to record the result and
alert on failures. See the [operator runbook](../runbooks/volsync-restore-test.md).
