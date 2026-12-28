# Container memory limits

A `limits.memory` on a container means a leak or a spike is OOM-killed in that container instead of starving
its neighbours on the single node. Part 1 (#1863) sets limits on the 36 containers listed below, in 27
workloads (26 HelmReleases) in the `downloads`, `home-automation`, `network` and `security` namespaces. Other
workloads are not covered yet. Tracked in #1327.

## The rule

- `limits.memory` targets 1.5x the 30-day peak working set of the container. The shipped values are
  provisional until the peaks are read (see below).
- Set `requests.memory` explicitly: a limit alone becomes the request.
- No CPU limits (they throttle without protecting anything on one node).
- Operator-generated pods (CNPG, Dragonfly) are sized through their custom resources, not here.

## Provisional limits

These values are provisional estimates. Part 1 was written without access to the metrics store, so no
30-day peak is behind them. Each limit was set from the app's existing request where it had one (elasticsearch's request was raised from 512Mi to 9Gi to match its 8G heap), or an estimate for the app
type where it had none, and errs high on purpose: the request-to-limit ratio runs from 1.8x (elasticsearch)
to 16.4x (tdarr node), most rows at 4x or 8x. The tightening is tracked on issue 1327: requests near the
median and limits at 1.5x the 30-day peak working set. Part 2 (#1328) is still open.

Two limits rest on estimates that only show under load: esphome (2Gi, an ESP-IDF compile, no CPU limit; the env var `ESPHOME_DEFAULT_COMPILE_PROCESS_LIMIT=4` is set in the same release and caps parallel compilers, because ESPHome sets no cap and the pod sees every host CPU) and
the tdarr node (4Gi, transcodes). The post-merge checklist below exercises both.

### Every limit

Requests and limits are `memory`, from the manifests. "init" marks an init container; "sidecar" marks a native sidecar (an init container with `restartPolicy: Always`, so it keeps running).

| Namespace | Workload | Container | Request | Limit | Limit / request |
| --- | --- | --- | --- | --- | --- |
| downloads | bazarr-4k | app | 128Mi | 512Mi | 4.0x |
| downloads | bazarr-4k | subcleaner | 16Mi | 128Mi | 8.0x |
| downloads | bazarr | app | 128Mi | 512Mi | 4.0x |
| downloads | bazarr | subcleaner | 16Mi | 128Mi | 8.0x |
| downloads | flaresolverr | app | 256M | 1Gi | 4.2x |
| downloads | jellyseerr | app | 256Mi | 1Gi | 4.0x |
| downloads | lidarr | app | 1Gi | 3Gi | 3.0x |
| downloads | maintainerr | app | 128Mi | 1Gi | 8.0x |
| downloads | prowlarr | app | 128Mi | 1Gi | 8.0x |
| downloads | qbittorrent | gluetun-update (init) | 32Mi | 256Mi | 8.0x |
| downloads | qbittorrent | gluetun (sidecar) | 64Mi | 512Mi | 8.0x |
| downloads | qbittorrent | socks5 (sidecar) | 16Mi | 128Mi | 8.0x |
| downloads | qbittorrent | app | 512Mi | 4Gi | 8.0x |
| downloads | qbittorrent | vuetorrent | 32Mi | 256Mi | 8.0x |
| downloads | radarr-4k | app | 512Mi | 2Gi | 4.0x |
| downloads | radarr | app | 512Mi | 2Gi | 4.0x |
| downloads | sabnzbd | app | 512Mi | 3Gi | 6.0x |
| downloads | sonarr-4k | app | 1Gi | 3Gi | 3.0x |
| downloads | sonarr | app | 1Gi | 3Gi | 3.0x |
| downloads | tautulli | app | 128Mi | 512Mi | 4.0x |
| downloads | tdarr | app | 512Mi | 2Gi | 4.0x |
| downloads | tdarr-inform | node | 32Mi | 256Mi | 8.0x |
| downloads | tdarr-node | node | 250Mi | 4Gi | 16.4x |
| downloads | tubearchivist | app | 512Mi | 4Gi | 8.0x |
| downloads | tubearchivist-elasticsearch | app | 9Gi | 16Gi | 1.8x |
| home-automation | esphome | app | 256Mi | 2Gi | 8.0x |
| home-automation | node-red | app | 128Mi | 512Mi | 4.0x |
| network | cloudflare-tunnel | app | 32Mi | 256Mi | 8.0x |
| network | dnscrypt-proxy | app | 32Mi | 256Mi | 8.0x |
| network | pihole-external-dns | external-dns | 32Mi | 128Mi | 4.0x |
| network | pihole | init (init) | 64Mi | 512Mi | 8.0x |
| network | pihole | pihole | 256Mi | 1536Mi | 6.0x |
| network | pihole | exporter | 32Mi | 128Mi | 4.0x |
| security | authentik | init-db (init) | 64Mi | 256Mi | 4.0x |
| security | authentik | server | 512Mi | 2Gi | 4.0x |
| security | authentik | worker | 512Mi | 2Gi | 4.0x |

The DNS controllers (`cloudflare-dns`, `cloudflare-dns-brtest`) are not covered yet: the WP public zone
safety check allows only a reviewed set of keys in their values, so adding `resources` there needs that
check widened first. Tracked on issue 1327, with the widening of that check first.

## Post-merge checklist

1. No pod is Pending in `downloads`, `home-automation`, `network` or `security` (a raised request, such as
   elasticsearch at 9Gi, can leave a pod unschedulable):

   ```sh
   for ns in downloads home-automation network security; do
     kubectl -n "$ns" get pods --field-selector=status.phase=Pending
   done
   ```

2. The OOM check below, which covers both `containerStatuses` and `initContainerStatuses`.
3. Within 24 hours, compile one esphome firmware and run tdarr with every configured transcode worker busy on a 4K source (the worker count is set in the Tdarr node settings, not in the manifests; one transcode can under-test the 4Gi node limit), then repeat the OOM check.

## OOM check

After a change that adds or lowers limits, wait 24 hours and look for containers killed for memory.
Primary check, in the metrics store:

```promql
increase(container_oom_events_total{container!=""}[24h]) > 0
```

The kube-state-metrics series see only the last termination of a pod that still lives. Use them over the same window for regular and init containers, and treat the existing OomKilled alert as a second signal for regular containers only (it never fires for init containers or native sidecars such as gluetun and socks5):

```promql
max_over_time(kube_pod_container_status_last_terminated_reason{reason="OOMKilled"}[24h]) == 1
max_over_time(kube_pod_init_container_status_last_terminated_reason{reason="OOMKilled"}[24h]) == 1
```

Fallback from the API: `lastState` is lost when a pod is replaced (Reloader and Renovate roll pods
often), and init containers report under `initContainerStatuses`:

```sh
kubectl get pods -A -o json | jq -r '.items[] | . as $p
  | (.status.containerStatuses[]?, .status.initContainerStatuses[]?)
  | select(.lastState.terminated.reason == "OOMKilled")
  | "\($p.metadata.namespace)/\($p.metadata.name) \(.name)"'
```

Raise any hit to 1.5x its observed peak, in a PR of its own.
