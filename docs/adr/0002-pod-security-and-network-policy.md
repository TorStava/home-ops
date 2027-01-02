# Pod Security exemptions and NetworkPolicy rollout order

Pod Security Admission (PSA) is enforced at `baseline` in most app namespaces. A few namespaces are deliberate exceptions, until now recorded only in comments next to the labels. NetworkPolicy coverage is partial and grows one namespace at a time. This ADR writes both down: the state per namespace, why each exception exists, how to remove it, and the order in which policies are added. Every claim below was checked against the files named in it.

## Context

Talos deletes the default PodSecurity admission configuration (`talos/patches/controller/admission-controller-patch.yaml`), so there is no cluster-wide default. A namespace without a `pod-security.kubernetes.io/enforce` label is not enforced at all; enforcement is opt-in, per namespace, by label.

The labels come from three places:

- `kubernetes/components/common/namespace.yaml` gives every app namespace `warn` and `audit` at `baseline`.
- The `cluster-apps` Kustomization (`kubernetes/flux/cluster/ks.yaml`) adds `enforce: baseline` to a fixed list of namespaces. Enforcement is kept there, so child Kustomizations inherit only warn and audit.
- A namespace's own `kustomization.yaml` patch overrides the labels for an exception.

## Decision

### Pod Security state per namespace

| Namespace | enforce | warn / audit | Set in |
| --- | --- | --- | --- |
| `actions-runners`, `cert-manager`, `database`, `default`, `external-secrets`, `external-services`, `home-automation`, `immich-direct`, `network`, `observability`, `security`, `self-hosted`, `volsync-system`, `wp-test`, `wp-public`, `tools` | `baseline` | `baseline` | `cluster-apps` patch, common component (`wp-test`: its own `namespace.yaml`, no common component, `docs/wp-test.md`; `tools`: same, `docs/tools-hosting.md`) |
| `kube-node-lease`, `kube-public` | `baseline` | not set | `kubernetes/apps/builtin-namespaces.yaml` |
| `cilium-secrets` (created by the Cilium chart) | `baseline` | not set | `secretsNamespaceLabels` in the Cilium HelmRelease |
| `flux-system` | none | `baseline` | Flux Operator (FluxInstance kustomize patch) |
| `downloads` | none | `baseline` | common component |
| `kube-system` | none | `privileged` | `kubernetes/apps/kube-system/kustomization.yaml` |
| `openebs-system` | none | `privileged` | `kubernetes/apps/openebs-system/kustomization.yaml` |
| `actions-runners-docker` | `privileged` | `baseline` | its own namespace (`docs/actions-runners.md`) |
| `node-exporter` | `privileged` | `privileged` | `kubernetes/apps/node-exporter/kustomization.yaml` |
| `scrutiny-collector` | `privileged` | `baseline` | `kubernetes/apps/scrutiny-collector/kustomization.yaml` |
| `music-assistant` | `privileged` | `privileged` | `kubernetes/apps/music-assistant/kustomization.yaml` |

`downloads`, `kube-system`, `openebs-system` and `flux-system` have no enforcement. `actions-runners-docker`, `node-exporter`, `music-assistant` and `scrutiny-collector` enforce `privileged`, which admits everything.

### Why each exception exists, and how to remove it

**`actions-runners-docker`.** Rootless Docker uses unconfined seccomp and AppArmor profiles and an unmasked proc mount; baseline admission rejects the unconfined profiles. The sidecar is not privileged and uses a TUN device. The pod uses a user namespace and no host mounts. See [the runner guide](../actions-runners.md) for the escape risk, smoke test and conditions for lowering enforcement.

**`downloads`.** The qBittorrent HelmRelease runs a Gluetun sidecar with `capabilities.add: [NET_ADMIN]` and `runAsUser: 0`. `NET_ADMIN` is outside the capabilities `baseline` allows, so enforcement would reject the Pod. The tunnel device is already requested as the extended resource `devic.es/tun` from the generic device plugin, so the Pod does not run `privileged`. The `kustomization.yaml` comment records this, and `warn`/`audit` stay at `baseline` so any other violation in the namespace is still reported.
*Remove it:* move qBittorrent and Gluetun to a namespace of their own that keeps the exception, then add `downloads` to the enforce list in `cluster-apps`. Before the move, run `kubectl label --dry-run=server --overwrite ns downloads pod-security.kubernetes.io/enforce=baseline` and read the warnings, because no other app there has been checked against enforcement. The move changes the namespace of a stateful app (volumes, routes, backups), so it needs its own PR and is not part of this change.

