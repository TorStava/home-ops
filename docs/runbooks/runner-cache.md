# Runner image cache

Docker runner pods and builder Jobs can read public images through the
[runner cache](../../kubernetes/apps/runner-cache/zot/app). The separate
[node cache](../registry-cache.md) is unchanged. This stage leaves every runner
daemon on its existing settings. Test the service before enabling the Hub mirror.

## Before merge

Provision these names in the store and verify [cluster secret sync](../cluster-secret-keys.md).
Use bare hostnames. The operator handoff carries the real values.

| Key | Destination | Example |
| --- | --- | --- |
| `RUNNERS_CACHE_DOCKER_DOMAIN` | Hub registry API | `registry.example.com` |
| `RUNNERS_CACHE_AUTH_DOMAIN` | Hub anonymous token service | `auth.example.com` |
| `RUNNERS_CACHE_GHCR_CDN_DOMAIN` | GHCR package blob CDN | `packages.example.com` |

Also check the existing Hub root and CDN keys, GHCR, MCR and Quay keys, and NFS variables.

```sh
kubectl -n flux-system get secret cluster-secrets -o json | jq -e '
  .data | [ .RUNNERS_CACHE_DOCKER_DOMAIN, .RUNNERS_CACHE_AUTH_DOMAIN,
    .RUNNERS_CACHE_GHCR_CDN_DOMAIN, .RUNNERS_DOCKER_DOMAIN, .RUNNERS_DOCKER_CDN_DOMAIN,
    .RUNNERS_DOCKER_LEGACY_CDN_DOMAIN, .RUNNERS_GHCR_DOMAIN, .RUNNERS_MCR_DOMAIN,
    .RUNNERS_QUAY_DOMAIN, .NAS_PATH, .NAS_IP ] | all(length > 0)'
```

### TrueNAS setup

The storage operator runs this once in a root Bash shell on TrueNAS SCALE.
Set `NAS_PATH` privately to the existing parent mount point from `cluster-secrets`
and `NODE_IP` to the single node's NFS source address. Confirm NFS is running,
the parent has no overlapping exports or inherited grants, and the pool has
room. Exclude this child dataset from recursive snapshots, replication and backups.
Stop on an existing dataset or share and inspect it before making changes.

```bash
set -euo pipefail
: "${NAS_PATH:?parent mount point}" "${NODE_IP:?one node address}"
[[ "$NAS_PATH" == /mnt/* && "$NAS_PATH" != */ ]]
python3 -c 'import ipaddress, sys; ipaddress.ip_address(sys.argv[1])' "$NODE_IP"
dataset="${NAS_PATH#/mnt/}/runner-cache"
path="$NAS_PATH/runner-cache"
[[ ! -e "$path" ]]
getent passwd nobody | awk -F: '$3 == 65534 {ok=1} END {exit !ok}'
getent group nogroup | awk -F: '$3 == 65534 {ok=1} END {exit !ok}'
midclt call sharing.nfs.query | jq -e --arg p "$path" 'all(.[]; .path != $p)'
midclt call pool.dataset.create "$(jq -nc --arg name "$dataset" \
  '{name:$name,type:"FILESYSTEM",acltype:"POSIX",quota:536870912000,atime:"OFF"}')" >/dev/null
[[ "$(zfs get -H -o value mountpoint "$dataset")" == "$path" ]]
[[ "$(zfs get -Hp -o value quota "$dataset")" == 536870912000 ]]
chown 65534:65534 "$path"
chmod 0700 "$path"
midclt call sharing.nfs.create "$(jq -nc --arg p "$path" --arg ip "$NODE_IP" \
  '{path:$p,hosts:[$ip],networks:[],ro:false,mapall_user:"nobody",
    mapall_group:"nogroup",security:["SYS"],enabled:true}')" >/dev/null
midclt call sharing.nfs.query | jq -e --arg p "$path" --arg ip "$NODE_IP" '
  [.[] | select(.path == $p)] | length == 1 and
  (.[0] | .enabled and (.ro|not) and .hosts == [$ip] and .networks == []
    and .mapall_user == "nobody" and .mapall_group == "nogroup")'
```

The static PV uses `${NAS_IP}` and `${NAS_PATH}/runner-cache`. The node mounts
NFS. The pod has no network grant to the NAS. Only Zot mounts the export for its
disposable OCI content (blobs and their layout indexes). Metadata DB and scratch
space use emptyDir. Keep the dataset exclusive to this single writer.
Zot runs GC hourly with a one-hour grace period and keeps tagged and untagged
content for seven days after push. The 500 GiB quota is the hard bound.
Monitor dataset usage daily during rollout. At 80% shorten retention and check
GC logs. At quota, bypass the cache, stop the writer and replace the disposable
dataset with an empty export before restarting. Never restore unrelated content.

## Image names and trust boundary

Set `CACHE` to the ClusterIP Service DNS name for service `runner-cache` in namespace
`runner-cache`, without scheme or port. For example, use `cache.example.com`.
Use a digest pin whenever possible. Internal HTTP is limited to this Service.
Never log in to it. Keep TLS verification on for every external registry.

| Public source | Explicit pull reference |
| --- | --- |
| Hub official image | `$CACHE:5000/library/<image>:<tag>` |
| Hub publisher | `$CACHE:5000/<owner>/<image>:<tag>` |
| GHCR | `$CACHE:5001/ghcr/<owner>/<image>:<tag>` |
| MCR | `$CACHE:5001/mcr/<repository>:<tag>` |
| Quay | `$CACHE:5001/quay/<owner>/<image>:<tag>` |

