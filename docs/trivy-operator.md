# Trivy Operator

Trivy scans images and audits workload configurations in `self-hosted`. It stores findings as `VulnerabilityReport` and `ConfigAuditReport` resources in that namespace. The upstream Helm chart manages the operator and its report CRDs; local Roles and RoleBindings scope workload access to `self-hosted` and `security`. Configuration auditing also registers cluster-scoped watches for persistent volumes, CRDs, cluster RBAC and their audit reports; the ClusterRole `trivy-operator-cluster-read` permits these watches and, for `clusterconfigauditreports` only, also writes. Without the write verbs the operator logs `clusterconfigauditreports ... is forbidden` and the PersistentVolume reconciler fails (seen on the 14 Dec 2026 resume). With the default `trivy.supportedConfigAuditKinds` only PersistentVolumes get a ClusterConfigAuditReport (CRDs and ClusterRoleBindings are not in the default list, and ClusterRole is skipped while the RBAC assessment scanner is disabled), so expect one report per PersistentVolume. The alternative that keeps cluster report writes denied is removing PersistentVolume from that value. Scan jobs run in `security`, one at a time, with CPU, memory and ephemeral-storage limits. For private images, the operator reads existing workload image pull credentials through a Role scoped to `self-hosted`. Trivy runs in ClientServer mode: a built-in Trivy server (a StatefulSet in `security`, enabled with `operator.builtInTrivyServer`) owns the vulnerability database and the layer cache, and every scan container talks to it (the Java database is the exception, see "Where scan data lives"). Each regular and init container in a workload creates a parallel scanner container with a limit of 200m CPU, 1 GiB memory and 4 GiB ephemeral storage (2 GiB evicted scan pods earlier: "Pod ephemeral local storage usage exceeds the total limit of containers 2Gi"; Jobs have `backoffLimit: 0`, so an eviction fails the scan). A two-container workload can therefore have up to 400m CPU, 2 GiB memory limits and 8 GiB ephemeral storage in its scan Job, in addition to the operator and the server. A ResourceQuota scoped to the scanner priority class caps aggregate scanner CPU limits at 1 CPU and memory limits at 6 GiB (requests at 1 CPU and 2.5 GiB) without constraining other security workloads. That permits five scanner containers (1 GiB memory and 200m CPU each, so the 1 CPU limit is the binding one) and thus 20 GiB of ephemeral-storage limits for container layers and logs. Scan scratch has its own PVC capacity (see below), so check the system disk, scratch pool and data pool before resuming. This admits Afterword (three containers) and Paperless (five containers). Kubernetes does not support scoping an ephemeral-storage quota by priority class; revisit that calculation if scanner limits change. A workload with more than five containers exceeds that cap and its scan Job cannot start; adjust the budget deliberately before adding such a workload.

