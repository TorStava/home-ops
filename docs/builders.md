# Builder namespace

Flux manages the `builders` namespace's quota, limits, Job submission role and egress policy. Authentication Secrets are provisioned out of band and are not managed by this repository. The namespace and platform resources are retained on removal from Git to avoid deleting credentials or leaving surviving Jobs without their policies; clean up explicitly after Jobs finish.

Each builder Job requests 1 CPU, 6Gi memory and 2Gi ephemeral storage, with limits of 4 CPU, 16Gi memory and 10Gi ephemeral storage. The CPU and memory quotas fit 50 concurrent Jobs. Together they would request 50 CPU and 300Gi memory, with limits totaling 200 CPU and 800Gi memory.

The namespace allows requests of 64 CPU, 300Gi memory and 100Gi ephemeral storage, limits of 200 CPU, 800Gi memory and 400Gi ephemeral storage, and up to 200 pods. The ephemeral storage quota covers container writable layers and disk-backed emptyDirs. Node images and persistent volumes are outside this quota. Container defaults are 100m CPU, 256Mi memory and 1Gi ephemeral storage requested, with limits of 1 CPU, 5Gi memory and 10Gi ephemeral storage. Set explicit resources for Jobs that need different sizing. A scoped quota requires each Job pod to set `priorityClassName: builders-low`. This non-preempting class schedules behind normal priority workloads, but does not reserve resources or prevent resource pressure and eviction. The node's capacity and other workloads still need monitoring.

Ephemeral storage caps concurrency at 40 full-size Jobs. At 10Gi each, their declared limits fill the 400Gi quota at admission even when actual disk use is low. Their requests total 80Gi of the 100Gi request quota. The node has roughly 80 CPU, 1 TiB RAM and 400 GiB allocatable ephemeral storage. If all 40 Jobs use their full limits, they leave no disk space for other workloads and risk pod evictions. Monitor both node ephemeral use and usage on the dedicated work disk.

The `builders-conductor` ServiceAccount can submit and inspect Jobs, read pod logs and quota, and create, read, patch and delete ConfigMaps (Job inputs; patch lets it set the Job as owner after submission) in this namespace. A cluster-wide read-only ClusterRole (`builders-conductor-nodes`) also lets it get and list nodes, to read node capacity. Give the external conductor a separately managed short-lived credential for that identity. Creating a Job permits mounting namespace Secrets, so this is trusted access even without direct Secret read permission. Job pods should use the `builders-job` ServiceAccount, which disables token automount. Baseline Pod Security enforcement blocks privileged containers, host networking and hostPath volumes; images and build strategies must work within that policy.

The policy denies ingress and allows DNS, HTTPS and reads from the [runner image cache](runbooks/runner-cache.md) on TCP ports 5000 and 5001. HTTPS destinations include GitHub, ChatGPT, OpenAI, the Anthropic API (exact host `api.${BUILDERS_ANTHROPIC_DOMAIN}`, for Claude Jobs; set `BUILDERS_ANTHROPIC_DOMAIN` to the base domain only, without the `api.` prefix, because the policy adds it), npm, PyPI, Packagist, Node.js, mise, Sigstore and the listed container registries. The Sigstore wildcard covers the TUF CDN. PyPI file downloads use an exact hostname match. Cilium learns addresses from DNS; shared IPs, DNS access and host/port-forward paths mean this is not a complete exfiltration boundary. Image pulls by the node are outside pod egress policy. Dependencies, redirects, Git LFS or an in-cluster registry may require additional destinations; verify actual Job traffic before production use and add only required names. Registry authentication redirects and CDN endpoints must also be verified.

Before merge, provision the `BUILDERS_*_DOMAIN` keys in the cluster-wide secret and verify they are present in the live `cluster-secrets` Secret. Use the corresponding service hostname without a wildcard. For mise, Node.js, Sigstore, PyPI and the PyPI file host, use the same values as the matching `RUNNERS_*_DOMAIN` keys. The policy adds subdomain patterns where needed. The GitHub content key is the separate content delivery domain; the Docker CDN key is its blob delivery hostname. The policy remains ineffective until these values are present and reconciliation succeeds.

