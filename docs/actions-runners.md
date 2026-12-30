# Self-hosted GitHub Actions runners

The `actions-runners` namespace runs [Actions Runner Controller](https://github.com/actions/actions-runner-controller)
(ARC, `gha-runner-scale-set-controller`). Each job gets an ephemeral runner pod that ARC removes
when the job ends. Each scale set keeps a listener even when `minRunners: 0`.

| Workflow `runs-on` | Maximum runners per set |
| --- | --- |
| `k3s-runner` and `k3s-runner-2` (slots 1 and 2) | 1 each |
| `k3s-runner-docker` (slot 2 Docker set, label kept) | 1 |
| `k3s-runner-<id>` (slots 3, 9–24) | 1 each |
| `k3s-runner-4`, `k3s-runner-5` | 4 each |
| `k3s-runner-8` | 3 |
| `k3s-runner-<id>-docker` (slots 3, 12, 13, 14, 18) | 1 each |
| `k3s-runner-9-docker` | 4 |
| `k3s-runner-4-docker`, `k3s-runner-5-docker` | 4 each |
| `k3s-runner-8-docker` | 3 |
| Organization slug in lowercase (Docker only) | 1 |

Caps are 1 except slots 4, 5 and 8 (raised after etcd WAL fsync p99 stayed near 10 ms over 10 minutes with node
CPU at 13–17% (128 CPUs) and the builders XFS disk at 440Gi free) and the Docker set of slot 9. etcd shares the system disk with other node
data, so job checkouts and Docker data use [separate storage](#runner-storage). Keep other sets at one job
until a loaded test shows that etcd latency holds. Roll back by reverting the cap commit if p99 exceeds 100 ms
for 15 minutes. New inputs still default to two runners per set. Set `maxRunners` explicitly.

The Docker set of slot 9 was raised to 4 on Tue 29 Dec 2026 because its repository's jobs queued for hours with node CPU at 7%. Its loaded test is in the PR's After merge list.

### Raising caps

Raise one cap at a time, in Git. The 17 Dec 2026 raise of slots 4, 5 and 8 together was a one-off waiver by Tor. The loaded test below is its post-merge check. Run a loaded test with the new cap first. The etcd WAL fsync p99 must stay
under 100 ms for 15 minutes while the jobs run, and none of the `BuildersDisk*` alerts may fire. Also check
the `ScratchPoolSpace*` alerts, host load, free space and [node capacity](#limits-and-isolation). Jobs queue
below the cap until then.

Slots 6 and 7 are deliberately unused. Their URL keys duplicate slots 1 and 2
respectively. Keep both marked entries and CI placeholders, and use the original
workflow labels for those repositories.

## Layout

| Folder | Holds |
| --- | --- |
| `kubernetes/apps/actions-runners/platform/` | PriorityClass `runners-low`, ResourceQuota, LimitRange, network policies, the ExternalSecret `gha-runner-app` |
| `kubernetes/apps/actions-runners/controller/` | the ARC controller HelmRelease |
| `kubernetes/apps/actions-runners/scale-sets/` | ResourceSet for ordinary sets, optional Docker sets and the organization set |
| `kubernetes/apps/actions-runners-docker/` | Docker platform and two separate App credentials |

## Scratch pool

The dedicated ZFS pool for builder and runner scratch is `zfspv-scratch`, mirrored across two disks.
Use `openebs-zfs-16k-scratch` or `openebs-zfs-128k-scratch` for rebuildable workspace and cache PVCs.
Both classes reclaim their datasets on claim deletion. Application and CNPG data belong on the data
pool. Workload migration to the scratch classes is a separate rollout from creating the StorageClasses.

Check `zpool status zfspv-scratch` on the node with the ZFS tools and use `zpool list zfspv-scratch`
for raw pool size. Use `zfs list -p -o name,used,available zfspv-scratch` for the used and available
bytes reported by OpenEBS and used by the alerts. ZFS available space accounts for the slop reserve.
`ScratchPoolSpaceHigh` warns below 30% free and `ScratchPoolSpaceCritical` fires below 10% free, each
after 15 minutes. The metrics come from OpenEBS `ZFSNode` pool usage and free space exported by
kube-state-metrics. Check for leftover runner claims and datasets when space is low.
`ScratchPoolMetricsMissing` warns when either scratch pool capacity metric (free or used bytes) has been absent for 15 minutes.
Check pool import and health, OpenEBS discovery and kube-state-metrics access and configuration.

Scratch is rebuildable. To roll back the pool, drain runner jobs and builder Jobs, revert the workload
storage changes, delete the disposable scratch claims and wait for their PVs to be reclaimed. Check
that the pool contains only disposable data before destroying and recreating it. The `zpool create`
command with its properties, how to find the mirror members (`zpool status` in a Talos node debug pod, as
for `zfspv-pool` below) and how to confirm OpenEBS sees the pool again
(`kubectl get zfsnode -n openebs-system -o yaml`) are in [Builder scratch pool](builders.md#scratch-pool).

## Runner storage

Ordinary ARC runners mount a 9Gi filesystem at `/home/runner/_work`, including the default tool cache.
Kubernetes creates one PVC per runner pod using `openebs-zfs-16k`. Its ZFS dataset has a 16 KiB record size.

Each Docker runner gets a 19Gi generic ephemeral claim (`<pod>-work`) on `openebs-zfs-xfs-16k`.
OpenEBS creates a ZFS block volume with a 16 KiB `volblocksize` and formats it as XFS, preserving the
filesystem used by rootless Docker's overlayfs snapshotter and supporting the pod's idmapped mounts.
The 16 KiB record size applies to the ordinary runner dataset. Both classes use `zfspv-pool` and reclaim
policy `Delete`. ARC removes the pod when the job ends, Kubernetes deletes the owned PVC, and OpenEBS
reclaims the volume.

Within its claim, each Docker pod shares the `work` subdirectory between the runner and daemon at
`/home/runner/_work`. Only the daemon mounts the `docker` subdirectory at `/home/rootless/.local/share/docker`.
The `prepare-disk` init container assigns ownership inside the pod's user namespace and prepares the
emptyDir for `copy-externals`. The runner has supplemental GID 1000 for the socket. Both directories share
the 19Gi capacity, so a job that fills the volume must reduce its checkout or image/build cache usage.

Budget up to 688Gi of scratch space at the current caps (30 ordinary pods × 9Gi = 270Gi, plus 22 Docker pods ×
19Gi = 418Gi). The Docker namespace quota allows 25 ephemeral claims (475Gi) for pods and lingering claims,
plus the retained 20Gi local claim (26 PVCs and 495Gi total requested storage). With 25 Docker claims and
30 ordinary claims, the pool needs up to 745Gi for runner scratch alone. The previously recorded pool free
space was roughly 740Gi, so a full set of lingering claims alongside every ordinary pod does not fit: confirm
**current usable space** before the rollout and expect Docker claims to stay Pending when the pool is full.
Ordinary runner datasets are thin-provisioned. `openebs-zfs-xfs-16k` sets
`thinprovision: "no"`: each Docker ZVOL reserves its full 19Gi when created (up to 475Gi for 25 claims), so a
full pool refuses new Docker claims (the pod stays Pending) instead of failing database writes. Confirm
**current usable space** and app volume growth before rollout or any cap raise. Include outstanding claims
until their volumes are reclaimed.

The alert thresholds are percentages of pool size, so the larger Docker reservation (up to 475Gi) needs no threshold change; it only moves the pool nearer to them.

The alerts `DataPoolSpaceHigh` (under 30% free), `DataPoolSpaceCritical` (under 10% free), each after
15 minutes, and `DataPoolMetricsMissing` cover `zfspv-pool`. They use the same OpenEBS `ZFSNode` metrics as the
scratch pool alerts, and reserved ZVOL space counts as used. When one fires, check for leftover runner claims
(`kubectl get pvc -n actions-runners-docker`) and drain Docker runner jobs. A refused claim also shows as a
`ProvisioningFailed` event on the PVC.

**Reboot risk.** These ZVOLs are the first on the node. Talos stops `cri`, and with it the zfs extension's
dependency chain, before it unmounts pod mounts, so `zpool export -a` runs while a running Docker job still
holds its XFS-on-ZVOL mount. Upstream reports (siderolabs/extensions#1174, #1270) describe that wedging
shutdown until power is cut. Every graceful reboot runs that sequence: `task talos:upgrade-node`, a
`task talos:apply-node` that needs a reboot (`MODE=auto` is the default), `talosctl reboot`, `shutdown`,
`reset` and `rollback`, and a power-button (ACPI) shutdown. Fence them all with
[Before any node reboot](#before-any-node-reboot).

Not affected: a kernel panic (`kernel.panic=10` in `talos/patches/global/machine-kernel-watchdog.yaml`
reboots from the kernel) and an iLO ASR reset (a hardware reset). Neither runs the Talos shutdown
sequence or `zpool export`, so neither can hit this hang. What stays uncovered is a graceful reboot started
without the fence. The upstream-confirmed mitigation, `ZFS_EXPORT_TIMEOUT=0` (siderolabs/extensions#1270
comments), was declined: by decision there is no Talos change in this rollout, so the fence below is the
only guard.

### Before any node reboot

Run this before every graceful reboot or shutdown of the node, and again before a Talos rollback.
It works while the Flux Git source is suspended, because it acts on the cluster, not on Git.

```sh
# 1. Stop Flux from re-creating or re-scaling the Docker scale sets.
kubectl -n flux-system annotate resourceset actions-runner-sets fluxcd.controlplane.io/reconcile=disabled --overwrite
kubectl get helmreleases -A -o json \
  | jq -r '.items[] | select(.spec.targetNamespace=="actions-runners-docker") | "\(.metadata.namespace) \(.metadata.name)"' \
  | while read -r ns name; do flux suspend helmrelease "$name" -n "$ns"; done
# 2. Stop ARC from starting Docker pods.
kubectl -n actions-runners-docker get autoscalingrunnerset -o name \
  | xargs -I{} kubectl -n actions-runners-docker patch {} --type merge -p '{"spec":{"maxRunners":0}}'
# 3. Wait until both commands list nothing, then reboot at once.
kubectl get pods -n actions-runners-docker
kubectl get pvc -A | grep openebs-zfs-xfs-16k
```

Running jobs finish; new jobs wait queued. Repeat step 3 right before the reboot command: the check is only
true at the moment it runs. After the node is back, undo the pause: `flux resume helmrelease` for each
release suspended above (it restores `maxRunners` from the values; add `flux reconcile helmrelease <name> -n <ns> --force`
if a set still shows 0), then remove the annotation from the ResourceSet with
`kubectl -n flux-system annotate resourceset actions-runner-sets fluxcd.controlplane.io/reconcile-`.
Not yet probed on the live cluster: run it once on an idle set in a quiet window and note the result here.

PVC writes are outside ephemeral-storage limits and quota. Container writable layers, logs, and the Docker
socket and externals emptyDirs still use the system disk. A Docker job retains 6Gi ephemeral-storage requests
and 19Gi limits for these paths, excluding init containers which fit inside that budget. The existing quota
of 264Gi requested and 836Gi limited covers the current caps and the legacy cleanup job.

The previous Docker scratch claim `arc-docker-work` and its static `builders-local` PV remain on the existing
XFS runners directory, available to finish old jobs and for rollback. The `runners-disk-cleanup` CronJob still
cleans only that claim's old pod directories every 30 minutes using their `.alive` heartbeat. New pods have no
heartbeat sidecar and their PVCs are outside the cleanup job's mount. The builders conductor's separate
[builders-work claim](builders.md#dedicated-work-disk) continues using the dedicated disk. The alerts
`BuildersDiskSpaceHigh`, `BuildersDiskInodesHigh`, `BuildersDiskSpaceCritical` and `BuildersDiskInodesCritical`
cover the builders disk. When one fires, check the cleanup job's last run and any old runner directories and
check live builder disk usage.

### Storage rollout and rollback

1. Before rollout, confirm the OpenEBS ZFS CSI driver is Ready, the pool has enough usable space for the
   budget above and app growth, and record the 30-minute baseline in steps 4 and 5. Check that the retained
   local claim is Bound and the old runners directory is on the dedicated XFS mount for rollback.
   Identify the device behind the system disk's EPHEMERAL (`/var`) partition using `talosctl get mountstatus`
   or `findmnt /host/var` in a node debug pod. Use that device as `<install-disk>` in the queries.
   Schedule the change when runner jobs have drained so ARC can replace its runner templates between jobs.
2. After reconciliation, verify that `openebs-zfs-xfs-16k` is present. Run a plain job and verify its claim binds
   to `openebs-zfs-16k`, `/home/runner/_work` is writable, and its claim disappears after the pod is removed.
3. Run a Docker job and check its `<pod>-work` PVC is Bound to `openebs-zfs-xfs-16k` with a pod owner reference.
   Verify both scratch mounts are XFS on that claim, and `docker info` reports the overlayfs snapshotter.
   Perform a cold pull, a bind-mounted write and cleanup as UID 1001, an Actions `container:` job, and a
   representative Docker suite from slot 5 within the 19Gi capacity. Check that the claim, PV and ZVOL are
   reclaimed after the job and that the legacy cleanup CronJob still succeeds against its old claim.
4. Compare equivalent CI load before and after for 30 minutes. Scope
   `rate(node_disk_written_bytes_total{device="<install-disk>"}[5m]) / 1e6` to the cluster node's single node-exporter
   target. Check `histogram_quantile(0.99, sum by (le) (rate(etcd_disk_wal_fsync_duration_seconds_bucket[5m])))`
   against the 100 ms ceiling. Moving the historical Docker scratch workload off the system disk was expected to
   divert roughly 8 MB/s under that load. The prior XFS move already diverted those paths. Under comparable load
   from the current configuration, expect similar system-disk writes with the scratch writes moving from the
   builders disk to the ZFS pool. Investigate residual system-disk activity separately.
5. `zfspv-pool` also holds app and CNPG volumes. List its member devices with `zpool status zfspv-pool` on the
   node (Talos: a debug pod with the ZFS tools), and compare the average write latency per member device,
   `rate(node_disk_write_time_seconds_total{device="<member>"}[5m]) / rate(node_disk_writes_completed_total{device="<member>"}[5m])`,
   and node IO pressure, `rate(node_pressure_io_stalled_seconds_total[5m])`, on the node's node-exporter target.
   Roll back if, under CI load, member write latency stays above twice its baseline and above 20 ms for
   15 minutes, IO stall exceeds 0.20 for 15 minutes, or a CNPG cluster reports new replication or backup lag.
   Also roll back if provisioning, rootless Docker startup or job storage fails, or etcd WAL fsync p99 exceeds
   100 ms for 15 minutes under load.

To roll back, drain Docker jobs and revert the storage commit in Git. New Docker pods mount the retained
`arc-docker-work` claim with the prior pod subdirectories and heartbeat cleanup. Existing ephemeral claims
are reclaimed with their pods. Keep the retained local claim and cleanup job until the rollout is accepted.

The [Docker Hub mirror](registry-cache.md#storage) also keeps its cache on this disk, in
`/var/mnt/builders/dockerhub-mirror`. The cleanup job does not touch it; its entries expire after 72 hours. Check
its size too when a builders disk alert fires.

## Runner image: what is in it, how to add a tool

All sets run the same [image](../images/actions-runner/Dockerfile) as UID 1001.
The stock runner provides Git and the Docker CLI. The image includes `zip`, `unzip`,
`gh`, `jq`, `rsync`, `curl`, `wget`, `xmllint` (libxml2-utils), ShellCheck, SQLite,
the MySQL and PostgreSQL clients, Python 3 with pip and venv, and Make.
The Docker CLI includes Buildx and the pinned Compose v2 plugin (`docker compose`).
Keep PHP, Composer and Node versions in workflow setup steps. Jobs cannot install
system packages with sudo.

1. Add the package to the existing apt install list and its executable to the
   [workflow smoke test](../.github/workflows/build-actions-runner.yaml). Keep
   the final `USER runner`. Renovate tracks the base in `FROM`. The build checks
   the GitHub CLI keyring checksum and installs the current signed stable package.
2. Open a PR. The workflow builds and checks the image as the runner user.
   A Dockerfile change on `main` publishes the tested build to GHCR. The
   `df-` tag is the SHA-256 of the Dockerfile, so a squash merge keeps the tag.
3. After publication, copy the tag from the build summary into the `&runnerImage`
   anchor in the [Docker pod spec source](../kubernetes/apps/actions-runners/scale-sets/docker-source/helmrelease.yaml)
   in a rollout PR. The runner and its init container share that pin. Kustomize
   also copies it to every ordinary set. To roll back, restore the previous pin.

For first use, set `RUNNERS_GHCR_OWNER` to the lowercase package owner in
`cluster-secrets` before merge. Keep the package private. Both runner platforms
create a namespace-local `ghcr-pull` through the
[shared ExternalSecret](../kubernetes/apps/tools/platform/app/externalsecret-ghcr-pull.yaml).
Grant its read-only identity package access. Check that the secret is Ready in
both namespaces and the tag is published before starting jobs. If Flux reconciles
the initial pin before publication, pods may report `ImagePullBackOff` until
Kubernetes retries. Verify with `zip --version`, `unzip -v` and `gh --version`
on an ordinary runner and a Docker runner.

## Add a repository

1. Choose an unused numeric slot. Slots 25 and above need new keys first. Check listener capacity first. Keep the mapping private. Tor installs the
   runner GitHub App on the repository or grants it access to all repositories under that installation.
   Only enable trusted private workflows; for a public repository follow [Public repository slot](#public-repository-slot). Require approval for fork PRs.
2. Tor adds the repository URL as `RUNNERS_REPO_<id>_URL` in the cluster secret store item.
   Before enabling the input, confirm the key has synced. For slot 25, this prints only a boolean.

   ```sh
   kubectl -n flux-system get secret cluster-secrets -o json | jq -e '.data | has("RUNNERS_REPO_25_URL")'
   ```

3. Add **one line** under `spec.inputs` in
   [resourceset.yaml](../kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml).
   Keep slots 1 and 2 and the organization input intact. Never repeat a slot.

   ```yaml
   - { id: 25 }
   ```

   For a new pair of plain and Docker sets, budget two listeners and follow
   [Add Docker to a repository](#add-docker-to-a-repository).
4. After reconciliation, [verify](#verify) the listener and run a small workflow with
   `runs-on: k3s-runner-25`. Docker jobs use `runs-on: k3s-runner-25-docker`.
   To retire a slot, move workflows off both labels, wait for jobs to finish, then remove
   the input and confirm its releases are gone before removing the store key.

Flux substitutes variables before the operator expands the ResourceSet. For slots 3 and
above the generated OCIRepository and HelmRelease live in `flux-system`, where `valuesFrom` reads just the
corresponding `cluster-secrets` key into `githubConfigUrl`. A missing key fails that release.
Helm installs the chart into the appropriate runner namespace, where the App Secret lives.
An input with `disabled: true` generates no objects. Do not use it to pause a set, since
the operator prunes objects that disappear from its output.

The [key list](../scripts/cluster-secrets.keys) reserves slots 3–24 for `valuesFrom`
and [both CI fixtures](../.github/workflows/flux-local.yaml) have placeholders.
To extend the range, update the key list and both fixtures.

All 33 listener slots are in use. There are 22 plain sets, nine paired Docker sets,
the slot 2 Docker set (label `k3s-runner-docker`) and the organization set. A set with `maxRunners: 0`
still has a listener. Before adding a set, check the [ordinary namespace quota](#limits-and-isolation)
and update the [CI listener budget](../scripts/check-cluster-secret-keys.py) and its
[boundary test](../scripts/tests/test_ci_checks.py) together.
See [cluster secret keys](cluster-secret-keys.md).

## Public repository slot

Slot 18 serves a public repository, which has a higher risk than the private slots because anyone can open a pull request.
It has both labels: `k3s-runner-18` and `k3s-runner-18-docker`. Its URL comes from `RUNNERS_REPO_18_URL`, like every
slot above 2.

- The `runs-on` expression below only routes trusted runs. It does not stop a fork: a `pull_request` run from a fork
  uses the fork's own copy of the workflow, so a fork can name `k3s-runner-18-docker` directly. The cluster does not
  enforce the rule either.
  `runs-on: ${{ (github.event_name == 'push' || github.event.pull_request.head.repo.full_name == github.repository) && (vars.CI_RUNNER || 'k3s-runner-18') || 'ubuntu-latest' }}`
- Approval is the gate. In the repository, set Settings > Actions > "Fork pull request workflows from outside
  collaborators" to require approval for all outside contributors. Before approving, read every change under
  `.github/` in the fork PR, and never approve one that touches `runs-on`.
- Never use `pull_request_target` with a checkout of PR code.
- The `vars.CI_RUNNER` part lets a repository variable switch the jobs back to a hosted runner. The timer that sets that variable as a fallback is a separate task and
  is not part of this repository.

## Add Docker to a repository

For a trusted repository in slot 3 or above, budget one additional listener and
check the [Docker quota and TUN capacity](#docker-scale-set). Edit the existing
input in [resourceset.yaml](../kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml).
For example, add `docker: true` to slot 10 and keep `maxRunners: 1`. Both sets reuse
the same URL key. Keep plain jobs on `k3s-runner-10` and route jobs that need a
daemon to `k3s-runner-10-docker` after [verification](#verify).

`maxRunners` applies independently to each label. Use `dockerMaxRunners` only
when the Docker label needs a different cap (the repository inputs set it to 1 explicitly). To drain both
labels, set `maxRunners: 0` and remove any Docker override. Leave slots 1 and 2 unchanged.
Slot 2's Docker set is generated from the same input as its plain set and keeps the label `k3s-runner-docker`.

## Ownership of slots 1 and 2

The `actions-runner-sets` ResourceSet in `flux-system` owns both OCIRepositories
and HelmReleases in `actions-runners`. It also owns slot 2's Docker release
`k3s-runner-docker`: its HelmRelease and Helm storage are in `actions-runners`,
and it installs into `actions-runners-docker`. Removing `docker: true` from slot 2
uninstalls it. That release was recreated, not handed over: the old standalone release kept its Helm
storage in `flux-system` and the new one stores in `actions-runners`, so the
identity-preserving handover below could not apply. Both use the release name and target
namespace `k3s-runner-docker` / `actions-runners-docker`, so the new release can adopt the
old objects, and pruning the old HelmRelease then uninstalls them. Recreating kills any job
running on `k3s-runner-docker` and leaves the label without a runner until the new release
is reinstalled. Merge only when no job runs on that label, and after the old HelmRelease is
gone run `flux reconcile hr -n actions-runners k3s-runner-docker --force`. Keep the original release names
(`k3s-runner` and `k3s-runner-2`), chart references, inline URL variables and
Helm storage namespace. Removing or disabling an input can uninstall its release.
Before transferring ownership again, suspend ResourceSet reconciliation and
arrange for the current owner to orphan the objects. Verify that the new owner
adopted them with unchanged UIDs before retiring the old owner.

## Limits and isolation

- Baseline Pod Security is enforced on the namespace. Runner pods drop all capabilities, forbid privilege escalation, run as
  a fixed non-root user and get no Kubernetes API token (`automountServiceAccountToken: false`).
- No Docker socket and no Docker-in-Docker. Use the separate Docker label for trusted jobs that
  need a daemon. `sudo` and `apt-get` do not work either (no privilege escalation).
- `runners-low` has a negative value and does not preempt: runners wait behind normal workloads and may be evicted first.
- The [ordinary quota](../kubernetes/apps/actions-runners/platform/app/limits.yaml) covers
  60 jobs, 33 listeners and one controller plus 10% rounded up. It allows 104 pods.
  Requests can total 33385m CPU, 68Gi memory and 142Gi ephemeral storage.
  Limits can total 202 CPU, 465Gi memory and 632Gi ephemeral storage. Each ordinary runner
  requests 500m CPU, 1Gi memory and 2Gi ephemeral storage, with limits of 3 CPU, 7Gi and 9Gi.
- The controller requests 20m CPU and 128Mi memory, with limits of 200m and 512Mi. Each listener
  requests 10m CPU and 32Mi memory, with limits of 100m and 64Mi. Docker listeners count against
  this quota. The LimitRange adds a 256Mi ephemeral request and 1Gi limit to each listener
  and the controller. Docker job pods have a separate quota.
- At the earlier caps of 4 and 6 (now an upper bound), plain jobs request 120Gi of ephemeral storage, Docker jobs 240Gi
  and the controller and listeners 8.5Gi. Compare the 368.5Gi total plus other
  workloads' requests with node allocatable storage. Check actual free space
  separately. A burst of image pulls and builds can trigger disk pressure even
  when the scheduler accepts the requests.
- Egress of runner pods (label `app.kubernetes.io/component: runner`) is denied except DNS and HTTPS to the names in
  `platform/app/network.yaml`: GitHub, GitHub's content, the Actions service host (a separate variable: Cilium's `*` does not cross dots, so the content rule does not cover it) and Actions blob storage, GHCR, npm, PyPI, Packagist, Docker Hub, Quay, Node, mise and Sigstore for artifact attestations.
  The names come from `RUNNERS_*` Flux variables in `cluster-secrets`. Cilium learns addresses from DNS, so this is a
  strong filter, not a complete exfiltration boundary. A job that fails to reach a host needs that host added to the
  list: add a variable, never a literal name.
- Pods use `ndots: 1`, so lookups of external names do not walk the cluster search domains first.
- Private repositories only, except slot 18 (see [Public repository slot](#public-repository-slot)). In each repository set Settings > Actions > "Fork pull request workflows" to require approval,
  and never use `pull_request_target` with a checkout of PR code.

### Docker scale set

> The quota and the job counts in this section were sized for the earlier caps of 4 and 6 runners per set.
> At the current caps (22 Docker pods at most) they are an upper bound, not the current load.

All eleven Docker sets (slots 2, 3, 4, 5, 8, 9, 12, 13, 14, 18 and the organization set) share `actions-runners-docker`. Slots 4, 5 and 9 run up to 4 Docker pods and slot 8 up to 3, the rest 1, so at most 22 Docker pods fit the 44-pod quota and the 45 TUN slots with room to spare. The figures below are the earlier upper bound, sized before slot 18 existed; recompute the quota and the TUN slots before raising any cap. The 38 repository pods
and two organization pods fit the [44-pod quota](../kubernetes/apps/actions-runners-docker/platform/app/quota.yaml)
with 10% headroom rounded up. Each pair below gives requests / limits for the runner and daemon combined.

| Scope | CPU | Memory | Ephemeral storage |
| --- | --- | --- | --- |
| Repository pod except slot 5 (32 jobs) | 0.6 / 5 | 2Gi / 13Gi | 6Gi / 19Gi |
| Slot 5 pod (6 jobs) | 0.6 / 9 | 2Gi / 19Gi | 6Gi / 19Gi |
| Organization pod | 0.6 / 5 | 4Gi / 22Gi | 6Gi / 19Gi |
| All 40 jobs | 24 / 224 | 84Gi / 574Gi | 240Gi / 760Gi |
| Namespace quota | 26.4 / 247 | 93Gi / 632Gi | 264Gi / 836Gi |

The daemon and its child containers share limits of 2 CPU and 6Gi by default.
Only `k3s-runner-5-docker` uses `dindCpuLimit: "6"` and `dindMemoryLimit: 12Gi`
to reduce throttling during database and web tests. Either override can be set
on a `docker: true` input using quoted whole CPUs or whole Gi of memory.
Removing an override restores the [pod spec source](../kubernetes/apps/actions-runners/scale-sets/docker-source/helmrelease.yaml)
default. Daemon requests stay at 100m CPU and 1Gi. Check PVC count, requested storage and ZFS pool headroom
(see [runner storage](#runner-storage)) before raising caps. Recalculate the quota with
10% headroom whenever a limit changes.

Each daemon also needs one TUN slot. The [device plugin](../kubernetes/apps/kube-system/generic-device-plugin/app/helmrelease.yaml)
advertises 45 shared slots, allowing 44 Docker pods alongside one other consumer.
Check node availability before increasing concurrency. If node CPU exceeds 50%,
review the quotas in a follow-up PR.

A namespace-wide NetworkPolicy denies ingress and egress by default. The
[Docker runner policy](../kubernetes/apps/actions-runners-docker/platform/app/network.yaml)
allows the same DNS and HTTPS destinations as ordinary runners, plus the registry
CDN and these Docker-only destinations on TCP port 443. Port 80 is limited to package repositories.

| Variable | Allowed destinations |
| --- | --- |
| `RUNNERS_MCR_DOMAIN` | Microsoft Container Registry for Playwright images and its blob hosts under `*.data.${RUNNERS_MCR_DOMAIN}` |
| `RUNNERS_WORDPRESS_DOMAIN` | WordPress and `*.${RUNNERS_WORDPRESS_DOMAIN}` for API, source and package downloads |
| `RUNNERS_GOOGLE_FONTS_DOMAIN` | Google Fonts stylesheet host only |
| `RUNNERS_GOOGLE_FONTS_CDN_DOMAIN` | Google Fonts file host only |
| `RUNNERS_PLAYWRIGHT_DOMAIN`, `RUNNERS_PLAYWRIGHT_CDN_DOMAIN` | Playwright and its direct subdomains for browser downloads. Only the exact Playwright CDN host is allowed. |
| `RUNNERS_COMPOSER_DOMAIN`, `RUNNERS_COMPOSER_SIG_DOMAIN` | Dockerfile builds can download the Composer installer and its signature from these two exact hosts only. |
| `RUNNERS_ALPINE_DOMAIN`, `RUNNERS_DEBIAN_DOMAIN` | Alpine and Debian mirrors and their direct subdomains also allow port 80 because APK and APT can fetch signed package indexes over HTTP and verify their signatures. |

The runner base image's archive and security repositories also allow HTTP and HTTPS.
Add new destinations to the policy, key list and both CI fixtures. Confirm the keys are live before merge.

The [rootless daemon image](../images/actions-runner-dind/Dockerfile) adds
`passt` to the pinned Docker base. Large MCR layers reset mid-pull with
`slirp4netns`, so RootlessKit uses `pasta` with MTU 65520. The Docker
entrypoint hardcodes `builtin` and ignores `DOCKERD_ROOTLESS_ROOTLESSKIT_PORT_DRIVER`.
Its trailing `DOCKERD_ROOTLESS_ROOTLESSKIT_FLAGS` selects the compatible
`implicit` driver for published service ports.

The [image workflow](../.github/workflows/build-actions-runner.yaml) publishes
daemon builds to the same private package under `dind-df-<Dockerfile SHA-256>`.
For upgrades, wait for publication on `main`, then update the `dind` tag in
the pod spec source. Smoke-test a cold Playwright pull and a published
service port from the runner. To revert to the stock image, restore the
stock pin and remove all three RootlessKit overrides together.

For a workflow with `container:`, the daemon resolves bind sources in its
own filesystem. Both containers mount `/home/runner/_work` (including the
default `_tool` cache) and `/home/runner/externals` at identical paths.
`copy-externals` seeds the latter from the runner image before both mount
it read-only. If checkout fails before its first step, check the init
container logs and verify that `/__e/node24/bin/node` runs in the job
container. Until verified, use explicit `docker run` with the working
directory mounted from `_work`.

When a Compose service writes to the checkout, run it as the runner. For
example, with a `tools` service that mounts the checkout as its working directory,
run `docker compose run --build --rm --user "$(id -u):$(id -g)" tools composer install`.
The rootless daemon maps UID and GID 1001 to the same IDs in the pod. Docker pods
set no `fsGroup`: `prepare-disk` creates each pod's `work` directory as
1001:1001 without the setgid bit, so files the runner or a container running as
1001 creates belong to 1001:1001. Remove any workaround that runs as UID 1000
once the new pods are in use.

Container root (including `--user 0`) writes as pod UID and GID 1000. The runner
has supplemental group 1000, so it can remove such files only where the
directory is group-writable. With the default umask, a populated `vendor/`
created by container root has mode `755` and the runner cannot clean it out.
If a tool requires root, set `umask 002` inside that container before it
creates directories, so they are group-writable (`775`) for group 1000, or
`chown -R 1001:1001` the output as the last step in that container. See
[checking bind mounts](runbooks/runner-cache.md#check-bind-mount-ownership).

The Docker socket is pod-local and both scratch mounts use subdirectories of the
[per-pod Docker work claim](#runner-storage). The runner gets no service-account token. ARC needs the App
credential Secret in the namespace and creates a short-lived registration Secret per runner; no
other Secrets are supplied to the job containers. The existing controller and its listener run in
`actions-runners`. The nested mapping covers IDs 0–65534, including the unprivileged account used by package tools.

**Node escape risk:** the daemon sidecar uses an unmasked proc mount and unconfined seccomp and AppArmor profiles, plus one TUN device. A malicious job controls that
Docker daemon and could attempt to exploit the kernel or runtime, potentially reaching the node and
other workloads. `hostUsers: false` maps pod IDs to unprivileged host IDs, reducing the impact of
container root and capabilities on the host, but is not a security boundary against kernel flaws.
Use only trusted workflows and repositories. Do not add host mounts, host namespaces, or a service
account token. The pod's aggregate resource limits bound the rootless daemon and its children;
rootless Docker does not provide per-container cgroup limits here.

A live smoke on the current node admitted baseline but the default seccomp profile blocked
RootlessKit with `operation not permitted`. A non-privileged daemon with an unmasked proc mount,
unconfined profiles and a TUN device succeeded under privileged namespace enforcement. The
subordinate ID ranges fit within the 65,536 IDs mapped into the pod. Baseline rejects the
unconfined profiles; a future node-local seccomp profile may allow a lower enforcement level.

The rootless daemon uses the [Distribution mirror](registry-cache.md#docker-runners)
on TCP 5000 for public Hub pulls and the [runner cache](runbooks/runner-cache.md#daemon-wiring)
on TCP 5001 for public MCR pulls. Both fall back to their origins. Keep private pulls direct.

### Organization Docker jobs

The `org` input derives the workflow label from the last path component of
`RUNNERS_BR_ORG_URL`, lowercased. It creates only a Docker set. Install the
organization App with Self-hosted runners read/write and Metadata read.
Restrict the runner group to trusted private repositories before registration.
The Docker platform syncs `gha-runner-app-br` from `RUNNERS_APP_BR_SECRET_ITEM`
with the same three fields as the repository App. Verify both ExternalSecrets
are Ready before routing work. Do not give jobs the App credentials.

The 8Gi LimitRange applies only to ordinary pods. The Docker namespace has no
LimitRange. Each organization job requests 3Gi for the runner and 1Gi for the
daemon. Limits are 16Gi and 6Gi respectively. MySQL and other workflow
`services` share the daemon budget. For a job running directly on the runner,
publish the service port and use the assigned host port. Smoke-test readiness,
a query and cleanup, then measure both containers during two concurrent jobs.

The current image provides the runner and Docker client. A pinned, privately
published runner image with PHP 8.x, the required extensions, Composer and
Node 22 is a follow-up. Keep suites requiring these tools on their current
runners until the image is built and tested. Jobs cannot install system packages.

### Post-merge and smoke test

1. Confirm the Docker CDN and APT variables reached the cluster Secret. Add missing endpoints
   using [cluster secret keys](cluster-secret-keys.md).
2. Check Flux reconciliation, the Docker namespace, quota, policies, ExternalSecret and HelmRelease.
   Verify the runner has `hostUsers: false`, no service-account token and no hostPath.
3. Run a temporary workflow using the repository's Docker label with
   `docker info` and `docker run --rm hello-world`, then run its Docker-based tests. In parallel,
   inspect the running pod with `kubectl -n actions-runners-docker exec <pod> -c runner -- cat
   /proc/self/uid_map`: the host offset must be nonzero and the range 65536. Confirm the token
   path is absent. Check a disallowed egress destination is blocked.
4. For a PSA re-check, try an otherwise identical disposable pod in a baseline-enforced test
   namespace and confirm Docker starts, not just that the pod is admitted. If it fails, record the
   failure, then repeat under privileged namespace enforcement. Clean up the test pod and namespace. Only
   lower the production label after the baseline Docker run works on the node.


## Playwright image follow-up

Use an `ubuntu-24.04` base. Install browser system dependencies and matching Playwright
browser revisions at image build time in a path readable by the runner. Jobs cannot
use `sudo` or install packages with `apt`. Rebuild when the pinned browser revisions change.

If a job must download browsers, review these HTTPS destinations, including redirects.
The names below are proposed variables only. No policy grants them yet.

| Proposed variable | Host to resolve for the pinned version |
| --- | --- |
| `RUNNERS_PLAYWRIGHT_DOWNLOAD_DOMAIN` | Microsoft PRSS download host for the ESRP mirror and redirects |
| `RUNNERS_PLAYWRIGHT_STORAGE_DOMAIN` | Google Cloud Storage host for the Chrome for Testing redirect |

Run `npx playwright install --dry-run` with the pinned package on the build host and
follow each URL with `curl -IL` there. Check the final hosts before proposing narrowly
scoped egress rules. Keep hostnames out of git.

## Credentials

The scale sets authenticate as a GitHub App (Administration read/write, Metadata read) installed on the selected
repositories or the entire account. The repository ExternalSecret `gha-runner-app` reads one store item, whose name is the `RUNNERS_APP_SECRET_ITEM`
variable, with the fields `github_app_id`, `github_app_installation_id` and `github_app_private_key`. Runner pods never see
these; only the controller and listener use them. Rotate the key yearly: generate a new one, update the field, and
the secret refreshes within minutes (restart the listener pod if registration fails afterwards).

## Variables

All live in the store's cluster secret item and are listed in `scripts/cluster-secrets.keys`:
`RUNNERS_GITHUB_DOMAIN`, `RUNNERS_GITHUB_CONTENT_DOMAIN`, `RUNNERS_ACTIONS_SERVICE_DOMAIN`, `RUNNERS_ACTIONS_BLOB_DOMAIN`, `RUNNERS_GHCR_DOMAIN`,
`RUNNERS_NPM_DOMAIN`, `RUNNERS_PYPI_DOMAIN`, `RUNNERS_PYPI_FILES_DOMAIN`, `RUNNERS_PACKAGIST_DOMAIN`,
`RUNNERS_DOCKER_DOMAIN`, `RUNNERS_DOCKER_CDN_DOMAIN`, `RUNNERS_DOCKER_LEGACY_CDN_DOMAIN`,
`RUNNERS_MCR_DOMAIN`, `RUNNERS_WORDPRESS_DOMAIN`, `RUNNERS_GOOGLE_FONTS_DOMAIN`, `RUNNERS_GOOGLE_FONTS_CDN_DOMAIN`,
`RUNNERS_ALPINE_DOMAIN`, `RUNNERS_DEBIAN_DOMAIN`, `RUNNERS_PLAYWRIGHT_DOMAIN`, `RUNNERS_PLAYWRIGHT_CDN_DOMAIN`,
`RUNNERS_COMPOSER_DOMAIN`, `RUNNERS_COMPOSER_SIG_DOMAIN`,
`RUNNERS_APT_ARCHIVE_DOMAIN`, `RUNNERS_APT_SECURITY_DOMAIN`, `RUNNERS_SIGSTORE_DOMAIN`, `RUNNERS_QUAY_DOMAIN`, `RUNNERS_NODE_DOMAIN`, `RUNNERS_MISE_DOMAIN` (service root hostnames, no wildcard; the policy
adds the subdomain patterns), `RUNNERS_APP_SECRET_ITEM`, `RUNNERS_APP_BR_SECRET_ITEM`, `RUNNERS_BR_ORG_URL`, and `RUNNERS_REPO_<n>_URL` (the repository URL a scale set
registers against). Confirm each required key reached the live Secret before enabling the set
(see [cluster secret keys](cluster-secret-keys.md)).

## Preview a change

Use the Flux Operator CLI matching the deployed version. Flux Local checks the
Kustomization and ResourceSet manifest. Expand an enabled example separately to
check the generated chart sources and releases. Kustomize copies the chart, runner
image and Docker pod spec from the values-only [source](../kubernetes/apps/actions-runners/scale-sets/docker-source/helmrelease.yaml) (no HelmRelease is deployed from it) into each input. The organization
set overrides only runner memory in that pod spec. Renovate tracks the chart in
that source and the daemon base in its Dockerfile.
The local reference resources are excluded from the output. CI checks the generated chart tag
against the controller and the runner image against the Docker source. Renovate groups both
ARC charts in one PR. Keep them together because a minor mismatch can delete live sets.

```sh
app=kubernetes/apps/actions-runners/scale-sets/app
kubectl kustomize --load-restrictor LoadRestrictionsNone "$app" |
  RUNNERS_GHCR_DOMAIN=registry.example.com RUNNERS_GHCR_OWNER=example-owner \
    RUNNERS_MCR_DOMAIN=mcr.example.com \
    envsubst '$RUNNERS_GHCR_DOMAIN $RUNNERS_GHCR_OWNER $RUNNERS_MCR_DOMAIN' |
  yq '(.spec.inputs[] | select(.url) | .url) = "fixture/preview"' |
  flux-operator build rset -f - | kubectl apply --server-side --dry-run=server --force-conflicts -f -
```

## Verify

```sh
kubectl -n flux-system get resourceset actions-runner-sets
kubectl -n flux-system get helmreleases -l resourceset.fluxcd.controlplane.io/name=actions-runner-sets
kubectl -n actions-runners get helmreleases,autoscalingrunnersets,pods
kubectl -n actions-runners-docker get externalsecrets,resourcequota
kubectl -n actions-runners-docker get autoscalingrunnersets,pods
kubectl -n actions-runners get resourcequota actions-runners
```

An idle scale set shows the controller and one listener pod, no runner pods. A workflow with `runs-on: k3s-runner` makes a
runner pod appear and vanish after the job. Check that the pod mounts no service account token
(`/var/run/secrets/kubernetes.io` is absent) and that a request to a host outside the list times out.
