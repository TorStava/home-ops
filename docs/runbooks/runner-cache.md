# Runner image cache

Docker runner pods and builder Jobs can read public images through the
[runner cache](../../kubernetes/apps/runner-cache/zot/app). The separate
[node cache](../registry-cache.md) is unchanged. See [Daemon wiring](#daemon-wiring) for Hub and MCR pulls and fallback.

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
`@sha256:<digest>` for a pin. The Hub daemon mirror uses the root on port
5000. Docker runners also mirror original MCR references through port 5001.
Unprefixed GHCR and Quay pulls, other registries and node image pulls
bypass this Service. Keep private GHCR pulls on the original
host with their existing client credentials. Never add those to the cache.
Use the direct Hub registry API host for authenticated Hub pulls when mirroring is enabled.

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

## Daemon wiring

Each new Docker runner starts [its sidecar](../../kubernetes/apps/actions-runners/scale-sets/docker-source/helmrelease.yaml)
as the rootless user after preparing the socket and subordinate IDs. That user
writes `~/.config/docker/daemon.json` before starting Docker. The source pod spec
and generated Docker sets share this command. Hub pulls use
`http://runner-cache.runner-cache.svc.cluster.local:5000` as their mirror.
Only the two cache Service endpoints are added to `insecure-registries`.
Port 5001 also accepts explicit prefixed references. Never send credentials to the cache.

For public MCR pulls the same user writes
`~/.config/docker/certs.d/${RUNNERS_MCR_DOMAIN}/hosts.toml` before starting
dockerd with `--feature containerd-snapshotter=true`. Flux substitutes the
origin in both the directory name and the file.

```toml
server = "https://${RUNNERS_MCR_DOMAIN}"

[host."http://runner-cache.runner-cache.svc.cluster.local:5001/v2/mcr"]
  capabilities = ["pull", "resolve"]
  override_path = true
```

The containerd image store uses the mirror path as the API root and falls
back to the HTTPS origin when the mirror is unavailable. Jobs keep their
original tags and digest pins. The classic store and the system-wide
`/etc/docker/certs.d` directory did not rewrite pulls in the rootless probe.

### Verify a fresh daemon

Use a fresh Docker daemon for each pull. Export `RUNNERS_MCR_DOMAIN` as the
bare public MCR hostname in both terminals. For a pre-merge check, run
`bash docs/runbooks/runner-cache-probe.sh hub` from the repo root. The
[manual probe](runner-cache-probe.sh) substitutes that hostname into the
branch’s `dind` command and uses the live sidecar image. In a second terminal set `POD`
as printed. The pod has a ten-minute deadline. Press Enter in the first terminal to delete it when done.
Run the Docker commands on the runner, or use `docker -H unix:///runner-docker/docker.sock`
inside its sidecar. Check the mirror and both insecure entries with `docker info`.

```sh
kubectl -n actions-runners-docker exec "$POD" -c dind -- docker -H unix:///runner-docker/docker.sock info
```

1. In the second terminal, define these helpers. Keep other clients idle.
   Record the cache pod UID and check it stays Ready for the whole test.
   Use a fresh probe with zero images for **each** pull.

   ```bash
   probe() { kubectl -n actions-runners-docker exec "$POD" -c dind -- "$@"; }
   client() { probe docker -H unix:///runner-docker/docker.sock "$@"; }
   bytes() { kubectl -n runner-cache exec deploy/runner-cache -c public-pulls -- cat /sys/class/net/eth0/statistics/rx_bytes /sys/class/net/eth0/statistics/tx_bytes; }
   manifest() { probe wget -qO- "http://runner-cache.runner-cache.svc.cluster.local:5000/v2/library/alpine/manifests/$1"; }
   kubectl -n runner-cache get pods -l app.kubernetes.io/name=runner-cache -o 'custom-columns=UID:.metadata.uid,READY:.status.containerStatuses[*].ready'
   client info --format '{{.Images}} {{json .DriverStatus}}'
   ```

2. Check for `io.containerd.snapshotter.v1`. Record `bytes` (RX then TX)
   over 20 idle seconds, then immediately before and after
   `client pull alpine:3.21`. Record elapsed time and both counter deltas.
   Outside the measurement window, get the pin and the expected compressed
   layer bytes for this platform.

   ```bash
   PIN=$(client image inspect alpine:3.21 --format '{{index .RepoDigests 0}}')
   arch=$(client version -f '{{.Server.Arch}}')
   platform=$(manifest "${PIN#*@}" | jq -er --arg arch "$arch" '
     .manifests[] | select(.platform.os=="linux" and .platform.architecture==$arch).digest')
   manifest "$platform" | jq -e '[.layers[].size] | add | select(. > 0)'
   ```

   Keep `PIN` in this terminal. Replace the probe, update `POD`, verify zero
   images and repeat both measurements for `client pull "$PIN"`. Check the
   reported digest matches the pin. For each pull, subtract the idle TX rate
   times pull duration from the TX delta. Expect at least the compressed
   layer bytes, plus modest protocol overhead. Treat small deltas as
   inconclusive even with a matching digest. Readiness checks and failed
   mirror attempts generate traffic, and Docker can fall back to Hub.
   Discard results if the pod changes, loses readiness or other pulls overlap.
3. Choose a small public MCR tag for a single platform in `MCR_IMAGE`
   (`repository:tag`, without the registry). Use a repository absent from
   Zot’s catalog. Set `ZOT_LOOPBACK` to the numeric IPv4 loopback address
   for the catalog check inside the cache pod. Resolve the pin directly
   over HTTPS and measure idle traffic before pulling once.

   ```bash
   (
     set -euo pipefail
     repo=${MCR_IMAGE%:*}
     probe cat "/home/rootless/.config/docker/certs.d/$RUNNERS_MCR_DOMAIN/hosts.toml"
     catalog() {
       kubectl -n runner-cache exec deploy/runner-cache -c public-pulls -- \
         wget -qO- "http://${ZOT_LOOPBACK:?}:8080/v2/_catalog" |
         jq -e --arg path "public/mcr/$repo" --argjson expected "$1" \
           '(.repositories | type == "array") and ((.repositories | index($path) != null) == $expected)'
     }
     catalog false
     hash=$(curl -qfsS -H 'Accept: application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
       "https://$RUNNERS_MCR_DOMAIN/v2/$repo/manifests/${MCR_IMAGE##*:}" | sha256sum)
     pin="$RUNNERS_MCR_DOMAIN/$repo@sha256:${hash%% *}"
     ref="$RUNNERS_MCR_DOMAIN/$MCR_IMAGE"
     bytes
     client pull "$ref"
     bytes
     test "$(client image inspect "$ref" --format '{{index .RepoDigests 0}}')" = "$pin"
     catalog true
     kubectl -n runner-cache logs deploy/runner-cache -c zot --since=2m |
       jq -R 'fromjson? | select(.level=="error" or .level=="warn") | .level'
     printf 'PIN=%s\n' "$pin"
   )
   ```

   Expect a cold transfer in both directions. Zot logs warnings and errors
   only. Stop if either catalog check fails. Before any retry or cache
   manifest GET, have the storage operator check the published index and
   manifest on TrueNAS. A GET can fill a missing entry. Use the printed
   `PIN` and existing `NAS_PATH` for this read-only check.

   ```bash
   (
     set -euo pipefail
     path=${PIN#*/}
     repo=${path%@*}
     digest=${path##*@}
     [[ $repo =~ ^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$ ]]
     [[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]
     layout="${NAS_PATH:?}/runner-cache/public/mcr/$repo"
     jq -e --arg digest "$digest" 'any(.manifests[]?; .digest == $digest)' "$layout/index.json"
     blob="$layout/blobs/sha256/${digest#*:}"
     hash=$(sha256sum "$blob")
     test "sha256:${hash%% *}" = "$digest"
     jq -e '[.layers[].size] | add | select(. > 0)' "$blob"
   )
   ```

   Only after that succeeds, set `PIN` to the printed value in the probe
   terminal. Run `client pull "$PIN"` on another empty daemon and compare
   digests and TX as above. A warm hit needs little RX.
4. Repeat the [public and private GHCR checks](#first-pull-after-merge) below.
   Verify authenticated private pulls only at the origin in an authorized job.
5. To test fallback, arrange a maintenance window. This briefly stops the
   shared cache. In a Bash shell with a fresh probe pod name in `POD`, check
   that the test image is absent first. Set `OUTAGE_REF` to the full pull
   reference for each run. Use `OUTAGE_REF="$RUNNERS_MCR_DOMAIN/<repository>:<tag>"`
   with a different, uncached small MCR image or `OUTAGE_REF=busybox:1.37`
   for Hub. Allow for mirror timeouts on multiple requests. One small MCR
   pull took 123 seconds during an outage. Confirm zero Ready endpoints
   through the pull and verify one Ready replica on exit.

   ```bash
   (
     set -euo pipefail
     : "${POD:?fresh probe pod}"
     ref="${OUTAGE_REF:?complete image reference}"
     cache() { kubectl -n runner-cache "$@"; }
     client() { kubectl -n actions-runners-docker exec "$POD" -c dind -- docker -H unix:///runner-docker/docker.sock "$@"; }
     offline() {
       cache get endpointslice -l kubernetes.io/service-name=runner-cache -o json |
         jq -e '[.items[].endpoints[]? | select(.conditions.ready)] | length == 0'
     }
     restore() {
       trap '' HUP INT TERM
       cache scale deploy/runner-cache --replicas=1 || cache scale deploy/runner-cache --replicas=1
       cache rollout status deploy/runner-cache --timeout=5m
       cache get deploy/runner-cache -o json | jq -e '.status.readyReplicas == 1'
     }
     client info >/dev/null
     ids=$(client image ls -q "$ref")
     test -z "$ids"
     cache get deploy/runner-cache -o json | jq -e '.spec.replicas == 1 and .status.readyReplicas == 1'
     trap restore EXIT
     trap 'exit 1' HUP INT TERM
     cache scale deploy/runner-cache --current-replicas=1 --replicas=0
     cache wait --for=delete pod -l app.kubernetes.io/name=runner-cache --timeout=90s
     offline
     timeout 240 kubectl -n actions-runners-docker exec "$POD" -c dind -- docker -H unix:///runner-docker/docker.sock pull "$ref"
     offline
   )
   ```

### Test prefixed mirrors by hand

Run `bash docs/runbooks/runner-cache-probe.sh` from the repo root with Bash,
kubectl, jq and yq v4. Export the public origin names in `RUNNERS_MCR_DOMAIN`,
`RUNNERS_GHCR_DOMAIN` and `RUNNERS_QUAY_DOMAIN`. Export `MCR_IMAGE`, `GHCR_IMAGE`
and `QUAY_IMAGE` to small public `repository:tag` paths without the host.
Choose images with identifiable layer sizes. Keep other clients idle.

The script creates one disposable `actions-runners-docker` pod per combination
with the runner label, live sidecar image, one TUN device, one CPU and 1 GiB
of memory. It places a `<host>/hosts.toml` under one certs directory before
startup, then pulls the original references. The mirror URL includes
`/v2/<prefix>` with `override_path = true`. Check the actual storage driver in
each result. The script sets the access time of each file to Sat 1 Jan 2000.
A current `hosts_atime` indicates a read on filesystems that track access.
Compare cache **transmit** bytes with expected layer sizes, even
on warm hits. Discard results if the cache restarts or unrelated traffic
overlaps. A successful pull with only background traffic indicates a direct
pull. The script deletes each pod on completion or error. After interruption,
check for leftover `daemon-probe-` pods and delete yours by name.

### Check bind mount ownership

The source and generated Docker sets use the same ordered ranges in
`/etc/subuid` and `/etc/subgid`. Inner root maps to pod ID 1000, IDs 1–999
map directly, inner 1000 maps to pod 65535, and 1001–65534 map directly.
This keeps the runner and `nobody` mapped while excluding pod ID 0.

Run this in a fresh Docker job on the runner. The daemon must see the
same path on the shared work volume. Expect `1001:1001` on both entries:
the pod's `work` directory has no setgid bit and Docker pods set no `fsGroup`.

```sh
set -eu
dir=$(mktemp -d "$GITHUB_WORKSPACE/uid-check.XXXXXX")
docker run --rm -u "$(id -u):$(id -g)" -v "$dir:/w" alpine:3.21 \
  sh -ec 'mkdir /w/vendor && touch /w/vendor/file'
stat -c '%u:%g %a %n' "$dir/vendor" "$dir/vendor/file"
rm "$dir/vendor/file"
rmdir "$dir/vendor" "$dir"
```

To roll back, revert the ID map change in Git and let Flux reconcile.
Running pods retain their startup map until they recycle. The previous
map shifts inner 1001 to pod 1002, so expect the checkout write to fail
again on new pods after rollback. Leave the cache configuration in place.

### Roll back the daemon

To roll back MCR alone, revert the MCR change in Git, including its test
and probe changes. This removes the lines from `mcr_dir=` through the closing
`TOML` and the `--feature containerd-snapshotter=true` flag. Keep
`daemon.json` for Hub. Let Flux reconcile both sets and active jobs finish.
Each new pod gets a clean home directory. Confirm the next daemon has no MCR
file, pulls directly and still lists Hub in `docker info`. To disable Hub
and explicit HTTP pulls too, remove the `daemon.json` creation in Git.
Leave the Service, policies and storage in place.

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
         .onDemand and .stream == false and .syncTimeout == "30m" and
         (.urls | length == 1) and (.urls[0] | test("^https://[a-zA-Z0-9.-]+$"))))'
   ```

2. **The first image through the service must be MCR Playwright from a Docker
   runner.** Use a trusted private workflow on its `-docker` label. Set `MCR`
   to the MCR hostname, `PLAYWRIGHT` to `playwright@sha256:<platform digest>`
   for the failing job's exact version, and `SKOPEO` to a digest-pinned public
   Skopeo CLI image. Resolve the digest directly before starting. Pull the tool
   directly. A fresh container and directory per run avoid the daemon layer cache.
   This measures complete image transfers before daemon wiring. Run two
   dispatches with the same inputs. Set `PHASE=cold` first and keep all other
   clients away. Before and after each phase, the cluster operator records
   pod receive bytes with `kubectl -n runner-cache exec deploy/runner-cache -c
   public-pulls -- cat /sys/class/net/eth0/statistics/rx_bytes`. Check that
   the pod UID stays constant across each measurement. NFS uses the node
   network. Large inbound transfers on the pod indicate an upstream download.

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
   case "$PHASE" in
     cold) measure cold "$CACHE:5001/mcr/$PLAYWRIGHT" false ;;
     warm)
       measure warm "$CACHE:5001/mcr/$PLAYWRIGHT" false
       measure direct "$MCR/$PLAYWRIGHT" true ;;
     *) exit 2 ;;
   esac
   ```

   One cold pull should commit the image even if the client disconnects.
   NGINX keeps the request open while Zot downloads and commits the image
   before serving it. Before any retry or warm dispatch, the storage operator
   checks the published OCI index and all referenced blobs on TrueNAS with
   the same `NAS_PATH` and `PLAYWRIGHT` inputs. Treat `"manifests": null` in
   `index.json` as an empty list and keep waiting for the requested digest.
   Stop on error or timeout.

   ```bash
   set -euo pipefail
   timeout 30m python3 - "$NAS_PATH/runner-cache" "$PLAYWRIGHT" <<'PY'
   from pathlib import Path
   import hashlib, json, re, sys, time

   root = Path(sys.argv[1])
   digest = sys.argv[2].split("@")[1]
   if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
       sys.exit("Expected a platform digest")
   # Zot also writes a complete layout under .sync before publishing.
   index = root / "public/mcr/playwright/index.json"
   while True:
       if index.is_file():
           manifests = json.loads(index.read_text())["manifests"] or []
           if any(m["digest"] == digest for m in manifests):
               break
       time.sleep(3)

   def verify(d):
       if not re.fullmatch(r"sha256:[a-f0-9]{64}", d):
           sys.exit("Invalid digest")
       blob = index.parent / "blobs" / "sha256" / d[7:]
       with blob.open("rb") as f:
           if hashlib.file_digest(f, "sha256").hexdigest() != d[7:]:
               sys.exit("Incomplete cache entry")
       return blob

   manifest = json.loads(verify(digest).read_text())
   for descriptor in [manifest["config"], *manifest["layers"]]:
       verify(descriptor["digest"])
   print("Playwright committed and verified")
   PY
   ```

   Only then dispatch `PHASE=warm`. If inbound bytes indicate a second layer
   transfer, investigate the miss before claiming a warm result. Report cold,
   warm and direct seconds, digest equality, byte deltas and resets or retries
   privately to the lead. Keep total job duration separate.