**`music-assistant`.** The HelmRelease sets `hostNetwork: true` (device discovery, per the comment in the namespace `kustomization.yaml`). Host networking is not allowed by `baseline`. The Pod itself runs as UID 1000 and non-root; the namespace was created separately so the exception covers one app only (`docs/music-assistant.md`).
*Remove it:* give Music Assistant a discovery path that does not need the host network namespace, then drop the patch so the namespace falls back to the common labels and join the `cluster-apps` enforce list.

**`kube-system`.** The Cilium HelmRelease grants the agent `NET_ADMIN`, `SYS_ADMIN`, `BPF` and other capabilities, and the generic device plugin mounts host paths (`/var/lib/kubelet/device-plugins`, `/dev/net`). The patch only changes `warn` and `audit` to `privileged`, so nothing warns about components that are meant to be privileged. Nothing is enforced.
*Remove it:* not planned. These are node-level components. Setting `enforce: privileged` would only document the state, not tighten it.

**`openebs-system`.** The local hostpath provisioner and its helper pods mount host paths (`basePath: /var/mnt/local-hostpath` in the HelmRelease; the comment is in the namespace `kustomization.yaml`). `warn` and `audit` are `privileged`, nothing is enforced.
*Remove it:* not planned while the hostpath class is in use.

**`node-exporter`.** The namespace `kustomization.yaml` states that Node Exporter uses host namespaces, `hostPath` and `hostPort`. The HelmRelease overrides none of these, so they come from the chart. All three labels are `privileged`.
*Remove it:* not planned. Host metrics need host access.

**`scrutiny-collector`.** The SMART collector needs host block devices and SMART ioctls. Kubernetes hostPath alone does not give a container access to those devices through the runtime's device policy. Only the collector DaemonSet uses privileged mode, with read-only host mounts for `/dev` and `/run/udev`, no host namespaces and no service-account token. Read-only mounts protect the mounted filesystem entries; privileged SMART ioctls still have device access. The web app and its data stay in baseline-enforced `observability`.
*Remove it:* provision only the inventoried disk devices via a device plugin and grant just the capabilities required by their SMART transports. Verify discovery and SMART reads before removing privileged mode. The remaining hostPath mount still requires a Pod Security exception until it can be removed.