Preserve all repository path components. Replace `:<tag>` with
`@sha256:<digest>` for a pin. The Hub daemon mirror will use the root on port
5000. All unprefixed GHCR, MCR and Quay pulls, private packages, other registries,
and node image pulls bypass this Service. Keep private GHCR pulls on the original
host with their existing client credentials. Never add those to the cache.
Use the direct Hub registry API host for authenticated Hub pulls once mirroring is enabled.

* Default deny applies in both directions. Only Docker runner pods and builders
  have a path to the two read ports. There is no route or ingress controller.
  Admin port forwarding, the local node and API proxy privileges are trusted
  paths outside ordinary pod policy. Restrict those privileges.
* [NGINX](../../kubernetes/apps/runner-cache/zot/app/pull.js) admits only
  GET and HEAD. It rejects client authorization, strips request headers and
  query parameters, and allows only manifest and blob paths. For every read it
  checks the exact object over HTTPS with a fresh anonymous pull grant where
  required. A registry-authorized HTTPS redirect is valid for blobs. Tags resolve
  to the checked digest. A denial or outage blocks even warm content, including
  images whose visibility changed. Never relax this check for offline use.
* [Zot](../../kubernetes/apps/runner-cache/zot/app/config.json) listens only on
  pod loopback. Each prefix has one on-demand upstream with verified TLS.
  There is no upstream credential file, environment credential, mounted Secret
  or API token. Clients cannot push private layers. Only the cache pod gets
  the added DNS and registry egress policy. Existing direct client rules remain.
  As with other Cilium DNS rules, shared addresses limit isolation.

## First pull after merge

1. Check Flux, the bound claim, both ready containers and admission settings.
   Inspect the live ConfigMaps against the reviewed files privately. Require
   exactly the expected upstream URLs and no credentials. Do not print values.

   ```sh
   kubectl -n flux-system get kustomization runner-cache
   kubectl -n runner-cache get pvc
   kubectl -n runner-cache rollout status deploy/runner-cache --timeout=5m
   kubectl -n runner-cache get pods -l app.kubernetes.io/name=runner-cache -o json |
     jq -e '.items | length == 1 and (.[0].spec |
       .automountServiceAccountToken == false and .enableServiceLinks == false and
       (.initContainers // [] | length == 0) and (.containers | length == 2) and
       all(.containers[]; (.env // [] | length == 0) and (.envFrom // [] | length == 0)) and
       all(.volumes[]; has("emptyDir") or has("configMap") or
           .persistentVolumeClaim.claimName == "runner-cache"))'
   kubectl -n runner-cache get configmap -o json | jq -e '
     [.items[].data["config.json"] | select(.) | fromjson] | length == 1 and
     (.[0].extensions.sync | (keys == ["enable","registries"]) and
       (.registries | length == 4) and all(.registries[];
         .onDemand and (.urls | length == 1) and (.urls[0] | test("^https://[a-zA-Z0-9.-]+$"))))'
   ```

2. **The first image through the service must be MCR Playwright from a Docker
   runner.** Use a trusted private workflow on its `-docker` label. Set `MCR`
   to the MCR hostname, `PLAYWRIGHT` to `playwright@sha256:<platform digest>`
   for the failing job's exact version, and `SKOPEO` to a digest-pinned public
   Skopeo CLI image. Resolve the digest directly before starting. Pull the tool
   directly. A fresh container and directory per run avoid the daemon layer cache.
   This measures complete image transfers before daemon wiring.

   ```bash
   set -euo pipefail
   docker pull "$SKOPEO"
   measure() {
     local label=$1 source=$2 verify=$3 start
     start=$(date +%s)
     docker run --rm --pull=never "$SKOPEO" copy --preserve-digests \
       --src-tls-verify="$verify" "docker://$source" dir:/tmp/image
     printf '%s %ss\n' "$label" "$(( $(date +%s) - start ))"
   }
   measure cold "$CACHE:5001/mcr/$PLAYWRIGHT" false
   measure warm "$CACHE:5001/mcr/$PLAYWRIGHT" false
   measure direct "$MCR/$PLAYWRIGHT" true
   ```

   Record cold, warm and direct seconds, digest equality and any reset or retry.
   Check cache storage growth and reduced upstream bytes on the warm run.
   Report privately to the lead. Do not substitute job duration for pull time.

3. Prove private GHCR refusal from that runner. Set `PUBLIC` and `PRIVATE` to
   known existing public and private GHCR repository paths, with valid tags in
   `PUBLIC_TAG` and `PRIVATE_TAG`. Confirm the private reference independently
   with the existing authenticated direct workflow. Disable command tracing.
   The first request controls for a broken GHCR path. A timeout or 5xx fails.

   ```bash
   set -euo pipefail
   set +x
   status_code() {
     curl -q -s --max-time 120 -o /dev/null -w '%{http_code}' "http://$CACHE:5001/v2/ghcr/$1/manifests/$2"
   }
   test "$(status_code "$PUBLIC" "$PUBLIC_TAG")" = 200
   test "$(status_code "$PRIVATE" "$PRIVATE_TAG")" = 403
   ```

   Repeat with a known private manifest digest. Check a public Hub and Quay
   pull, a builder read, refusal of writes, and a denied connection from an
   ordinary runner. Share only sanitized status codes and boolean results.
   Hold daemon rollout until all probes pass.

## Rollback

Keep clients on the origins. Revert the cache and client policy changes through
Flux. The retained PV and dataset need separate operator cleanup. Check that
no pod uses the export before removing the share or reclaiming the dataset.