3. Prove private GHCR refusal from that runner. Set `PUBLIC` and `PRIVATE` to
   known existing public and private GHCR repository paths, with valid tags in
   `PUBLIC_TAG` and `PRIVATE_TAG` and their corresponding manifest digests
   (including `sha256:`) in `PUBLIC_DIGEST` and `PRIVATE_DIGEST`. Confirm the private reference independently
   with the existing authenticated direct workflow. Disable command tracing.
   The first request controls for a broken GHCR path. Only an upstream 401
   or 403 counts as refusal on these anonymous requests. A missing reference,
   throttling, timeout or other upstream error fails the probe.

   ```bash
   set -euo pipefail
   set +x
   status_code() {
     curl -q -s --max-time 120 -o /dev/null -w '%{http_code}' "http://$CACHE:5001/v2/ghcr/$1/manifests/$2"
   }
   public_tag=$(status_code "$PUBLIC" "$PUBLIC_TAG")
   test "$public_tag" = 200
   public_digest=$(status_code "$PUBLIC" "$PUBLIC_DIGEST")
   test "$public_digest" = 200
   private_tag=$(status_code "$PRIVATE" "$PRIVATE_TAG")
   test "$private_tag" = 403
   private_digest=$(status_code "$PRIVATE" "$PRIVATE_DIGEST")
   test "$private_digest" = 403
   printf 'public tag/digest %s/%s, private tag/digest %s/%s\n' \
     "$public_tag" "$public_digest" "$private_tag" "$private_digest"
   ```

   Check a public Hub and Quay
   pull, a builder read, refusal of writes, and a denied connection from an
   ordinary runner. Share only sanitized status codes and boolean results.
   Hold daemon rollout until all probes pass.

## Rollback

Keep clients on the origins. Revert the cache and client policy changes through
Flux. The retained PV and dataset need separate operator cleanup. Check that
no pod uses the export before removing the share or reclaiming the dataset.
