# Registry pull-through cache

The `registry-cache` Deployment in `kube-system` provides node-local mirrors for Docker Hub, GHCR and Quay. The three instances listen on node loopback ports 5001, 5002 and 5003 respectively. There is no Kubernetes Service or public route. Distribution fetches public content anonymously and uses the upstream registry's blob redirects. Talos retains the default HTTPS endpoint for each registry, including the existing Docker Hub origin credentials.

## Docker runners

Rootless Docker uses the `dockerhub-mirror` ClusterIP Service in `kube-system` on TCP 5000 for public Hub pulls. The daemon names it by its full DNS name (`dockerhub-mirror.kube-system.svc.cluster.local`): RootlessKit writes its own `/etc/resolv.conf` without the pod's search domains, so a short name does not resolve and Docker silently pulls from the origin. Its Distribution pod uses pod networking. Cilium limits pod ingress to runner-labeled pods in `actions-runners-docker`, where every Docker scale set runs (slot 2 included). Paths outside pod policy are trusted: with Cilium's default `allow-localhost`, the node, `hostNetwork` pods, `kubectl port-forward` and the API server's service proxy can also reach it. Ordinary runners in `actions-runners` have no Docker daemon and reach Hub directly. Mirror egress is limited to cluster DNS and the Hub registry, token service and blob CDNs over HTTPS. The upstreams use the existing `RUNNERS_CACHE_DOCKER_DOMAIN`, `RUNNERS_CACHE_AUTH_DOMAIN`, `RUNNERS_DOCKER_CDN_DOMAIN` and `RUNNERS_DOCKER_LEGACY_CDN_DOMAIN` keys.

Warm digest pulls make no upstream request, and tag checks use `HEAD`, which Hub does not count as a pull. Cold pulls still count against Hub's anonymous limit, shared with every other client on the node's public address. Docker retains the HTTPS origin as fallback. Use the direct Hub registry API for authenticated pulls and keep credentials off the HTTP Service. The [runner image cache](runbooks/runner-cache.md) continues to serve MCR and explicitly prefixed pulls with its per-read upstream check.

This mirror has no per-read check: a cached digest stays available for up to 72 hours after an upstream takedown or visibility change, and while Hub is down. Tag references fall back to the cached tag on any upstream error (404 after a takedown, 401 after a visibility change, 429 or an outage), so the 72-hour window covers tags as well as digests. [ADR 0013](adr/0013-runner-dockerhub-mirror.md) records why that is acceptable and limits the mirror to Docker runners.

The cause of the rate-limit errors on the earlier Zot path was not established (see the ADR). Treat the budget check below as the test of this change.

### Storage

