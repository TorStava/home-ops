# Trivy Operator

Trivy scans images and audits workload configurations in `self-hosted`. It stores findings as `VulnerabilityReport` and `ConfigAuditReport` resources in that namespace. The upstream Helm chart manages the operator and its report CRDs; local Roles and RoleBindings scope workload access to `self-hosted` and `security`. Configuration auditing also registers cluster-scoped watches for persistent volumes, CRDs, cluster RBAC and their audit reports; the ClusterRole `trivy-operator-cluster-read` permits these watches and, for `clusterconfigauditreports` only, also writes. Without the write verbs the operator logs `clusterconfigauditreports ... is forbidden` and the PersistentVolume reconciler fails (seen on the 14 Dec 2026 resume). With the default `trivy.supportedConfigAuditKinds` only PersistentVolumes get a ClusterConfigAuditReport (CRDs and ClusterRoleBindings are not in the default list, and ClusterRole is skipped while the RBAC assessment scanner is disabled), so expect one report per PersistentVolume. The alternative that keeps cluster report writes denied is removing PersistentVolume from that value. Scan jobs run in `security`, one at a time, with CPU, memory and ephemeral-storage limits. For private images, the operator reads existing workload image pull credentials through a Role scoped to `self-hosted`. Trivy downloads its databases on demand and uses temporary storage. Each regular and init container in a workload creates a parallel scanner container with a limit of 200m CPU, 512 MiB memory and 4 GiB ephemeral storage (2 GiB evicted scan pods: "Pod ephemeral local storage usage exceeds the total limit of containers 2Gi"; Jobs have `backoffLimit: 0`, so an eviction fails the scan). A two-container workload can therefore use up to 400m CPU, 1 GiB memory and 8 GiB ephemeral storage in its scan Job, in addition to the operator. A ResourceQuota scoped to the scanner priority class caps aggregate scanner CPU and memory limits at 1 CPU and 2.5 GiB without constraining other security workloads. With the configured per-container limits, that permits five scanner containers and thus 20 GiB of ephemeral-storage limits; scans run one at a time, so check the node has that free disk before resuming. This admits Afterword (three containers) and Paperless (five containers). Kubernetes does not support scoping an ephemeral-storage quota by priority class; revisit that calculation if scanner limits change. A workload with more than five containers exceeds that cap and its scan Job cannot start; adjust the budget deliberately before adding such a workload.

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

Scan Jobs must not write heavily to the node's system disk, which also holds etcd: a scan unpacking image layers wrote about 40 MB/s there and pushed WAL fsync p99 to 240 ms (home-ops#1702).

- `/tmp/trivy` (Trivy's cache directory `/tmp/trivy/.cache`: the vulnerability and Java databases and the layer analysis cache) is a hostPath volume, `/var/mnt/builders/trivy-cache`, on the dedicated builders disk. It persists between scans, so the databases are downloaded once and refreshed, not re-downloaded and unpacked in every Job. The Jobs carry the node selector `builders-disk=true`, which only the node with the mounted builders volume has (see `docs/builders.md`). The directory is created as `DirectoryOrCreate`; do not remove the node label, or the directory could be created on the system disk.
- `/tmp` itself is the chart's own `emptyDir` on the system disk. Trivy unpacks image layers there (`image-layers-*`, deleted when the scan ends). Chart 0.39.0 has no setting for its medium or for `TMPDIR`, and a custom volume cannot also mount at `/tmp`, so this part is **not** moved. An in-memory emptyDir was ruled out for the same reason, and would count against the 512 MiB container memory limit anyway. If etcd latency still rises during scans, the remaining levers are fewer scans (`operator.scannerReportTTL`, now 24h) or keeping Trivy suspended until etcd moves off the shared disk (#1703).
- The cache only grows by small layer-analysis entries. If the builders disk alert fires, empty it: with the operator at 0 replicas, delete the contents of `/var/mnt/builders/trivy-cache` (the next scan downloads the databases again).

## Resuming after a suspend

Use this for any suspend and resume of the operator:

1. `flux -n security resume helmrelease trivy-operator`, then `kubectl -n security scale deploy/trivy-operator --replicas=1` (the HelmRelease has no drift detection, so resume does not undo a manual scale to 0).
2. `kubectl -n security logs deploy/trivy-operator | grep -c forbidden` should print 0.
3. `kubectl -n security get jobs -w`: one scan Job completes and no pod is Evicted.
3a. While that Job runs, `kubectl -n security get pod -l job-name -o yaml` (or `describe`) shows the `trivy-cache` hostPath and `/var/mnt/builders/trivy-cache` fills on the builders disk, not the system disk.
4. Compare `kubectl get clusterconfigauditreports --no-headers | wc -l` with `kubectl get pv --no-headers | wc -l`.
5. Watch etcd for 30 minutes: `histogram_quantile(0.99, sum by (le) (rate(etcd_disk_wal_fsync_duration_seconds_bucket[5m])))` stays flat (it spiked once on the first resume).
6. If it spikes, suspend again: `flux -n security suspend helmrelease trivy-operator`, then scale to 0.

Concurrency stays at one scan Job; do not raise it.
