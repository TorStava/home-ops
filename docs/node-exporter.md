# Cluster Node Exporter

The standalone HelmRelease in `node-exporter` uses the same chart and exporter
image as the former kube-prometheus-stack subchart. It needs host networking,
host PID access and read-only host mounts. Its namespace sets all three Pod
Security Admission modes to privileged. Keep other workloads in their own
namespaces.

## Cutover and verification

Flux can reconcile the standalone release and the stack upgrade in either order.
The stack upgrade removes the old DaemonSet, Service and ServiceMonitor. Both
exporter Pods reserve TCP hostPort 9100 through their host network configuration.
If the new Pod is created first, the scheduler holds it pending until the old
Pod releases the port. Expect a scrape gap during the handoff.

1. Wait for the stack upgrade and standalone HelmRelease to become ready. Confirm
   the old DaemonSet and Pods are gone and the new DaemonSet is ready.
2. Query all active Prometheus targets with the cluster kubeconfig. Leave the
   scrape pool unfiltered so the count includes every active target, even if its
   health is down.

   ```sh
   kubectl get --raw '/api/v1/namespaces/observability/services/kube-prometheus-stack-prometheus:9090/proxy/api/v1/targets?state=active' |
     jq -e '
       select(.status == "success")
       | [.data.activeTargets[] | select(.labels.job == "node-exporter")]
       | select(length == 1)
       | .[0] | {scrapePool, health, lastScrape, lastError, labels}
     '
   ```

   Require one result. Check that `scrapePool` is
   `serviceMonitor/node-exporter/node-exporter/0`, `labels.pod` is the ready
   replacement, `health` is `up`, `lastError` is empty, and the absolute
   `lastScrape` timestamp is after the handoff. Confirm `instance` still
   identifies the node address on port 9100 and `kubernetes_node` identifies the
   node. The ServiceMonitor keeps the historical `namespace="observability"`
   target label. Use `{job="node-exporter",pod="<replacement-pod>"}` to spot-check
   `node_cpu_seconds_total`, `node_memory_MemAvailable_bytes` and
   `node_filesystem_avail_bytes` (with `mountpoint="/var"`).
3. Run the live admission check with the cluster kubeconfig:

   ```sh
   kubectl label --dry-run=server ns observability pod-security.kubernetes.io/enforce=baseline --overwrite
   ```

   A clean result confirms the existing Pods pass baseline admission. The
   `cluster-apps` Kustomization owns the Namespace and its Pod Security Admission
   labels. The `blackbox-exporter`, `kube-prometheus-stack` and
   `redfish-exporter` Flux inventories have dropped the Namespace.

| Namespace | Baseline enforcement |
| --- | --- |
| `observability` | Yes |
| `flux-system`, `downloads` | Warn and audit only |
| `self-hosted` | Warn and audit only; enforcement follows the Namespace ownership handoff |

To roll back after baseline enforcement, remove `observability` from that patch
first and confirm the live enforce label is absent. Then revert the cutover to
restore the stack subchart and prune the standalone release. The namespace can
remain empty because the common component disables namespace pruning. Repeat
the unfiltered active-target API check in step 2. Require one result, with
`scrapePool` equal to `serviceMonitor/observability/node-exporter/0`,
`labels.pod` equal to the ready restored Pod, `health` equal to `up`, and
`lastError` empty. Verify the absolute `lastScrape` timestamp is after rollback
and use the restored Pod label for the same metric spot checks.