When adding a private app in `self-hosted`, add its image pull Secret name to the [Trivy Role's allowlist](../kubernetes/apps/self-hosted/trivy-image-pull-rbac.yaml).

In `security`, the Role `trivy-operator-local` lets the operator read only its own configuration Secrets (`trivy-operator`, `trivy-operator-trivy-config`) by `resourceNames`. Create and update on Secrets stay namespace-wide because scan Jobs use a Secret with a generated name and Kubernetes cannot restrict `create` by name; moving the operator to its own namespace would close that remainder. The Role grants no `delete` on Secrets: each scan Secret has an owner reference to its Job, so the garbage collector removes it when the operator deletes the Job, and the operator (v0.37.0) deletes no Secret itself while `OPERATOR_SCAN_SECRET_TTL` is unset. If the operator logs `secrets ... is forbidden` after a chart upgrade, a new chart Secret needs adding to the `resourceNames` list. Setting `OPERATOR_SCAN_SECRET_TTL` through `extraEnv` is different: it starts the operator's TTL Secret controller, which needs list and watch plus get and delete on generated names, and `resourceNames` cannot grant that (a forbidden informer blocks start-up), so do not set it without widening the Role deliberately, including adding `delete` back.

## First run

The HelmRelease is suspended until etcd moves off the shared system disk (the disk split, planned in [#1703](https://github.com/TorStava/home-ops/issues/1703)). Follow the approved resume procedure below
before running these checks.

1. Wait for the HelmRelease to become ready with `kubectl -n security wait helmrelease/trivy-operator --for=condition=Ready --timeout=10m`.
2. Check for both report kinds with `kubectl -n self-hosted get vulnerabilityreports,configauditreports`. Allow the initial scan queue to drain and verify that vulnerability reports carry the app instance label for Turvis, Slektly and Afterword.
3. Once reports exist, run `kubectl -n security port-forward deploy/trivy-operator 8080:8080` in one terminal. In another, run `curl -fsS -m 10 localhost:8080/metrics | grep -c '^trivy_image_vulnerabilities'`: it should return promptly with a non-zero count. Stop the port-forward, confirm the `trivy-operator` Prometheus target is up, and open **Kubernetes → Trivy Operator** in Grafana. Gatus checks `/readyz/` through the internal gateway.

After an RBAC change, confirm the operator stays running for at least six minutes, then check its logs for forbidden errors and confirm both report kinds appear. The workload controller watches SBOM and exposed-secret reports even while those scanners are disabled. The findings metrics collector lists infra-assessment and cluster-compliance reports on every scrape. These four report types need read-only access even when their scanners are disabled. Only `clusterconfigauditreports` among the cluster-scoped kinds is writable.

## Diagnosing a failed scan

Check the operator and the image scan separately. Both run in `security`. Capture the Job logs promptly because the finished Job TTL is five minutes.

1. Watch `kubectl -n security get jobs -w`. For a failed `scan-vulnerabilityreport-…` Job, run `kubectl -n security logs job/<job-name> --all-containers=true` and check the pod events for eviction. Registry denials, database errors and timeouts belong to the image scan. The scan pod has service account token automounting disabled and needs no cluster permissions.
2. Check `kubectl -n security logs deploy/trivy-operator --since=10m` for `forbidden`. A denial on `clusterconfigauditreports.aquasecurity.github.io` comes from the operator's PersistentVolume audit. Check the operator's binding with the commands below. Use `--all-namespaces` so a RoleBinding in the current namespace cannot mask missing cluster access. Expect `yes` for all ten checks.

```sh
sa=system:serviceaccount:security:trivy-operator
for verb in get list watch; do
  kubectl auth can-i "$verb" persistentvolumes --all-namespaces --as="$sa"
done
for verb in get list watch create update patch delete; do
  kubectl auth can-i "$verb" clusterconfigauditreports.aquasecurity.github.io --all-namespaces --as="$sa"
done
```

After reconciliation, wait for a due scan to complete and check for a fresh `VulnerabilityReport` in `self-hosted`. Separately, confirm each PersistentVolume has a `ClusterConfigAuditReport` and the operator logs stay free of denials through a metrics scrape.

## Alert

`TrivyProductionCriticalVulnerability` fires once per production workload instance when at least one reported image has one or more critical findings for 15 minutes. The rule uses the workload's `app.kubernetes.io/instance` label to match `turvis`, instances starting with `turvis-`, `slektly` and `afterword`. A firing alert stays active for one hour after the condition clears, covering temporary gaps while expired reports are rescanned. Grafana shows totals across workload reports, so the same CVE can count more than once when an image is reused. Open the image's vulnerability report to find its CVEs and fixed versions.

## Where scan data lives

Scan Jobs must not write heavily to the node's system disk, which also holds etcd: a scan wrote about 40 MB/s to its ephemeral storage there and pushed WAL fsync p99 to 240 ms (home-ops#1702).

History: a hostPath cache (#1725) was refused because the `security` namespace enforces PodSecurity baseline, which forbids hostPath. A memory-backed `emptyDir` shared by all scanner containers (#1727) moved the writes off disk (measured cache: 1.9 GiB of a 3 GiB cap), but a multi-container workload failed with `unable to initialize cache ... cache may be in use by another process: timeout`: the containers start together and contend for Trivy's file-system cache lock on the one shared directory. The chart cannot serialise container start or raise that timeout, so scans moved to ClientServer mode.

- The Trivy server (StatefulSet `trivy-server`, one replica, behind the Service `trivy-service` on port 4954) downloads and holds the vulnerability database and caches layer analysis. It stores them on a 5 GiB PVC (`openebs-zfs-128k`, the data pool, not the system disk), so the database is downloaded once and refreshed in place instead of once per scan. Its resources come from `trivy.server.resources` (chart 0.39.0; the HelmRelease does not set it, so the chart defaults apply), and the server is not part of the scan quota. Its `/tmp` receives each database refresh (about 1 GiB extracted). A Helm post-render patch replaces the chart’s `tmp-data` emptyDir with a 5 GiB generic ephemeral PVC; the existing database claim and mount stay in place.
- The Java database is not served. Trivy v0.77.0 in client mode downloads it inside the scan container on the first JAR it finds, into `/tmp/trivy/.cache/java-db`, and deletes and re-extracts that directory on every download. That path is the PVC `trivy-java-db` (`java-db.yaml`, 5 GiB, `openebs-zfs-128k`, mounted through `trivyOperator.scanJobCustomVolumes`). Single node, so every scan pod mounts it, and the database persists: it is fetched about every 3 days (trivy-java-db sets NextUpdate to its build time plus 3 days; Trivy re-downloads only after that has passed and at least 24 h after the last download), not once per scan. Measured on 16 Dec 2026: extracted `trivy-java.db` 1,606,615,040 bytes (1.5 GiB), compressed layer 1,016,565,201 bytes (969 MiB). The scan containers therefore need no memory for it (limit 1 GiB, quota 6 GiB).
- A refresh stages the 969 MiB tarball in `/tmp/oci-download-*` and go-getter copies it again to `/tmp/getter*/archive` before extracting, so about 1.9 GiB of writes per refreshing container (about 3.8 GiB if both Paperless containers that carry JARs, gotenberg and tika, refresh), about every 3 days. These writes now go to a 20 GiB generic ephemeral PVC mounted at `/tmp` for the life of the scan pod. The claim allows the aggregate scratch budget of five scanner containers at the previous 4 GiB limit. `/tmp/scan`, where the operator writes per-container report JSON and error logs before streaming them to stdout, uses a separate 2 GiB generic ephemeral PVC.
- Known remaining race (#1737): if the database is stale and two containers of one pod (Paperless) find JARs at once, both download, and the second `os.RemoveAll` on `java-db` can remove or truncate what the first is extracting or reading, so a scan may fail with a Java database metadata, open or malformed-database error. Scans run one Job at a time and the window comes about every 3 days, and the next scan, after the operator's report TTL, finds the database fresh. This is untested: after the first refresh, check the Paperless `VulnerabilityReport`s and the scan pods' logs for a Java database error. If it recurs, the fix is to refresh the database from a single-container scan first, or to stop scanning the second JAR-bearing container concurrently.
- Analyzer temporary files and streamed layers also use the scan pod’s `/tmp` claim. Operator v0.37.0 creates `tmp` and `scanresult` emptyDirs in Jobs at runtime; its custom volumes setting only appends entries. `scan-scratch.yaml` uses Kubernetes 1.36’s native MutatingAdmissionPolicy to replace those two volume sources on creation of vulnerability scan Jobs in `security`, matched by the operator’s labels and the `scan-vulnerabilityreport-` name prefix. It preserves the existing mount paths, including the nested Java database mount, and other volume sources. No webhook or hostPath is required. The policy applies to newly created Jobs, so any existing Jobs must drain before a later resume.
- The server pod is hardened beyond the chart defaults (`trivy.server.securityContext` and `podSecurityContext`): no privilege escalation, all capabilities dropped, read-only root filesystem, `RuntimeDefault` seccomp, non-root uid and group 65534.
- The server is reachable inside the cluster only; no route or Gateway exposes it. The server has no token and its cache RPCs (PutArtifact, PutBlob) accept writes, so any caller could poison layer results and make a vulnerable image look clean. The CiliumNetworkPolicy `trivy-server` (`network.yaml`) allows port 4954 only from pods in `security` labelled `app.kubernetes.io/managed-by=trivy-operator` and `vulnerabilityReport.scanner=Trivy` (the labels the operator puts on vulnerability scan Job pods), and from the operator pod itself (`app.kubernetes.io/name=trivy-operator`, `app.kubernetes.io/instance=trivy-operator`) for `GET /healthz` only: with `builtInTrivyServer` the operator (v0.37.0) calls that endpoint from its own pod before it submits scan Jobs (it caches a successful check for 10 hours by default, so a policy failure shows up only after the cache expires), so blocking it means no new scan runs. That rule is an L7 HTTP rule, enforced by the Cilium Envoy proxy; if it ever misbehaves (the operator does not log the failure; it silently requeues, so check directly: `kubectl -n security get cnp trivy-server` and a Cilium flow check, or a `curl` of `/healthz` from a pod carrying the operator's labels), the fallback is to drop the `rules` block and allow the operator on 4954. Traffic that arrives with the host identity still passes the policy: `kubectl port-forward`, any `hostNetwork` pod on the single node, and the API server's services proxy path (`kubectl get --raw /api/v1/namespaces/security/services/<service>:4954/proxy/...`). Those leave a cache-poisoning path (PutBlob) that only a token closes. A token (`trivy.serverToken` through an ExternalSecret) would also work, but needs a new secret key and is not used.
- If a scanner container is OOMKilled (`kubectl -n security get pods` shows `OOMKilled` on a scan pod, more likely since the limit is 1Gi), raise `trivy.resources.limits.memory` and the scan quota's `limits.memory` (`scan-quota.yaml`) together.
- If a scan pod is Evicted, raise its ephemeral-storage limit. If the server pod is OOMKilled, raise `trivy.server.resources` for memory. The server's layer cache grows with every new image and is never pruned, so a full PVC is the expected long-run state, not a fault: expand the claim directly: `kubectl -n security patch pvc data-trivy-server-0 -p '{"spec":{"resources":{"requests":{"storage":"10Gi"}}}}'` (the storage class allows volume expansion; a PVC cannot shrink). Do not only change `trivy.storageSize`: it feeds the StatefulSet's `volumeClaimTemplates`, which are immutable, so the Helm upgrade fails and rolls back and the PVC is not resized. To keep the value in step with the claim, first run `kubectl -n security delete sts trivy-server --cascade=orphan` (the pod and PVC stay), then change `trivy.storageSize`; Flux recreates the StatefulSet and adopts them.
- If a Paperless scan reports a Java database metadata or malformed-database error after a refresh race, the database on the PVC stays corrupt for later scans: scale nothing, delete the files with a one-off pod mounting `trivy-java-db` (or delete and recreate the PVC while no scan runs); the next scan downloads it again.
- The operator’s own `/tmp` (policy bundle cache, `cache-policies`) uses a 1 GiB generic ephemeral PVC, with `fsGroup: 10000` for the non-root operator. All four scratch claims use `openebs-zfs-16k-scratch` on the dedicated `zfspv-scratch` pool (#1797). The storage class has reclaim policy `Delete`, so the claims and their volumes are removed when the owning pods are deleted. With a single scan Job, server and operator the scratch claims total 28 GiB. Terminated scan pods awaiting cleanup or a rolling update can temporarily add more claims. Persistent database claims remain on the data pool. The container ephemeral-storage limits still cover writable layers and logs, and neither limit nor scan quota accounts for PVC writes. Monitor scratch-pool space, claim usage and system-disk write rate. The `ScratchPoolSpaceHigh` (below 30% free) and `ScratchPoolSpaceCritical` (below 10% free) alerts fire after 15 minutes, and `ScratchPoolMetricsMissing` warns if either capacity metric is absent for 15 minutes. See [scratch pool monitoring](builders.md#scratch-pool) for the metrics and ZFS commands. If a scratch filesystem fills, adjust its claim template for newly created pods. Container images, stdout logs and any other writable-layer writes still use the system disk.
- If etcd latency still rises during scans, the remaining levers are fewer scans (`operator.scannerReportTTL`, 24h) or keeping Trivy suspended until etcd moves off the shared disk (#1703).

## Resuming after a suspend

Trivy is explicitly suspended in Git (`spec.suspend: true`) until the disk split ([#1703](https://github.com/TorStava/home-ops/issues/1703)) is done. Keep both the operator Deployment and server StatefulSet scaled to zero. Merging the scratch change installs the admission policy but does not upgrade the suspended HelmRelease. A later approved resume requires a follow-up Git change that removes `spec.suspend` from the HelmRelease, followed by the Flux resume commands in step 2. The earlier CLI suspend gave the `flux` field manager ownership of `spec.suspend`, so removing it from Git alone can leave it true. Leave the field absent in Git so an emergency `flux suspend` (step 8) survives reconciliation. Follow this procedure for the approved resume:

1. Check the node headroom first: up to 1 GiB per scanner container (5 GiB for a five-container workload such as Paperless) plus the Trivy server. `kubectl top node` against the node's allocatable memory must leave that much free beyond current use. Confirm both workloads have zero replicas, no scan Jobs are running, and `zfspv-scratch` is healthy with at least 28 GiB available for Trivy scratch plus headroom for overlapping pods and other scratch workloads. Use `zfs list -p -o name,used,available zfspv-scratch` in the [ZFS debug pod](builders.md#zfs-debug-pod), confirm the scratch-pool metrics are present and neither capacity alert is firing, and check data-pool headroom separately for the persistent databases. Check `kubectl get storageclass openebs-zfs-16k-scratch` and `kubectl get mutatingadmissionpolicy,mutatingadmissionpolicybinding trivy-scan-scratch`. Use a server-side dry run of a representative scan Job with the matching labels and name prefix to check that both `tmp` and `scanresult` are rewritten to `ephemeral.volumeClaimTemplate` using `openebs-zfs-16k-scratch` (20 GiB and 2 GiB respectively), the existing Java database claim is preserved, and unmatched Jobs are unchanged. See the pre-resume probe below.
2. After approval and merge of the Git resume, run `flux -n security resume ks trivy-operator` if step 8 suspended the workload Kustomization. Ensure the Kustomization has reconciled the Git removal with `flux -n security reconcile ks trivy-operator --with-source`, then run `flux -n security resume helmrelease trivy-operator`. Check `kubectl -n security get helmrelease trivy-operator -o jsonpath='{.spec.suspend}'` returns empty output or `false` and confirm the HelmRelease has upgraded to the scratch configuration before scaling. The Helm upgrade may restore the chart’s replica counts. If either workload remains at zero, scale the server to one (`kubectl -n security scale sts/trivy-server --replicas=1`), wait until Ready (`kubectl -n security rollout status sts/trivy-server`), then scale the operator to one (`kubectl -n security scale deploy/trivy-operator --replicas=1`).
3. `kubectl -n security logs deploy/trivy-operator | grep -c forbidden` should print 0.
4. `kubectl -n security get jobs -w`: a scan Job appears within a few minutes (none after the reports are older than `scannerReportTTL`, 24h, may mean the operator cannot reach `/healthz`: first check that a scan is due, since the operator skips workloads with a current report; then check `kubectl -n security logs deploy/trivy-operator` and the `trivy-server` policy), it completes and no pod is Evicted.
5. Check the server: `kubectl -n security get pod,pvc -l app.kubernetes.io/name=trivy-server` shows the server pod Running with a Bound PVC, and its first start downloads the vulnerability database (`kubectl -n security logs sts/trivy-server`). A multi-container workload (Afterword, Paperless) now gets a VulnerabilityReport per container without the cache lock error. Inspect `kubectl -n security get pods,pvc` during a scan: the operator, server and scan pod scratch claims should be Bound, the pod spec should show the intended mounts, and claims should disappear after pod deletion. In Prometheus, `rate(node_disk_written_bytes_total[1m])` for the system disk device should show neither the sustained 40 MB/s scan writes nor the Java database and server refresh staging bursts. Compare scratch-pool and data-pool write rates and measure actual system-disk writes before and after. `kubectl -n security get pvc trivy-java-db` is Bound. Check the Paperless Tika container's `VulnerabilityReport` exists (`kubectl -n self-hosted get vulnerabilityreports | grep -i tika`) and has no Java database error.
6. Compare `kubectl get clusterconfigauditreports --no-headers | wc -l` with `kubectl get pv --no-headers | wc -l`.
7. Watch etcd for 30 minutes: `histogram_quantile(0.99, sum by (le) (rate(etcd_disk_wal_fsync_duration_seconds_bucket[5m])))` stays flat and below 100 ms (it spiked once on the first resume).
8. If p99 goes above 100 ms, suspend again. First `flux -n security suspend ks trivy-operator`, so the Kustomization cannot reconcile the HelmRelease back (or commit `suspend: true` first), then `flux -n security suspend helmrelease trivy-operator`. Then scale `deploy/trivy-operator` to 0 and `kubectl -n security scale sts/trivy-server --replicas=0` (the server refreshes its database on its own). Record the suspend in Git and follow the resume procedure again after approval.

Concurrency stays at one scan Job; do not raise it.

### Pre-resume admission probe

Renovate requires manual review of every Trivy Operator image update. Before approving an
update, check the new operator's generated scan Job labels, name prefix, volume names and mount
paths against the admission policy and the probe below. Update both if the Job shape changes,
and rerun the probe before resuming scans.

The probe uses the same volume names, labels and mount paths as an image-scan Job. It needs no
image pull or running pod. With Trivy suspended, run:

```sh
kubectl -n security create --dry-run=server -o yaml -f - <<'EOF'
apiVersion: batch/v1
kind: Job
metadata:
  name: scan-vulnerabilityreport-storage-probe
  labels:
    app.kubernetes.io/managed-by: trivy-operator
    vulnerabilityReport.scanner: Trivy
spec:
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: scanner
          image: example.com/scanner:probe
          volumeMounts:
            - {name: tmp, mountPath: /tmp}
            - {name: scanresult, mountPath: /tmp/scan}
            - {name: trivy-java-db, mountPath: /tmp/trivy/.cache/java-db}
      volumes:
        - name: tmp
          emptyDir: {}
        - name: scanresult
          emptyDir: {}
        - name: trivy-java-db
          persistentVolumeClaim:
            claimName: trivy-java-db
EOF
```

Repeat the dry run with a different Job name and without the Trivy labels, or in another
namespace with the same labels; its scratch volumes must remain emptyDirs. Any CEL or admission
error is a blocker for resuming. Check the actual pods and claims on the first approved scan,
including a multi-container scan and a Java database refresh. The shared Java database refresh
race is tracked in #1737 and still needs its separate fix.

If rolling back, revert the scratch policy and Helm values while keeping the HelmRelease suspended
and both workloads at zero. The Kustomization prunes the policy and binding on reconciliation;
a revert affects new Jobs and new pods only. Wait for existing scratch pods to be deleted and
verify their ephemeral claims have gone before another resume. Keep the Java and server database
PVCs.
