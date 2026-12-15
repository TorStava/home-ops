# Trivy Operator

Trivy scans images and audits workload configurations in `self-hosted`. It stores findings as `VulnerabilityReport` and `ConfigAuditReport` resources in that namespace. The upstream Helm chart manages the operator and its report CRDs; local Roles and RoleBindings scope workload access to `self-hosted` and `security`. Configuration auditing also registers cluster-scoped watches for persistent volumes, CRDs, cluster RBAC and their audit reports; the ClusterRole `trivy-operator-cluster-read` permits these watches and, for `clusterconfigauditreports` only, also writes. Without the write verbs the operator logs `clusterconfigauditreports ... is forbidden` and the PersistentVolume reconciler fails (seen on the 14 Dec 2026 resume). With the default `trivy.supportedConfigAuditKinds` only PersistentVolumes get a ClusterConfigAuditReport (CRDs and ClusterRoleBindings are not in the default list, and ClusterRole is skipped while the RBAC assessment scanner is disabled), so expect one report per PersistentVolume. The alternative that keeps cluster report writes denied is removing PersistentVolume from that value. Scan jobs run in `security`, one at a time, with CPU, memory and ephemeral-storage limits. For private images, the operator reads existing workload image pull credentials through a Role scoped to `self-hosted`. Trivy runs in ClientServer mode: a built-in Trivy server (a StatefulSet in `security`, enabled with `operator.builtInTrivyServer`) owns the vulnerability and Java databases and the layer cache, and every scan container talks to it. Each regular and init container in a workload creates a parallel scanner container with a limit of 200m CPU, 1 GiB memory and 4 GiB ephemeral storage (2 GiB evicted scan pods earlier: "Pod ephemeral local storage usage exceeds the total limit of containers 2Gi"; Jobs have `backoffLimit: 0`, so an eviction fails the scan). A two-container workload can therefore have up to 400m CPU, 2 GiB memory limits and 8 GiB ephemeral storage in its scan Job, in addition to the operator and the server. A ResourceQuota scoped to the scanner priority class caps aggregate scanner CPU limits at 1 CPU and memory limits at 6 GiB (requests at 1 CPU and 2.5 GiB) without constraining other security workloads. That permits five scanner containers (1 GiB each) and thus 20 GiB of ephemeral-storage limits; scans run one at a time, so check the node has that free disk before resuming. This admits Afterword (three containers) and Paperless (five containers). Kubernetes does not support scoping an ephemeral-storage quota by priority class; revisit that calculation if scanner limits change. A workload with more than five containers exceeds that cap and its scan Job cannot start; adjust the budget deliberately before adding such a workload.