## Scratch pool

Dedicated ZFS-backed build, runner and Trivy scratch lives on `zfspv-scratch`, a mirror of two disks
with ashift 12, LZ4 compression, atime disabled, xattr set to `sa` and a legacy mountpoint.
Use `openebs-zfs-16k-scratch` (16k record size) or `openebs-zfs-128k-scratch` (128k record size)
for rebuildable scratch PVCs. Both classes are thin-provisioned with a Delete reclaim policy.
Keep application and CNPG data on the data pool. Changing the workload storage class is a separate rollout.

Check the pool with `zpool status zfspv-scratch` in the [ZFS debug pod](#zfs-debug-pod), and use
`zpool list zfspv-scratch` for raw pool size. For the capacity used by the alerts, run
`zfs list -p -o name,used,available zfspv-scratch`, which reports used and available bytes with the
slop reserve accounted for. The `ScratchPoolSpaceHigh` (below 30% free) and
`ScratchPoolSpaceCritical` (below 10% free) alerts fire after 15 minutes. Kube-state-metrics exports
`openebs_zfs_pool_free_bytes` and `openebs_zfs_pool_used_bytes` from the OpenEBS `ZFSNode` resource.
After reconciliation, check that both metrics are present with `pool="zfspv-scratch"` in Prometheus
and compare them with the `zfs list` values. `ScratchPoolMetricsMissing` warns when either scratch pool
capacity metric (free or used bytes) has been absent for 15 minutes. Check pool import and health, OpenEBS discovery
and kube-state-metrics access and configuration.

If the scratch pool needs to be rolled back or rebuilt, drain builder and runner jobs and
[suspend Trivy and drain its pods](trivy-operator.md#resuming-after-a-suspend). Revert the
workload storage changes and delete the disposable scratch claims. Wait for their PVs and datasets
to be reclaimed. Verify the pool contains only rebuildable data, then rebuild it:

1. <a id="zfs-debug-pod"></a>"On the node" means a debug pod on Talos, which has no shell. The ZFS tools
   come from the `siderolabs/zfs` system extension and live in the host's `/usr/local/sbin`. Start a
   privileged debug pod on the node and enter the host mount namespace:

   ```sh
   kubectl debug -n kube-system -it --profile=sysadmin --image=docker.io/library/alpine:latest node/<node>
   # inside the pod:
   nsenter --mount=/proc/1/ns/mnt -- /usr/local/sbin/zpool status zfspv-scratch
   ```

   Prefix every `zpool` and `zfs` command in this section with `nsenter --mount=/proc/1/ns/mnt --`, and
   use `/dev/disk/by-id/` paths as seen by the host. Exit the shell and delete the debug pod
   (`kubectl delete pod -n kube-system <node-debugger-pod>`) when done.
2. Record the two member disks with `zpool status zfspv-scratch` before destroying the pool, and note
   their stable names under `/dev/disk/by-id/`. Then `zpool destroy zfspv-scratch`.
3. Recreate it with the same mirror and properties:

   ```sh
   zpool create -o ashift=12 -O compression=lz4 -O atime=off -O xattr=sa -O mountpoint=legacy \
     zfspv-scratch mirror /dev/disk/by-id/<disk-a> /dev/disk/by-id/<disk-b>
   ```

4. Check `zpool status zfspv-scratch`, then confirm OpenEBS sees the pool again with
   `kubectl get zfsnode -n openebs-system -o yaml`: the pool is listed under `pools` with `free` and `used`.
5. Resume the scratch workloads and recreate scratch through the Jobs and PVCs that use it.

## Dedicated work disk

The Talos user volume `builders` mounts the XFS partition on the dedicated disk at `/var/mnt/builders`.
The `builders-work` PVC binds to the static local PV for its `work` subdirectory on the node labeled
`builders-disk=true`. The external conductor mounts the claim at `/builders-disk` and sets
`BUILDER_DISK_ROOT` to that path. The builder entrypoint creates a private per-pod directory there for the
checkout, `TMPDIR` and tool caches, and removes it when the process exits. Use that wiring for new builder
Job templates. The [ARC Docker work claim](actions-runners.md#runner-storage) uses a different directory and
claim on the same disk.

To check a new builder Job, confirm the pod spec mounts `builders-work` at `/builders-disk`. Inside the
running builder, use `findmnt -T "$PWD"`, `findmnt -T "$TMPDIR"` and
`findmnt -T "$XDG_CACHE_HOME"`. All three should report the XFS work mount on the dedicated disk.
Check unexpected writes to the system disk against the Job template and cache environment variables.

The claim is ReadWriteOnce: multiple pods on the same node can use it, but it is a shared filesystem, not isolated Job storage. Use unique Job directories, clean them after completion and do not share it across mutually untrusted Jobs. Persistent data survives Jobs and claim deletion; back up anything valuable and clean it deliberately. The 8Gi PV capacity is a binding declaration, not an enforced size limit: the filesystem can fill the disk, and namespace ephemeral-storage quota does not count these writes. Monitor both free space and inodes. Container writable layers, logs and any remaining emptyDirs still use the system disk. Verify workload permissions and concurrency before moving production builds; do not assume per-Job 8Gi limits remain in force.

### Remaining builder scratch (conductor change)

The current entrypoint puts the checkout, `TMPDIR`, `XDG_CACHE_HOME` and npm, Yarn, pip, uv,
Composer, Go and Cargo caches on `builders-work`. A check in a builder pod found `/tmp`, `/var/tmp`
and `/home/builder` on the writable container layer. Tools can bypass `TMPDIR` or write directly to
their home directory, including agent sessions, mise installations, package stores and tool state.
An `emptyDir` without `medium: Memory` also writes to the system disk.

Job templates and the builder entrypoint are owned by the external conductor. Relay the following
changes to its owner for builder, reviewer and test Jobs that use the builder image. The existing
`builders-work` claim and resource limits support this wiring.

1. Keep `BUILDER_DISK_ROOT=/builders-disk`, and set `BUILDER_POD` from `metadata.name` in both
   the init and builder containers. Keep the claim mounted at `/builders-disk` in both. Use the
   same builder image and UID/GID for the init container as for the builder. The init container
   prepares the unique Job directory once, before kubelet mounts its subdirectories. Run it with
   the existing baseline-compliant security context and without the agent credential mounts.

   ```sh
   set -eu
   umask 077
   work="/builders-disk/${BUILDER_POD:?}"
   mkdir -m 700 -- "$work"
   trap 'rm -rf -- "$work"' EXIT
   mkdir -m 700 -- "$work/home"
   mkdir -m 1777 -- "$work/fixed-tmp" "$work/var-tmp"
   cp -a /home/builder/. "$work/home/"
   trap - EXIT
   ```

   Copying the unmounted image home preserves its shell, Git and preinstalled tool configuration.
   The init container must fail if the directory already exists, so it cannot adopt another Job's
   files. Give the init container explicit requests of 50m CPU, 64Mi memory and 16Mi ephemeral
   storage and limits of 100m CPU, 256Mi memory and 64Mi ephemeral storage, within the existing
   builder quota.

2. Add these mounts to the main container alongside its existing `builders-work` mount (called
   `work` in this example). Replace any existing disk-backed emptyDir at these mount paths. Keep
   Secret and ConfigMap mounts read-only at their existing paths.

   ```yaml
   env:
     - name: BUILDER_POD
       valueFrom:
         fieldRef:
           fieldPath: metadata.name
     - name: BUILDER_DISK_ROOT
       value: /builders-disk
   volumeMounts:
     - name: work
       mountPath: /builders-disk
     - name: work
       mountPath: /home/builder
       subPathExpr: $(BUILDER_POD)/home
     - name: work
       mountPath: /tmp
       subPathExpr: $(BUILDER_POD)/fixed-tmp
     - name: work
       mountPath: /var/tmp
       subPathExpr: $(BUILDER_POD)/var-tmp
   ```

   The pod-level `volumes` entry for `work` continues to be `persistentVolumeClaim:
   {claimName: builders-work}`.

3. In `cluster-builder`, replace the initial `mkdir -m 700 -- "$WORK"` with a check that
   `"$WORK/home"`, `"$WORK/fixed-tmp"` and `"$WORK/var-tmp"` exist and are writable, failing if
   preparation is missing. Keep `HOME=/home/builder`, create `"$WORK/tmp"` and `"$WORK/cache"`,
   and export `TMPDIR="$WORK/tmp"`, `XDG_CACHE_HOME="$WORK/cache"` and the existing package cache
   variables before any clone, authentication setup or tool execution. Keep the EXIT and TERM
   cleanup of the entire `$WORK` directory (including the timing wrapper's cleanup) after the
   agent exits. If a pod is killed before cleanup, remove its directory only after verifying
   that the pod is gone and no process can still use the mounts; the home can contain credentials.

4. Check the Job template for any other disk-backed scratch emptyDirs. Replace each with its
   own private subdirectory of `builders-work`, prepared by the same init container and mounted
   with `subPathExpr`, or a per-pod generic ephemeral PVC using `openebs-zfs-16k-scratch` if isolation or a
   capacity limit is required. Avoid mounting over system directories with preinstalled binaries.
   Retain the current ephemeral-storage limits for logs and residual writable-layer use. PVC
   scratch usage is outside those limits. Avoid setting a pod-level `fsGroup` on the shared claim,
   which can recursively change other Jobs' directory ownership.

Before enabling the new template, run a disposable Job with the same image and mounts. In addition
to the checks above, run `findmnt -T /tmp`, `findmnt -T /var/tmp` and `findmnt -T "$HOME"` and write
and remove a file in each directory. Confirm the CLI can authenticate, clone and run a representative
build and that tool installations and agent sessions land on the work disk. Check two concurrent
Jobs have separate directories and both directories disappear after their pods finish. Watch free
space and inode use on the work disk, system-disk write rate and etcd WAL fsync p99 during builds.
The node's container images, container logs and any writes elsewhere in the writable layer still
use the system disk. Reverting the conductor template and entrypoint together restores the old
wiring for new Jobs.

### Initial disk provisioning

1. On the operator workstation, with the SOPS key available, run `talhelper genconfig --dry-run --out-dir <private-temp-dir>` in `talos/`. Capture any output privately: it can contain generated secrets. Inspect the generated configuration and selector without publishing secrets. This dry run is required before any apply; delete temporary output according to local practice.
2. Verify the selected WWID identifies exactly the intended disk, its contents and free space, and that no existing partition or data will be harmed. Stop if there is any doubt. Provisioning writes a partition table and formats a new filesystem; back up data first. Review the generated config and Talos apply mode before applying it. Nothing here authorizes an apply.
3. After Tor approves, apply the reviewed Talos configuration using the normal operator procedure. Verify `talosctl get volumestatus` reports `u-builders` ready and inspect its mount and source using Talos tooling. Confirm the actual mounted filesystem before continuing. If unavailable, stop; do not create the work directory on the system filesystem.
4. On the verified node, use an operator debug shell with host access to confirm `/var/mnt/builders` is the intended mount, then create `/var/mnt/builders/work` on that mounted filesystem with permissions suitable for the Job images. The directory must never exist on the underlying system filesystem: its absence prevents local PV mounts if the disk is missing. Verify this assumption after a reboot and before enabling Jobs. Then label only that node `builders-disk=true` using `kubectl label node <node> builders-disk=true`. Remove the debug pod afterwards.
5. After Flux reconciles, check the PV, PVC and a disposable baseline-compliant Job that mounts the claim. Confirm writes and `TMPDIR` land on the intended filesystem and permissions work. Update the external conductor only after that check.

If the disk is missing or the volume fails to mount, do not run Jobs against the claim; check the volume status and restore the disk first. A local PV cannot itself verify the backing mount: a mistakenly created underlying `work` directory would allow writes to the system disk. Remove the node label and stop Jobs during disk maintenance. Talos may apply a user-volume change without a reboot, but confirm the generated configuration's apply mode on the actual version; plan for a reboot if required. Existing workloads may be interrupted by a reboot.