The cache is on the builders disk at `/var/mnt/builders/dockerhub-mirror`, not on the system disk that etcd shares (#1703). The pod has `nodeSelector` `builders-disk: "true"`, and its `hostPath` volume is `/var/mnt/builders/dockerhub-mirror` with type `Directory`. That subfolder exists only on the mounted builders disk (the bare mount point can exist empty on the system disk), so a missing disk fails the pod instead of filling the system disk. Create the folder once on the verified mount before the first rollout (from a root pod that mounts `/var/mnt/builders`: `mkdir -p /disk/dockerhub-mirror`). The init container `prepare-disk` only gives it to the registry user (1000). It needs `FOWNER` as well as `CHOWN`: from the second start on the folder belongs to 1000, and its `chmod` would otherwise fail and leave the pod in `Init:CrashLoopBackOff`. The cache survives pod restarts.

Distribution has no size-based cleanup. Each manifest and blob expires 72 hours after it was cached, with deletion enabled. Writes are not bounded by the pod's ephemeral-storage limit, so the builders disk alerts (`BuildersDiskSpaceHigh`, `BuildersDiskSpaceCritical` and the inode pair, see [Builders disk](actions-runners.md#builders-disk-hostdisk)) are the size bound. When one fires, check the folder's size with `du -sh` from a root pod that mounts `/var/mnt/builders`, then purge the mirror as below or shorten `ttl` in `config.yaml`.

### Purge the Docker Hub mirror

To withdraw content at once (a takedown, a bad image or a full disk), scale the Deployment to zero, delete the cache folder's contents from a root pod that mounts `/var/mnt/builders`, then scale it back to one. Use `flux suspend kustomization dockerhub-mirror -n kube-system` first and `flux resume` afterwards so Flux does not restore the replica mid-purge. To drop one repository, delete `docker/registry/v2/repositories/<namespace>/<name>` instead; unreferenced blobs then expire with the TTL. Runner pulls fall back to the Hub origin while the mirror is down.

### Verify a runner pull

After Flux reconciles, check that the new Deployment is ready and that the system disk's write rate does not rise during a cold pull. Start a fresh Docker runner job on the affected scale set and set `POD` to its pod name. Set `IMAGE` to a public Hub image of at least 100 MB pinned to a platform digest and absent from the mirror. Use its normal Hub reference so the pull exercises daemon mirror selection.

```sh
kubectl -n kube-system rollout status deploy/dockerhub-mirror --timeout=5m
kubectl -n kube-system rollout restart deploy/dockerhub-mirror  # second start: prepare-disk must pass on an existing folder
kubectl -n kube-system rollout status deploy/dockerhub-mirror --timeout=5m
kubectl -n actions-runners-docker exec "$POD" -c runner -- docker info --format '{{json .RegistryConfig.Mirrors}}'
kubectl -n actions-runners-docker exec "$POD" -c runner -- docker pull "$IMAGE"
kubectl -n kube-system logs deploy/dockerhub-mirror -c registry --since=5m
```

Confirm that Docker lists the `dockerhub-mirror` Service and that its logs show successful manifest and blob requests matching the pull. A successful pull alone can come from the origin. Compare the digest and repeat from a second fresh daemon to exercise the warm cache. From a pod in another namespace, and from a pod in `actions-runners`, resolve the Service and verify that a request to `/v2/` times out.

During the cold pull, watch the node's disk writes in Grafana or Prometheus: `rate(node_disk_written_bytes_total[1m])` for the system disk should stay at its idle level, while the builders disk takes the layer bytes. Check etcd's WAL fsync p99 (`histogram_quantile(0.99, rate(etcd_disk_wal_fsync_duration_seconds_bucket[5m]))`) for the same window.

### Check the rate-limit budget

Hub reports the anonymous budget of the caller's address in `ratelimit-remaining` on a `HEAD` request, which does not use the budget. In the operator shell set `DOCKER`, `AUTH` and `REGISTRY` to the values of `RUNNERS_DOCKER_DOMAIN`, `RUNNERS_CACHE_AUTH_DOMAIN` and `RUNNERS_CACHE_DOCKER_DOMAIN`. The runner pod shares the node's public address with the mirror. Read the budget before and after the cold pull, after the warm pull, and once more after the affected Docker CI leg has rerun:

```sh
budget() {
  kubectl -n actions-runners-docker exec "$POD" -c runner -- sh -c '
    token=$(curl -fsS "https://$2/token?service=registry.$1&scope=repository:ratelimitpreview/test:pull" |
      sed -E "s/.*\"token\":\"([^\"]+)\".*/\1/")
    curl -fsSI -H "Authorization: Bearer $token" "https://$3/v2/ratelimitpreview/test/manifests/latest" |
      grep -i "^ratelimit"' sh "$DOCKER" "$AUTH" "$REGISTRY"
}
budget
```

Expect the cold pull to use a pull or two (manifest `GET` requests) and the warm pull none. Then confirm the rerun CI leg has no `toomanyrequests` or `429` lines (`gh run view <run-id> --log | grep -Ei 'toomanyrequests|429'`). If the budget still runs out, capture the mirror logs and the remaining count before changing anything else.

For rollback, restore the previous runner daemon configuration in Git so new runner pods use the Zot mirror for Hub. Let active jobs finish and Flux reconcile the revert before removing the Distribution Deployment and its policies. Then delete `/var/mnt/builders/dockerhub-mirror` from a root pod.

### Amazon ECR Public mirror

ECR Public limits anonymous data transfer per source address. The `Data limit exceeded` failures in #1886 (`public.ecr.aws/docker/library/postgres:17-alpine` as a `services:` image) came from a job on GitHub-hosted `ubuntu-latest` runners, whose shared address pool hit the limit; no in-cluster job pulled from ECR Public then. This mirror lets such a job move to the Docker runners (`k3s-runner-4-docker`) without hitting the same limit from the node's single address. A job that stays GitHub-hosted does not use it. The `ecrpublic-mirror` Service in `kube-system` (TCP 5000) is a second anonymous Distribution cache, built like the Hub mirror: same Cilium ingress (Docker runner pods only), 72-hour TTL, builders-disk storage in `/var/mnt/builders/ecrpublic-mirror`, egress limited to cluster DNS, the registry (`${RUNNERS_ECR_PUBLIC_DOMAIN}`) and its blob host (`${RUNNERS_ECR_PUBLIC_BLOB_DOMAIN}`, one exact name, not a CloudFront wildcard). Find the blob host before the first rollout: request a layer blob from the registry's `/v2/<repo>/blobs/<digest>` with `curl -IL` from a build host and take the host of the final redirect. Keep both names in the store, never in git. The Docker runner egress policy allows the same two names, so the origin works as fallback when the mirror is down.

Docker's `--registry-mirror` only covers Hub, so the daemon uses the containerd image store's `~/.config/docker/certs.d/${RUNNERS_ECR_PUBLIC_DOMAIN}/hosts.toml` (written by the same startup command as the MCR one) to try the mirror first and fall back to the HTTPS origin. Workflows keep their image names. The same trust trade-off as [ADR 0013](adr/0013-runner-dockerhub-mirror.md) applies ([ADR 0014](adr/0014-runner-ecr-public-mirror.md)). Cold pulls still count against the anonymous limit; warm digests do not. Purge and storage follow the Hub steps with `ecrpublic-mirror` in place of `dockerhub-mirror` (create `/var/mnt/builders/ecrpublic-mirror` on the verified mount before the first rollout). Do not use the Hub verification as is: `docker info` lists only `--registry-mirror` entries, never this mirror, and a pull that falls back to the origin looks like a success. Verify with a fresh Docker runner:

1. Read `~/.config/docker/certs.d/<registry>/hosts.toml` in the `dind` container: it must name the mirror Service.
2. Pull `<registry>/docker/library/postgres:17-alpine` and confirm the mirror logs (`kubectl -n kube-system logs deploy/ecrpublic-mirror`) show manifest and blob requests.
3. `du -sh /var/mnt/builders/ecrpublic-mirror` (root pod on the builders disk) grows after the cold pull; a second pull on a fresh daemon adds nothing.
4. `kubectl -n kube-system rollout restart deploy/ecrpublic-mirror` reaches Ready (not `Init:CrashLoopBackOff`).
5. A pod in another namespace cannot reach the Service on TCP 5000.

For rollback, revert the `hosts.toml` and `insecure-registries` lines in the docker-source HelmRelease and let the runner pods cycle (active jobs finish first). Then remove the `ecrpublic-mirror` Deployment and its policies through Flux, and delete `/var/mnt/builders/ecrpublic-mirror` from a root pod.

## Node cache rollout and rollback

1. After merge, wait for Flux to reconcile the Deployment and verify that it is ready with `kubectl -n kube-system rollout status deploy/registry-cache --timeout=5m`.
2. From an operator checkout with Talos credentials, run `task talos:generate-config` and then `task talos:apply-node IP=192.0.2.10 MODE=no-reboot`. Replace the documentation address with the node address. If Talos rejects the no-reboot apply, schedule a maintenance window before using the default apply mode.
3. Verify both pull paths below. To undo the Talos change, remove the `registry-mirrors.yaml` entry from `talos/talconfig.yaml` in the operator checkout, regenerate, and apply again. Talos will use the origins directly while the cache workload is removed through Flux.

## Verify a warm pull

Choose a small public image pinned to a platform digest that the cluster does not use. Set `IMAGE` to that full reference and `CACHE` to `dockerhub`, `ghcr` or `quay` as appropriate. The image must contain `/bin/sh`.

```sh
kubectl -n kube-system run registry-cache-check --image="$IMAGE" --image-pull-policy=Always --restart=Never --command -- /bin/sh -c true
kubectl -n kube-system wait --for=jsonpath='{.status.phase}'=Succeeded pod/registry-cache-check --timeout=2m
kubectl -n kube-system delete pod registry-cache-check
talosctl --nodes 192.0.2.10 image remove "$IMAGE"
kubectl -n kube-system run registry-cache-check --image="$IMAGE" --image-pull-policy=Always --restart=Never --command -- /bin/sh -c true
kubectl -n kube-system wait --for=jsonpath='{.status.phase}'=Succeeded pod/registry-cache-check --timeout=2m
kubectl -n kube-system logs deploy/registry-cache -c "$CACHE" --since=5m
kubectl -n kube-system delete pod registry-cache-check
```

Confirm that the logs show successful manifest requests on both pulls. If containerd still has the blobs, it may skip fetching them on the second pod. To prove that the registry can serve warm blobs, use a client with an empty local content store on each pull and compare the results by digest with mirror egress blocked for the second pull in a test environment.

## Verify origin fallback

In a maintenance window, suspend the Flux Kustomization and scale the cache down.

```sh
flux suspend kustomization registry-cache -n kube-system
kubectl -n kube-system scale deploy/registry-cache --replicas=0
kubectl -n kube-system wait --for=delete pod -l app.kubernetes.io/name=registry-cache --timeout=2m
```

Run the pod check with a different public image digest that has never been pulled on the node. A successful pull with all three loopback listeners down confirms origin fallback. Delete the test pod and restore the Deployment after the check.

```sh
flux resume kustomization registry-cache -n kube-system
kubectl -n kube-system rollout status deploy/registry-cache --timeout=5m
```

## Storage and logs

This section covers the node cache (`registry-cache`); the Docker runners' mirror is under [Storage](#storage). Each node cache instance has a 4 GiB disk-backed `emptyDir`. Kubelet can evict the pod when a volume exceeds its threshold. Distribution expires cached manifests and blobs after seven days with deletion enabled. A pod replacement, including a rollout, starts with empty caches. If disk use causes repeated eviction, confirm the reason in pod events before adjusting the limits.

Use `kubectl -n kube-system logs deploy/registry-cache -c "$CACHE"` to inspect the selected upstream's JSON request logs. Share only sanitized excerpts.

[ADR 0005](adr/0005-registry-pull-through-cache.md)