When adding a private app in `self-hosted`, add its image pull Secret name to the [Trivy Role's allowlist](../kubernetes/apps/self-hosted/trivy-image-pull-rbac.yaml).

## First run

1. Wait for the HelmRelease to become ready with `kubectl -n security wait helmrelease/trivy-operator --for=condition=Ready --timeout=10m`.
2. Check for both report kinds with `kubectl -n self-hosted get vulnerabilityreports,configauditreports`. Allow the initial scan queue to drain and verify that vulnerability reports carry the app instance label for Turvis, Slektly and Afterword.
3. Once reports exist, run `kubectl -n security port-forward deploy/trivy-operator 8080:8080` in one terminal. In another, run `curl -fsS -m 10 localhost:8080/metrics | grep -c '^trivy_image_vulnerabilities'`: it should return promptly with a non-zero count. Stop the port-forward, confirm the `trivy-operator` Prometheus target is up, and open **Kubernetes → Trivy Operator** in Grafana. Gatus checks `/readyz/` through the internal gateway.

After an RBAC change, confirm the operator stays running for at least six minutes, then check its logs for forbidden errors and confirm both report kinds appear. The workload controller watches SBOM and exposed-secret reports even while those scanners are disabled. The findings metrics collector lists infra-assessment and cluster-compliance reports on every scrape. These four report types need read-only access even when their scanners are disabled. Only `clusterconfigauditreports` among the cluster-scoped kinds is writable.

If reports are missing, check `kubectl -n security logs deployment/trivy-operator` and `kubectl -n security get jobs` for database download errors, image registry authentication failures or scan timeouts.

## Alert

`TrivyProductionCriticalVulnerability` fires once per production workload instance when at least one reported image has one or more critical findings for 15 minutes. The rule uses the workload's `app.kubernetes.io/instance` label to match `turvis`, instances starting with `turvis-`, `slektly` and `afterword`. A firing alert stays active for one hour after the condition clears, covering temporary gaps while expired reports are rescanned. Grafana shows totals across workload reports, so the same CVE can count more than once when an image is reused. Open the image's vulnerability report to find its CVEs and fixed versions.

## Where scan data lives

Scan Jobs must not write heavily to the node's system disk, which also holds etcd: a scan wrote about 40 MB/s to its ephemeral storage there and pushed WAL fsync p99 to 240 ms (home-ops#1702).

History: a hostPath cache (#1725) was refused because the `security` namespace enforces PodSecurity baseline, which forbids hostPath. A memory-backed `emptyDir` shared by all scanner containers (#1727) moved the writes off disk (measured cache: 1.9 GiB of a 3 GiB cap), but a multi-container workload failed with `unable to initialize cache ... cache may be in use by another process: timeout`: the containers start together and contend for Trivy's file-system cache lock on the one shared directory. The chart cannot serialise container start or raise that timeout, so scans moved to ClientServer mode.

- The Trivy server (`trivy-operator-trivy-server-0`, one replica) is the only process that downloads and holds the databases (about 1.1 GiB compressed, about 1.9 GiB extracted) and caches layer analysis. It stores them on a 5 GiB PVC (`openebs-zfs-128k`, the data pool, not the system disk), so the databases are downloaded once and refreshed in place instead of once per scan.
- Scan containers run `trivy image` against the server. They hold no database and no shared cache, so there is no lock to contend for and the custom Memory `emptyDir` is gone. Their own `/tmp` is the chart's `emptyDir` on the system disk; it holds only analyzer temp files and streamed layers, so the sustained write rate of #1702 should not return, but watch it.
- The server is reachable inside the cluster only; no route or Gateway exposes it. The `security` namespace has no default-deny policy, so scan pods reach it without an extra policy. Add one for port 4954 if a default-deny is ever introduced.
- If a scan pod is Evicted, raise its ephemeral-storage limit. If the server pod is OOMKilled or its PVC fills, raise `trivy.resources.limits.memory` (the server shares the value) or `trivy.storageSize`; a PVC cannot shrink.
- If etcd latency still rises during scans, the remaining levers are fewer scans (`operator.scannerReportTTL`, 24h) or keeping Trivy suspended until etcd moves off the shared disk (#1703).

## Resuming after a suspend

Use this for any suspend and resume of the operator:

1. Check the node headroom first: up to 1 GiB per scanner container (5 GiB for a five-container workload such as Paperless) plus the Trivy server. `kubectl top node` against the node's allocatable memory must leave that much free beyond current use.
2. `flux -n security resume helmrelease trivy-operator`, then `kubectl -n security scale deploy/trivy-operator --replicas=1` (the HelmRelease has no drift detection, so resume does not undo a manual scale to 0).
3. `kubectl -n security logs deploy/trivy-operator | grep -c forbidden` should print 0.
4. `kubectl -n security get jobs -w`: one scan Job completes and no pod is Evicted.
5. Check the server: `kubectl -n security get pod,pvc -l app.kubernetes.io/name=trivy-operator` shows the server pod Running with a Bound PVC, and its first start downloads the databases (`kubectl -n security logs sts/trivy-operator-trivy-server`). A multi-container workload (Afterword, Paperless) now gets a VulnerabilityReport per container without the cache lock error. In Prometheus, `rate(node_disk_written_bytes_total[1m])` for the system disk device should show no sustained 40 MB/s during a scan.
6. Compare `kubectl get clusterconfigauditreports --no-headers | wc -l` with `kubectl get pv --no-headers | wc -l`.
7. Watch etcd for 30 minutes: `histogram_quantile(0.99, sum by (le) (rate(etcd_disk_wal_fsync_duration_seconds_bucket[5m])))` stays flat and below 100 ms (it spiked once on the first resume).
8. If p99 goes above 100 ms, suspend again: `flux -n security suspend helmrelease trivy-operator`, then scale to 0.

Concurrency stays at one scan Job; do not raise it.
