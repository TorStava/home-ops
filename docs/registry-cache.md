# Registry pull-through cache

The `registry-cache` Deployment in `kube-system` provides node-local mirrors for Docker Hub, GHCR and Quay. The three instances listen on node loopback ports 5001, 5002 and 5003 respectively. There is no Kubernetes Service or public route. Distribution fetches public content anonymously and uses the upstream registry's blob redirects. Talos retains the default HTTPS endpoint for each registry, including the existing Docker Hub origin credentials.

## Docker runners

Rootless Docker uses the `dockerhub-mirror` ClusterIP Service in `kube-system` on TCP 5000 for public Hub pulls. Its Distribution pod uses pod networking. Cilium allows pod ingress only from runner-labeled pods in `actions-runners` and `actions-runners-docker`, and allows mirror egress to cluster DNS and the Hub registry, token service and blob CDNs over HTTPS. The upstreams use the existing `RUNNERS_CACHE_DOCKER_DOMAIN`, `RUNNERS_CACHE_AUTH_DOMAIN`, `RUNNERS_DOCKER_CDN_DOMAIN` and `RUNNERS_DOCKER_LEGACY_CDN_DOMAIN` keys.

Repeated pulls can reuse cached content. Cold pulls and mutable tag checks can still hit Hub's anonymous rate limits. Cached digests can remain available until expiry if the upstream changes visibility. Docker retains the HTTPS origin as fallback. Use the direct Hub registry API for authenticated pulls and keep credentials off the HTTP Service. The [runner image cache](runbooks/runner-cache.md) continues to serve MCR and explicitly prefixed pulls.

### Verify a runner pull

After Flux reconciles, check that the new Deployment is ready. Start a fresh Docker runner job on the affected scale set and set `POD` to its pod name. Set `IMAGE` to a small public Hub image pinned to a platform digest and absent from the daemon. Use its normal Hub reference so the pull exercises daemon mirror selection.

```sh
kubectl -n kube-system rollout status deploy/dockerhub-mirror --timeout=5m
kubectl -n actions-runners-docker exec "$POD" -c runner -- docker info --format '{{json .RegistryConfig.Mirrors}}'
kubectl -n actions-runners-docker exec "$POD" -c runner -- docker pull "$IMAGE"
kubectl -n kube-system logs deploy/dockerhub-mirror -c registry --since=5m
```

Confirm that Docker lists the `dockerhub-mirror` Service and that its logs show successful manifest and blob requests matching the pull. A successful pull alone can come from the origin. Compare the digest and repeat from a second fresh daemon to exercise the warm cache. Retry the affected workflow once the probe passes. From a pod in another namespace, resolve the Service and verify that a request to `/v2/` times out.

For rollback, restore the previous runner daemon configuration in Git so new runner pods use the Zot mirror for Hub. Let active jobs finish and Flux reconcile the revert before removing the Distribution Deployment and its policies.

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

Each Distribution instance has a 4 GiB disk-backed `emptyDir`. Kubelet can evict the pod when a volume exceeds its threshold. Distribution expires cached manifests and blobs after seven days with deletion enabled. A pod replacement, including a rollout, starts with empty caches. If disk use causes repeated eviction, confirm the reason in pod events before adjusting the limits.

Use `kubectl -n kube-system logs deploy/registry-cache -c "$CACHE"` to inspect the selected upstream's JSON request logs. Share only sanitized excerpts.

[ADR 0005](adr/0005-registry-pull-through-cache.md)
