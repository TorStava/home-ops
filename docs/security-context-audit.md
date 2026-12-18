# securityContext audit

The original audit (#1372) covered 107 HelmReleases under `kubernetes/apps/`, including 84 app-template
releases and 23 upstream charts. The downloads update (#1609) refreshed those rows for downloads and
added Unpackerr. The tables now cover **108 releases** (85 app-template and 23 upstream).

At the time of #1609, the full inventory counted **123 releases** (96 with app-template values and 27
upstream). The script reads the manifests. Charts and images may supply additional defaults at runtime.
Run it with PyYAML installed to see the current list and count.

```sh
python3 scripts/securitycontext-inventory.py
python3 scripts/securitycontext-inventory.py --count
```

The script prints `upstream chart` instead of the context columns for a release whose values do not follow
app-template. Release names written as `${APP}` (a Flux substitution) are listed by their folder path.

Columns for the app-template apps: **user** is the pod-level `runAsNonRoot` and `runAsUser` (`unset` means
the image decides, normally root); **seccomp** is `seccompProfile: RuntimeDefault` on the pod or a container;
**caps** is `capabilities.drop: [ALL]` on at least one container; **rootfs** is `readOnlyRootFilesystem` on at
least one container. A `uid 0` value or a container-level `runAsUser` is noted in the last column.

## What was hardened in #1372

Four stateless apps, each with a chart that exposes the values and an image that already runs as a
non-root user. No media, database, VPN, NFS or hostPath volume.

| App | Change | Why it is safe |
| --- | --- | --- |
| `self-hosted/it-tools` | `runAsNonRoot: true`, `seccompProfile: RuntimeDefault` | Already ran as uid 1000 on port 8080 with a read-only root; static site, no state. |
| `default/echo` | `seccompProfile: RuntimeDefault`; listens on 8080 instead of 80 (Service stays on 80) | Already uid 65534, drop ALL, read-only root; no state. A non-root user without capabilities should not bind 80 (see Ports). |
| `observability/blackbox-exporter` | `seccompProfile: RuntimeDefault` | Already uid 65534, drop ALL, read-only root; stateless prober. |
| `observability/redfish-exporter` | `seccompProfile: RuntimeDefault` | Already uid 65534, drop ALL, read-only root; stateless exporter. |

`RuntimeDefault` only blocks syscalls the container runtime's default profile already blocks, so an app that
runs non-root with no extra capabilities is not expected to notice it.

### Ports

A non-root user with `drop: [ALL]` cannot bind a port below 1024 unless the node allows it. `default/echo`
listened on 80 and only worked because the container runtime sets `net.ipv4.ip_unprivileged_port_start=0` in
the pod network namespace (read live: `0`). That is not set by anything in this repo, so the app now listens
on 8080 (`HTTP_PORT`, both probes) and its Service keeps port 80 with `targetPort: 8080`; the route and the
`ServiceMonitor` still use the Service. The other three hardened apps already listen above 1024: it-tools 8080,
blackbox-exporter 9115, redfish-exporter 9610. Other apps outside this batch (the Arr apps, qBittorrent,
SABnzbd, Gatus, Paperless, Lidarr) already run non-root with `drop: [ALL]` on port 80 and depend on the same
runtime default; they are unchanged.

### How a regression shows, and rollback

What a failed rollout does depends on the app. Do not assume the old pod keeps serving.

| App | Strategy (live) | Probes (live) | A bad new pod means |
| --- | --- | --- | --- |
| `default/echo` | `RollingUpdate` 25% surge, 25% unavailable (one pod: surge 1, unavailable 0) | readiness and liveness `GET /healthz` on 8080 | New pod stays `0/1`; the old pod keeps serving until it is Ready. |
| `observability/blackbox-exporter` | same | readiness and liveness `GET /` on 9115 | Same: old pod keeps serving. |
| `observability/redfish-exporter` | `RollingUpdate`, surge `0%`, unavailable 1 | readiness and liveness `GET /metrics` on 9610 | **The old pod is removed first.** A bad new pod is an outage of the exporter: `up == 0` for its target until a fix or rollback. |
| `self-hosted/it-tools` | `RollingUpdate` 25% / 25% (surge 1, unavailable 0) | **none** (no liveness, readiness or startup probe in the Deployment) | The new pod counts as Ready as soon as its container runs, so the old pod is removed even if the app does not answer. A crash shows as `CrashLoopBackOff`; a running but broken app shows nothing in Kubernetes. |

Signals: a blocked syscall or a non-root start failure shows as `CrashLoopBackOff` or `Error`. A refused
`runAsNonRoot` shows as `CreateContainerConfigError` ("container has runAsNonRoot and image will run as
root"). The exporters also show in `Prometheus` as target `up == 0`, and a stuck upgrade shows as a Flux
`HelmRelease` not Ready.

Check after the HelmRelease upgrade:

```sh
kubectl -n <ns> get pods -l app.kubernetes.io/name=<app>      # READY 1/1, RESTARTS 0 after a minute
kubectl -n <ns> rollout status deploy/<app> --timeout=120s
kubectl -n <ns> logs deploy/<app>
flux get hr -n <ns> <app>
```

`it-tools` has no probe, so test it over HTTP yourself and expect `200` (the static site returns its page on `/`):

```sh
kubectl -n self-hosted port-forward deploy/it-tools 8080:8080 &    # note the PID, kill it afterwards
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
```

`redfish-exporter` has a gap in its metrics on every upgrade of this release (old pod first): plan the merge
for that, and run the same port-forward and `curl` against `/metrics` on port 9610. For `echo`, use port 8080
and path `/healthz`.

Rollback: revert the PR (or the single app's lines) and let Flux reconcile. Removing the added
`seccompProfile` (and `runAsNonRoot` for `it-tools`) restores the previous spec; for `echo` also restore
`HTTP_PORT: 80` and the Service `port`/`targetPort` lines. For urgent recovery, follow the steps below.

### Urgent Helm rollback

1. Suspend retries with `flux suspend hr -n <ns> <release>`. Check `helm history <release> -n <ns>`
   and the live workload template. Flux may already have rolled back the failed upgrade.
2. **Skip the Helm rollback if the good template is already restored.** If a Helm operation is
   still running, avoid starting a second one. For Pi-hole, [check the failed pod](#pi-hole-stuck-before-ready)
   even while a rollback waits for readiness.
3. If the bad template remains and Helm is idle, use the history to identify a known-good
   revision from before the failure. Run `helm rollback <release> <known-good-revision> -n <ns>`
   with that explicit number. Omitting it or using `0` selects the previous revision, which
   can be the failed upgrade after automatic remediation.
4. Verify the live template, rollout and service. Once Flux has applied the Git revert to the
   HelmRelease, run `flux resume hr -n <ns> <release>` and `flux reconcile hr -n <ns> <release>`.
   Repeat the functional checks.

## Home automation, security, network, observability and default (#1611)

Ten of 22 releases changed. The [inventory](../scripts/securitycontext-inventory.py) reports
seccomp for the 12 releases with app-template values. To include upstream charts, compare the
pinned Helm renders as well. Count a release once if any regular, init or Helm test container
lacks `RuntimeDefault` at both pod and container level.

| Namespace | Releases | Missing seccomp in app-template values | Missing seccomp in Helm renders |
| --- | ---: | ---: | ---: |
| home-automation | 2 | 2 → 0 | 2 → 0 |
| security | 2 | Both upstream | 2 → 0 |
| network | 6 | 3 → 0 | 3 → 0 |
| observability | 11 | 2 → 0 | 3 → 0 |
| default | 1 | 0 → 0 | 0 → 0 |

The renders cover 50 container specs, including three VPA test hooks. All disable privilege
escalation and 47 drop all capabilities. The inventory counts a drop on any container, so
Pi-hole's exporter masks two exceptions. See the [exception notes](../scripts/kubeconform.allowlist)
and [manifest tests](../scripts/tests/test_infrastructure_contexts.py). The counts exclude pods
created later by operators. No rendered pod uses host networking or a privileged container.
Users, groups, mounts, ports and filesystem modes stay unchanged.

| Release | Decision |
| --- | --- |
| ESPHome | Add seccomp and disable escalation. Keep capabilities for Device Builder's raw ICMP probes until the pod's `ping_group_range` is verified to allow unprivileged ping. |
| Node-RED | Add all three controls. The process already runs as a non-root user on port 1880. |
| Authentik | Add seccomp to the server, worker and blueprint sync job. Disable escalation and drop all capabilities for the server, worker and database init client. Sync already has both restrictions. |
| Trivy Operator | Add seccomp to the operator and its scan job configuration. The chart restricts both containers and the server already has all three controls. |
| Cloudflare Tunnel, DNSCrypt Proxy, Alloy | Add seccomp only. All three already disable escalation and drop all capabilities. Alloy uses the pod network and Kubernetes API. |
| Pi-hole | Add pod seccomp. Keep capabilities for gravity and ownership-preserving copies in init, and for startup ownership changes, user switching and DNS on port 53. The exporter already drops all capabilities. |
| Gatus | Add pod seccomp and restrict the config watcher. It writes to the existing shared volume under the pod's non-root user. |
| Goldilocks VPA | Add container seccomp to Helm test hooks only. The recommender already has all three controls. |
| Both Cloudflare DNS releases, Pi-hole ExternalDNS | Leave unchanged. The ExternalDNS chart supplies all three controls. |
| Echo, Blackbox Exporter, Redfish Exporter, Goldilocks, Scrutiny | Leave unchanged. All three controls are already explicit. |
| Grafana, KEDA, kube-prometheus-stack, Loki | Leave unchanged. Rendered containers already have all three controls. The Prometheus and Alertmanager resources specify pod seccomp. Node exporter is disabled here and runs separately for host metrics. |

### Rollout and rollback

Plan for a DNS interruption when the single Pi-hole replica restarts. After Flux picks up the
revision, check `flux get hr -n <namespace>` and reconcile pending changes with
`flux reconcile hr -n <namespace> <release>`. A pod template change triggers a rollout. If an
active controller still needs a restart after reconciliation, run
`kubectl -n <namespace> rollout restart <kind>/<name>` once. Wait for each with
`kubectl -n <namespace> rollout status <kind>/<name> --timeout=5m`. Check Ready counts, init
completion, restarts and permission errors. Leave scaled-down workloads stopped.

| Namespace | Controllers to check | Functional check |
| --- | --- | --- |
| home-automation | Deployments `esphome`, `node-red` | Check device status, a firmware compile and saved flows. |
| security | Deployments `authentik-server`, `authentik-worker`, `trivy-operator` | Check sign-in and worker tasks, the next blueprint sync and the next scan job's pod profile and report. |
| network | Deployments `dnscrypt-proxy`, `cloudflare-tunnel` and StatefulSet `pihole` | Check upstream resolution, TCP and UDP DNS through Pi-hole, gravity updates and a tunneled route. |
| observability | DaemonSet `alloy` and Deployment `gatus` | Check fresh logs and discovered endpoints. No restart for VPA test hooks. |

Echo and unchanged releases need no restart. If a check fails, revert the affected release's
context changes and update **only that release's expectations** in
[`test_infrastructure_contexts.py`](../scripts/tests/test_infrastructure_contexts.py) in the
same rollback PR. Run `python3 -m pytest -q scripts/tests/test_infrastructure_contexts.py`.
Reconcile after the revert lands. If recovery cannot wait, follow the
[urgent Helm rollback](#urgent-helm-rollback) steps.

#### Pi-hole stuck before Ready

With `OrderedReady` and `RollingUpdate`, the StatefulSet can wait indefinitely for its only
pod even after a Git revert or Helm rollback. Follow the Kubernetes
[forced rollback procedure](https://v1-36.docs.kubernetes.io/docs/concepts/workloads/controllers/statefulset/#forced-rollback).

1. Confirm the live StatefulSet has the known-good template. For this revert, expect
   `SECCOMP` to show `<none>` on the template. Check that `pihole-0` still has the failed
   `RuntimeDefault` configuration and its Ready condition is `False`.

   ```sh
   kubectl -n network get sts pihole -o custom-columns=SECCOMP:.spec.template.spec.securityContext.seccompProfile.type
   kubectl -n network get pod pihole-0 -o custom-columns='SECCOMP:.spec.securityContext.seccompProfile.type,READY:.status.conditions[?(@.type=="Ready")].status'
   ```

2. **Only after confirming both conditions**, delete the failed pod with
   `kubectl -n network delete pod pihole-0`. Leave the PVC intact.
3. Wait for `kubectl -n network rollout status statefulset/pihole --timeout=5m` and confirm
   the replacement is Ready. From a DNS client, set `PIHOLE_IP` to the Pi-hole service address
   and verify that both UDP and TCP return answers.

   ```sh
   dig "@${PIHOLE_IP:?}" example.com A +notcp +ignore
   dig "@${PIHOLE_IP:?}" example.com A +tcp
   ```

## Self-hosted follow-up (#1610)

This pass adds pod-level `RuntimeDefault` to 17 of the 52 releases. It leaves users, groups,
root filesystem modes, mounts, ports and startup commands unchanged. All 32 containers, including
12 init containers, disable privilege escalation. All except the two nginx masters drop every
capability. These are manifest checks. A successful render cannot establish that a process starts
or that it can read existing data.

The [inventory](../scripts/securitycontext-inventory.py) recognizes controller values in 51 releases.
The number without explicit seccomp falls from 39 to 22. The number missing either seccomp or a
drop of `ALL` falls from 40 to 25. The inventory counts a control anywhere in a release.
The [regression test](../scripts/tests/test_self_hosted_contexts.py) checks each controller and
each regular and init container in the changed releases. A controller's pod security context
replaces the default in app-template 5.3.0.

### Release decisions

The database init image starts as a non-root user and runs PostgreSQL client commands over the
network. Creating a database or extension requires database privileges only. For skipped releases,
verify the listed behavior with the deployed image and representative mounts before trying again.

| Release or group | Status | Change or reason |
| --- | --- | --- |
| BentoPDF, Mermaid | Changed | Add seccomp only. Keep nginx worker setup capabilities and writable roots. |
| BookOrbit | Changed | Add seccomp and restrict both database init steps. Extension setup invokes the SQL client directly. |
| Docmost, Homebox, Joplin, Tandoor, Umami, Vikunja | Changed | Add seccomp and restrict database init. The apps and Tandoor migration already run without capabilities or privilege escalation. |
| draw.io | Changed | Add seccomp and drop all capabilities. Tomcat runs as a non-root user on 8080 and keeps writable startup configuration. |
| Gods Eye View, ntfy, Ollama | Changed | Add seccomp only. The existing controls cover all containers, including the build and gateway. |
| Karakeep | Changed | Add seccomp to all three controllers. Restrict the app and Meilisearch under their existing non-root user. Chrome already drops all capabilities and starts without its sandbox. Disable escalation there too. |
| n8n, Outline | Changed | Add seccomp and restrict the apps and database init. Both apps already run as non-root on high ports. |
| Watchstate | Changed | Add all three controls. The rootless process keeps the existing data group and listener on 8080. |
| Actual, AFFiNE | Skipped | Verify data ownership on startup and AFFiNE migration access to both volume subpaths before dropping capabilities. |
| Audiobookshelf | Skipped | The listener uses port 80. Test an unprivileged port with the probes, Service and existing library mounts together. |
| Bambu Studio | Skipped | Verify storage sidecar access to shared desktop files. Its container-level group settings cannot establish volume ownership. |
| Calibre, Calibre-Web Automated, Grocy | Skipped | Exercise the s6 bootstrap, ownership changes and user switching under the runtime profile. Include the desktop session for Calibre. |
| Excalidraw | Skipped | Verify the image entrypoint and worker startup on port 80 with privilege escalation disabled. |
| Firefly III | Skipped | Verify crontab installation and job execution with privilege escalation disabled. |
| Forgejo | Skipped | The chart applies container settings to directory and configuration init steps too. Verify setup on an existing data volume before a Recreate rollout. |
| FreshRSS | Skipped | Verify Apache startup, feed extraction and the mkfd entrypoint across the three controllers. |
| Homepage | Skipped | Verify startup writes with the mounted configuration files before dropping ownership capabilities. |
| Immich, Immich Pet Tagger | Skipped | Verify library access and model cache writes for the server, machine learning and tagging processes. |
| Jellyfin, Kavita, Komga | Skipped | Verify existing config volume and network library permissions, including Jellyfin device access. |
| Linkwarden | Skipped | Verify browser launch and archive writes without capabilities. |
| LocalAI | Skipped | Exercise backend initialization and model loading under the runtime profile. |
| Paperless | Skipped | Verify OCR package installation and document conversion with the proposed restrictions. |
| Penpot | Skipped | The frontend uses high ports. Backend asset writes and exporter browser startup still need testing. |
| Six product-managed releases | Skipped | Outside this pass, including the related storage, identity and backup releases. |
| Browserless, changedetection.io, Fleet Status, Healthchecks, IT Tools | Left alone | Already declare all three controls. |
| Collabora | Left alone | Its namespace and chroot jails use privileged helpers. |
| Frigate, Wallos | Left alone | Retain the existing startup capabilities for ownership changes and service supervision. |

### Rollout

After Flux reconciles the revision, check `flux get hr -n self-hosted`. Reconcile any pending
changed release with `flux reconcile hr -n self-hosted <release>`. Confirm that the new pod
template reached every active Deployment, including all three Karakeep Deployments. Restart an
active Deployment only if it still needs to roll after reconciliation. Wait with
`kubectl -n self-hosted rollout status deployment/<name> --timeout=5m`. Leave scaled-down
workloads stopped and check them at their next start.

Check init completion, readiness, restarts and permission errors. Exercise database migrations,
the build and gateway, browser capture and search, and writes to existing storage. Test HTTP
responses even when a pod is Ready. If startup or a functional check regresses, revert the
affected release's context changes and follow the rollback procedure above.

## Downloads follow-up (#1609)

This pass covers all 23 downloads releases. Every controller now uses pod-level `RuntimeDefault`, and
every container and init container disables privilege escalation. Users, groups, root filesystem modes,
mounts, ports and startup commands are unchanged. Five containers keep capabilities, listed below.
These are manifest checks. A successful render does not prove that a process starts or that it can
write existing data.

In the [inventory](../scripts/securitycontext-inventory.py), downloads releases without explicit seccomp
fall from 21 to 0. Releases missing either seccomp or a drop of `ALL` fall from 21 to 3. The
[regression test](../scripts/tests/test_downloads_contexts.py) checks each controller and each regular
and init container in the 21 changed releases. It fails if a container outside the exception list
stops dropping `ALL` or adds a capability.

### Release decisions

| Release | Status | Change or reason |
| --- | --- | --- |
| Bazarr, Bazarr 4K | Left alone | The pod and both containers already declare all three controls. |
| Jellyseerr, Lidarr, Maintainerr, Plex Courses, Prowlarr, Radarr, Radarr 4K, Recyclarr, SABnzbd, Sonarr, Sonarr 4K, Tautulli, Unpackerr | Changed | Add seccomp only. The existing container settings already disable escalation and drop all capabilities. |
| FlareSolverr | Changed | Add all three controls. The image runs as an unprivileged user and starts Chromium without its sandbox. |
| Tdarr Inform, Tube Archivist Elasticsearch | Changed | Add all three controls. Both already start as uid 1000. |
| qBittorrent | Changed | Add seccomp, and disable escalation and drop `ALL` for the VueTorrent git-sync container. |
| Subgen | Changed, exception | Add seccomp and disable escalation. Keep capabilities: startup creates the PUID/PGID account, chowns paths and switches user with gosu. |
| qBittorrent Gluetun sidecar | Left alone, exception | Already disables escalation. Keeps `NET_ADMIN` and the startup capabilities for tunnel and firewall setup. |
| Tdarr, Tdarr Node | Changed, exception | Add seccomp and disable escalation. Keep capabilities: s6 starts as root to chown mounts and switch to the configured UID and GID. |
| Tube Archivist | Changed, exception | Add seccomp, disable escalation and drop `ALL`, then add back `DAC_OVERRIDE` and `FOWNER`. The `/youtube` media tree is owned `568:ta` (mount root mode 770) with files at 640 and directories at 750, so root, which is in group 568 but has no group write on them, could not add files to existing channel directories or delete and replace files without those two capabilities. Downloads would fail while the pod stays Ready. The `/cache` check below found one stale empty file, deleted on Wed 16 Dec 2026. Startup (v0.6.1) does no chown or user switch. |

### Rollout

After Flux reconciles, check `flux get hr -n downloads` and reconcile any pending changed release
with `flux reconcile hr -n downloads <release>`. Confirm that the new pod template reached every active
Deployment, including Recyclarr, and wait with
`kubectl -n downloads rollout status deployment/<name> --timeout=5m`. Leave scaled-down workloads
stopped and check them at their next start. Confirm that the next Plex Courses CronJob run completes.

Check Tdarr and Tdarr Node startup and access to their mounts. For Tube Archivist, a pod can stay
Ready while celery tasks fail, so check the work itself: download one video, confirm its thumbnail
appears under `/cache`, and search the logs:
`kubectl -n downloads logs deploy/tubearchivist-web --since=1h | grep -i permissionerror`.

Cache ownership check (read-only, run on the live Tube Archivist pod before this change):
`kubectl -n downloads exec deploy/tubearchivist-web -- find /cache ! -user 0 \( ! -perm -g+w -o \( ! -group 0 ! -group 568 \) \)`
covers files and groups, not only directories. It listed one file: an empty, stale
`.ta-root-write-test` (owner 568, mode 0640) that root cannot write without `DAC_OVERRIDE`.
A person deleted it on Wed 16 Dec 2026 (`kubectl -n downloads exec deploy/tubearchivist-web -- rm /cache/.ta-root-write-test`;
the app recreates its own test file) and reran the check: it printed nothing. The database
`/cache/db.sqlite3` is root-owned with group 568 and mode 0664, so root writes it without the
capabilities. This check only explains the stale file; `DAC_OVERRIDE` and `FOWNER` stay for the media tree (below). If the PermissionError search above
ever finds a hit, rerun the check first; the fix is to chown the cache once, or revert the release.

Media tree check (read-only, on the live pod): `/youtube` held 7038 files at mode 640 and 224
directories at mode 750, all owned `568:ta`; the mount root is `568:ta` at 770. Root is in group
568 but has no group write on those files and directories, so `DAC_OVERRIDE` and `FOWNER` stay.

### Rollback

Revert the PR, or only the affected release's `securityContext` lines, and let Flux reconcile.
For immediate recovery, follow the [urgent Helm rollback](#urgent-helm-rollback) steps in
the `downloads` namespace.

The tables below preserve the original audit snapshot from #1372; #1609 refreshed the downloads rows.

## Audited app-template apps (85)

Notes come from the values (volumes, sidecars, images); `unverified` rows were not run read-only or as another
user.

Blocker codes: **root** the image or its entrypoint needs root (chown, s6, nginx on port 80);
**media** touches media or NFS; **db** has a database or init job; **vpn** VPN sidecar;
**hw** device, hostPath or privileged; **unverified** the image's non-root support is not documented here, so
it was not changed; **-** nothing blocks it, left for a later batch.

| App | user | seccomp | caps | rootfs | Blocker / note |
| --- | --- | --- | --- | --- | --- |
| `database/cnpg/barman-cloud` | nonroot 10001 | no | ALL | ro | -: seccomp only left (CNPG backup plugin, left alone) |
| `database/cnpg/pgadmin` | nonroot 5050 | no | no | rw | db: pgAdmin; an init container runs as uid 0 to chown the PVC |
| `database/dragonfly` | nonroot 1000 | no | ALL | ro | -: already hardened (seccomp only) |
| `default/echo` | nonroot 65534 | yes | ALL | ro | done: seccomp added here; app moved to port 8080 (Service keeps 80) |
| `downloads/bazarr/bazarr` | nonroot 568 | yes | ALL | ro | done earlier (hardened); NFS mount, git-sync sidecar |
| `downloads/bazarr/bazarr-4k` | nonroot 568 | yes | ALL | ro | done earlier (hardened); NFS mount, git-sync sidecar |
| `downloads/bazarr/subgen` | unset | yes | no | rw | RuntimeDefault; startup creates the PUID/PGID account, chowns paths, and switches user with gosu. |
| `downloads/flaresolverr` | unset | yes | ALL | rw | RuntimeDefault and drop ALL. |
| `downloads/jellyseerr` | unset | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/lidarr` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/maintainerr` | nonroot 568 | yes | ALL | rw | RuntimeDefault; existing container restrictions retained. |
| `downloads/plex-courses` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/prowlarr` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/qbittorrent` | nonroot 568 | yes | ALL | ro | RuntimeDefault; the Gluetun VPN sidecar keeps NET_ADMIN and its startup capabilities for tunnel and firewall setup. |
| `downloads/radarr` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/radarr-4k` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/recyclarr` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/sabnzbd` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/sonarr` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/sonarr-4k` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/tautulli` | nonroot 568 | yes | ALL | ro | RuntimeDefault; existing container restrictions retained. |
| `downloads/tdarr` | unset | yes | no | rw | Privilege escalation disabled. s6 starts as root and keeps capabilities to chown mounts and switch to the configured UID and GID. |
| `downloads/tdarr/inform` | uid 1000 | yes | ALL | rw | RuntimeDefault and drop ALL. |
| `downloads/tdarr/node` | unset | yes | no | rw | Privilege escalation disabled. s6 starts as root and keeps capabilities to chown mounts and switch to the configured UID and GID. |
| `downloads/tubearchivist` | unset | yes | ALL, adds DAC_OVERRIDE, FOWNER | rw | Root must write the `568:ta` media tree (files 640, directories 750); a read-only check of `/cache` found one stale empty file, deleted before rollout. [v0.6.1 startup](https://github.com/tubearchivist/tubearchivist/blob/v0.6.1/docker_assets/run.sh) leaves file ownership unchanged. |
| `downloads/tubearchivist/elasticsearch` | nonroot 1000 | yes | ALL | rw | RuntimeDefault and drop ALL. |
| `downloads/unpackerr` | nonroot 568 | yes | ALL | rw | RuntimeDefault; existing container restrictions retained. |
| `home-automation/esphome` | unset | no | no | rw | unverified: image user not checked; config PVC |
| `home-automation/node-red` | nonroot 1000 | no | no | rw | unverified: flow state and device nodes |
| `immich-direct/photos-direct` | nonroot 1000 | yes | ALL | ro | -: already hardened |
| `kube-system/generic-device-plugin` | uid 0 | yes | ALL | ro | hw: hostPath, root user, device plugin |
| `music-assistant/music-assistant` | nonroot 1000 | no | no | rw | media: NFS; `hostNetwork` for discovery |
| `network/cloudflare-tunnel` | nonroot 1000 | no | ALL | ro | -: seccomp only left (infra, left alone) |
| `network/dnscrypt-proxy` | nonroot 1000 | no | ALL | rw | -: seccomp only left (DNS path, left alone) |
| `network/pihole` | unset | no | ALL | rw | root: needs NET_BIND_SERVICE or root for port 53 |
| `observability/alloy` | nonroot 473 | no | ALL | rw | unverified: log collector, reads node paths |
| `observability/blackbox-exporter` | nonroot 65534 | yes | ALL | ro | done |
| `observability/gatus` | nonroot 1000 | no | ALL | ro | -: seccomp only left (probe uptime state) |
| `observability/redfish-exporter` | nonroot 65534 | yes | ALL | ro | done |
| `self-hosted/actual` | unset | no | no | rw | unverified: image uid and state |
| `self-hosted/affine` | unset | no | no | rw | db: Postgres/Redis, init container |
| `self-hosted/afterword` | nonroot 1001 | no | ALL | ro | -: seccomp only left (own app) |
| `self-hosted/audiobookshelf` | unset | no | no | rw | media: NFS library |
| `self-hosted/bambu-studio` | unset | no | no | rw | root: linuxserver-style image (s6, PUID) |
| `self-hosted/bentopdf` | uid 0 | no | no | rw | root: runs as uid 0 |
| `self-hosted/bookorbit` | nonroot 568 | no | ALL | ro | media: NFS library |
| `self-hosted/browserless` | nonroot | yes | ALL | rw | -: seccomp only left; Chrome sandbox needs testing |
| `self-hosted/calibre` | unset | no | no | rw | root: linuxserver-style image; NFS |
| `self-hosted/calibre-web-automated` | unset | no | no | rw | root: linuxserver-style image; NFS |
| `self-hosted/collabora` | unset | no | no | rw | root: loolwsd needs capabilities (chroot jails) |
| `self-hosted/docmost` | nonroot 1000 | no | ALL | rw | db: Postgres and Redis |
| `self-hosted/drawio` | unset | no | no | rw | unverified: Tomcat image, user not documented as non-root |
| `self-hosted/excalidraw` | unset | no | no | rw | root: nginx on port 80 |
| `self-hosted/firefly-iii` | unset | no | no | rw | db: Postgres; init container |
| `self-hosted/fleet-status` | nonroot 101 | yes | ALL | ro | done earlier (hardened) |
| `self-hosted/freshrss` | uid 0 | no | no | rw | root: uid 0; init container, Redis/DB sidecars |
| `self-hosted/frigate` | unset | yes | ALL | rw | hw: values mention `privileged`; NFS recordings |
| `self-hosted/gods-eye-view` | nonroot 1000 | no | ALL | ro | -: seccomp only left |
| `self-hosted/homebox` | nonroot 1000 | no | ALL | ro | -: seccomp only left (state PVC) |
| `self-hosted/homepage` | unset | no | no | rw | unverified: needs tested uid and writable config |
| `self-hosted/immich/pet-tagger` | unset | no | no | rw | unverified: image user not documented; model cache PVC |
| `self-hosted/it-tools` | nonroot 1000 | yes | ALL | ro | done |
| `self-hosted/jellyfin` | unset | no | no | rw | media: NFS, GPU |
| `self-hosted/joplin` | nonroot 1001 | no | ALL | rw | db: Postgres |
| `self-hosted/karakeep` | nonroot 1000 | no | ALL | rw | db: Meilisearch and browser sidecars |
| `self-hosted/kavita` | unset | no | no | rw | media: NFS library |
| `self-hosted/komga` | unset | no | no | rw | media: NFS library |
| `self-hosted/linkwarden` | unset | no | no | rw | db: Postgres; init container |
| `self-hosted/localai` | unset | no | no | rw | state: model volume; needs a tested uid |
| `self-hosted/mermaid` | unset | no | no | rw | unverified: image user not documented here |
| `self-hosted/n8n` | uid 1000 | no | no | rw | db: Postgres, init container; seccomp only left |
| `self-hosted/ntfy` | nonroot 1000 | no | ALL | ro | -: seccomp only left (cache/state PVC) |
| `self-hosted/ollama` | nonroot 1000 | no | ALL | ro | state: model volume; needs a tested uid |
| `self-hosted/outline` | unset | no | no | rw | db: Postgres, Redis |
| `self-hosted/paperless` | unset | no | no | rw | media: NFS, Redis, db |
| `self-hosted/penpot` | unset | no | no | rw | db: Postgres, Redis, several components |
| `self-hosted/slektly` | nonroot 101 | yes | ALL | ro | -: hardened |
| `self-hosted/tandoor` | nonroot 1000 | no | ALL | ro | db: Postgres |
| `self-hosted/turvis` | nonroot 1000 | yes | ALL | ro | -: hardened |
| `self-hosted/turvis/garage` | nonroot 1000 | yes | ALL | ro | done earlier (hardened); S3 store, state PVC |
| `self-hosted/turvis/keycloak` | nonroot 1000 | yes | ALL | ro | done earlier (hardened); runAsGroup 0 as Keycloak's image expects |
| `self-hosted/turvis/photos-backup` | nonroot 1000 | yes | ALL | ro | done earlier (hardened); rclone CronJob, no state |
| `self-hosted/umami` | nonroot 1001 | no | ALL | rw | db: Postgres init container; seccomp only left |
| `self-hosted/vikunja` | nonroot 1000 | no | ALL | rw | db: state; seccomp only left |
| `self-hosted/watchstate` | nonroot 1000 | no | no | rw | media: Plex/Jellyfin sync state |

## Audited upstream charts (23)

These set their context through the chart's own values, which the script cannot read, so there is no context
column: check the chart's rendered output (`flux-local build helmrelease`) before adding values. None was
changed here.

| App | Chart | Note |
| --- | --- | --- |
| `cert-manager/cert-manager` | cert-manager | Controller; the chart ships its own pod context. |
| `external-secrets/external-secrets` | external-secrets | Controller; same. |
| `kube-system/metrics-server` | metrics-server | Controller; same. |
| `kube-system/reloader` | reloader | Controller; same. |
| `kube-system/snapshot-controller` | snapshot-controller | Controller; same. |
| `kube-system/gateway-api-crds` | gateway-api-crds | CRDs only, no pod. |
| `observability/keda` | keda | Controller; same. |
| `volsync-system/volsync` | volsync | Controller; same. |
| `flux-system/flux-operator` | flux-operator | Controller; same. |
| `flux-system/flux-instance` | flux-instance | Renders a FluxInstance, not a workload. |
| `kube-system/cilium` | cilium | Privileged and hostPath by design (CNI). Not a candidate. |
| `kube-system/coredns` | coredns | Cluster DNS on the node; left alone. |
| `openebs-system/openebs` | openebs | Storage, privileged or hostPath by design. Not a candidate. |
| `node-exporter/node-exporter` | node-exporter | Host metrics, hostPath and host network by design. Not a candidate. |
| `database/cnpg` | cnpg | Operator; databases are out of scope here. |
| `observability/loki` | loki | Stateful; needs per-chart values and a volume ownership check (`fsGroup`) first. |
| `observability/kube-prometheus-stack` | kube-prometheus-stack | Stateful; same. |
| `observability/grafana` | grafana | Stateful; same. |
| `security/authentik` | authentik | Stateful, Postgres; same. |
| `self-hosted/forgejo` | forgejo | Stateful; same. |
| `self-hosted/immich/immich` | immich | Upstream chart; its values show no pod context (unset, no seccomp). Stateful: photo and machine-learning cache PVCs. |
| `network/cloudflare-dns` | cloudflare-dns | Candidate for a later batch once the chart's values are read. |
| `network/pihole-external-dns` | pihole-external-dns | Same. |

## Next batch

`seccompProfile: RuntimeDefault` alone is the cheapest next step for every row above marked `-` or
`seccomp only left`. Do them a few at a time, in the order of the least state first.