**`flux-system`.** Flux Operator owns the namespace and the FluxInstance HelmRelease patches in `warn` and `audit` at `baseline` only. The README gives the reason enforcement is left off: a rejected replacement source-controller Pod would stop reconciliation (the Flux deployment uses `Recreate`; that setting comes from the operator's chart, not this repo).
*Remove it:* only after confirming the Flux Pods pass `baseline` with the dry-run command above and a rollback that does not depend on Flux.

### NetworkPolicy state and rollout order

Today these workloads have a policy, in the files named:

| Namespace | Workload | Kind | File |
| --- | --- | --- | --- |
| `actions-runners` | runner pods (default deny; DNS and HTTPS allow-list) | NetworkPolicy, CiliumNetworkPolicy | `kubernetes/apps/actions-runners/platform/app/network.yaml` |
| `actions-runners-docker` | every pod (default deny; runners can reach DNS, the HTTPS allow-list, the runner cache and the Docker Hub mirror) | NetworkPolicy, CiliumNetworkPolicy | `kubernetes/apps/actions-runners-docker/platform/app/network.yaml` |
| `kube-system` | Docker Hub mirror (ingress on TCP 5000 from Docker runner pods only; DNS and Hub HTTPS egress) | CiliumNetworkPolicy | `kubernetes/apps/kube-system/dockerhub-mirror/app/ciliumnetworkpolicy.yaml` |
| `database` | Dragonfly cluster | NetworkPolicy | `kubernetes/apps/database/dragonfly/cluster/networkpolicy.yaml`, `kubernetes/components/dragonfly/networkpolicy-prometheus.yaml` |
| `database` | CNPG operator, Barman Cloud plugin, PostgreSQL cluster and pgAdmin | NetworkPolicy, CiliumNetworkPolicy | `kubernetes/apps/database/cnpg/` |
| `observability` | Loki | NetworkPolicy | `kubernetes/apps/observability/loki/app/networkpolicy.yaml` |
| `observability` | redfish-exporter | NetworkPolicy | `kubernetes/apps/observability/redfish-exporter/app/networkpolicy.yaml` |
| `observability` | Alloy, blackbox-exporter, Gatus, Grafana, KEDA, Prometheus, Alertmanager, Prometheus Operator and kube-state-metrics | CiliumNetworkPolicy | `kubernetes/apps/observability/<app>/app/ciliumnetworkpolicy.yaml` |
| `observability` | Goldilocks controller, dashboard and VPA recommender | NetworkPolicy, CiliumNetworkPolicy | `kubernetes/apps/observability/goldilocks/` |
| `downloads` | Jellyseerr (canary, #1259) | CiliumNetworkPolicy | `kubernetes/apps/downloads/jellyseerr/app/ciliumnetworkpolicy.yaml` (ingress and egress default deny) |
| `downloads` | Unpackerr | CiliumNetworkPolicy | `kubernetes/apps/downloads/unpackerr/app/ciliumnetworkpolicy.yaml` (gateway ingress on TCP 5656, egress to cluster DNS and the five configured Arr apps on TCP 80) |
| `downloads` | Recyclarr | CiliumNetworkPolicy | `kubernetes/apps/downloads/recyclarr/app/ciliumnetworkpolicy.yaml` (Prometheus metrics ingress, egress to cluster DNS, four Arr APIs and the built-in TRaSH Guides provider) |
| `downloads` | bgutil-pot-provider | CiliumNetworkPolicy | `kubernetes/apps/downloads/bgutil-pot-provider/app/ciliumnetworkpolicy.yaml` (ingress TCP 4416 from tubearchivist-web only; egress to cluster DNS and world TCP 443) |
| `self-hosted` | fleet-status | CiliumNetworkPolicy | `kubernetes/apps/self-hosted/fleet-status/app/ciliumnetworkpolicy.yaml` |
| `self-hosted` | gods-eye-view (Authentik embedded outpost ingress on TCP 8080; open egress) | CiliumNetworkPolicy | `kubernetes/apps/self-hosted/gods-eye-view/app/ciliumnetworkpolicy.yaml` |
| `self-hosted` | Grocy | CiliumNetworkPolicy | `kubernetes/apps/self-hosted/grocy/app/ciliumnetworkpolicy.yaml` |
| `self-hosted` | Healthchecks | CiliumNetworkPolicy | `kubernetes/apps/self-hosted/healthchecks/app/ciliumnetworkpolicy.yaml` |
| `self-hosted` | Wallos | CiliumNetworkPolicy | `kubernetes/apps/self-hosted/wallos/app/ciliumnetworkpolicy.yaml` |
| `self-hosted` | Turvis Garage | NetworkPolicy | `kubernetes/apps/self-hosted/turvis/garage/networkpolicy.yaml` |
| `security` | Trivy server (ingress 4954 from scan Job pods; operator GET /healthz only, L7) | CiliumNetworkPolicy | `kubernetes/apps/security/trivy-operator/app/network.yaml` |
| `wp-test` | every pod (default deny, both directions) | NetworkPolicy, CiliumNetworkPolicy | `kubernetes/apps/wp-test/platform/app/networkpolicy.yaml`, `ciliumnetworkpolicy.yaml` (`docs/wp-test.md`) |
| `wp-public` | every pod (default deny, both directions) | NetworkPolicy, CiliumNetworkPolicy | `kubernetes/apps/wp-public/platform/app/` (`docs/wp-public.md`) |
| `tools` | every pod (default deny, both directions; ingress only from the gateway identity on 8080) | NetworkPolicy, CiliumNetworkPolicy | `kubernetes/apps/tools/platform/app/networkpolicy.yaml`, `ciliumnetworkpolicy.yaml` (`docs/tools-hosting.md`) |
| `observability` | Scrutiny hub | CiliumNetworkPolicy | `kubernetes/apps/observability/scrutiny/app/ciliumnetworkpolicy.yaml` |
| `scrutiny-collector` | Scrutiny collector | NetworkPolicy | `kubernetes/apps/scrutiny-collector/scrutiny-collector/app/networkpolicy.yaml` |
| `music-assistant` | Music Assistant (default deny off in both directions) and `music-assistant-proxy` (internal HTTPRoute backend on TCP 8080, with ingress allowed from the gateway identity) | CiliumNetworkPolicy | `kubernetes/apps/music-assistant/music-assistant/app/ciliumnetworkpolicy.yaml` |

Issues #1259 (`downloads`) and #1260 (`database` and `observability`) track independent rollouts. The rules they share:

1. **One unit per PR.** One app per PR in `downloads`, one namespace per PR for #1260.
2. **Never isolate a pod before its full allow set exists.** List the flows in a header comment (the existing policies do), render the Services to verify target ports, and check the app's own config for what it calls.
3. **Ingress before egress, default-deny last.** In `downloads`: canary one app first (jellyseerr, ingress then egress), then the other apps, then qBittorrent's Gluetun path (VPN-only egress) with its complete allow set, checked on its own, and only then a namespace default-deny. A default-deny that selects qBittorrent before its allow rules exist would cut the tunnel, so either finish qBittorrent first or exclude it from the default-deny's selector.
4. **Check after each step.** Routes still answer, Prometheus targets stay up, an unrelated pod cannot reach the app's ports. For `database`, CNPG webhooks and backups must still work.
5. **Allow DNS** (UDP and TCP 53) wherever egress is restricted.
6. **Host traffic is not covered.** Cilium lets host traffic in (the host firewall is off), so the node, `hostNetwork` pods and anyone with `services/proxy` or `pods/portforward` rights bypass these policies. The Loki and fleet-status policies say the same in their header comments.

Pod Security and NetworkPolicy are independent controls. Moving a namespace to enforced `baseline` does not need a policy, and a policy does not need enforcement.

### Database policy rollout checks

Before merging, compare the rendered selectors and ports with the live pod labels,
Service endpoints and CNPG PodMonitors. Confirm the client inventory, including
migration jobs, against recent Hubble flows. The SQL rule covers client namespaces
because migration pods may have different labels from the applications they initialize.
PostgreSQL permits outbound HTTPS to external addresses for the object store and
uses Kubernetes authentication and S3 credentials as before.

Before and after Flux reconciles `cnpg`, `cnpg-barman-cloud`, `postgres-cluster` and
`pgadmin` in `database`, verify the following from the live cluster:

- Both CNPG PodMonitor jobs have healthy targets in Prometheus. The PostgreSQL
  Cluster reports Ready and its streaming replica is healthy.
- A server-side dry run against the existing PostgreSQL Cluster succeeds through
  CNPG admission. Confirm there are no webhook timeouts or plugin RPC errors.
- A client from each allowed namespace and pgAdmin can run `SELECT 1` through
  the PostgreSQL Service. Check pgAdmin through the internal gateway, including
  OAuth, and confirm the Homepage and Gatus checks still pass.
- A fresh scheduled base backup reaches `completed`, and WAL archival continues
  advancing. Check the backup and archive timestamps in Prometheus or CNPG status.
- A regular pod outside the allowed client namespaces cannot connect to PostgreSQL
  on 5432. From an unrelated pod in an allowed client namespace, verify that
  instance management on 8000 and the plugin on 9090 remain blocked. Use a bounded
  connection timeout and confirm the verdict in Hubble.

If a required flow is blocked, revert the policy change and reconcile the affected
Flux Kustomization so it prunes the policy. Recheck the failing flow before retrying.

### Observability policy rollout checks

The new policies isolate ingress for the remaining long-running workloads. Egress
stays open for Kubernetes discovery, scrapes across namespaces, external probes,
log delivery, OAuth, scaler backends and notification receivers. VM monitoring
defines scrape configuration and alert rules without running a pod.

Before merging, compare the policy selectors and ports with the live pods and
EndpointSlices. In Hubble, check the source identity of Talos log delivery through
the Alloy LoadBalancer and the paths from Gateway Envoy, Homepage and the API
server. Save a baseline of Prometheus target health and probe results.

Before and after Flux reconciles `alloy`, `blackbox-exporter`, `gatus`,
`goldilocks`, `grafana`, `keda` and `kube-prometheus-stack`, check the following:

- Prometheus still shows healthy Alloy, Gatus, Grafana, kube-state-metrics, Prometheus
  Operator, Prometheus and Alertmanager targets, including both config reloaders.
  Check the blackbox gateway and NAS probe results and compare all target health
  with the baseline, including the database PodMonitors.
- Fresh Talos machine logs arrive in Loki through Alloy. Query recent logs in
  Grafana to verify the complete path.
- Prometheus, Alertmanager, Grafana, Gatus and Goldilocks answer through their
  configured routes. Complete a Grafana OAuth login, query its datasources, and
  confirm the Homepage Prometheus and Gatus widgets load.
- Confirm Prometheus and Loki can deliver alerts to Alertmanager and a notification
  reaches the configured receiver. Confirm Goldilocks still shows VPA recommendations.
- Run server-side dry runs of an existing PrometheusRule and ScaledObject to
  verify admission. Read the external metrics API and confirm a Prometheus-backed
  ScaledObject continues to report a metric and scale as expected.
- From an unrelated regular pod, use bounded connection timeouts to verify that
  direct access to the Alloy log receiver, blackbox exporter and Prometheus API
  is blocked. Check the verdicts in Hubble and use ordinary pod traffic for this
  test, since host traffic follows the path described above.

If a required flow is blocked, revert the policy change and reconcile the
affected Flux Kustomization to prune the policy. Recheck the failing flow.

## Consequences

- The exceptions have one written home. A new exception goes in this ADR's table in the same PR as its label change.
- `downloads` stays unenforced until qBittorrent is separated; until then `warn` and `audit` are the only signal there.
- Policies roll out slowly on purpose. A pod that no policy selects stays reachable from any other pod in the cluster; only the workloads listed above are isolated, and only as far as their own policy says.
- Cilium policies match pods, not the host, so hostNetwork workloads such as Music Assistant are only partly covered by any policy added here.
