# Registry pull-through cache

## Context

The single Talos node pulls public images from Docker Hub, GitHub Container Registry and Quay. Repeated downloads consume upstream bandwidth and rate limits. The runtime still needs to pull directly during cluster bootstrap and cache outages.

## Decision

Run CNCF Distribution in pull-through mode, with one instance per upstream in a single Deployment. Distribution supports expiry of cached manifests and blobs and gives each upstream an independent filesystem cache. Zot can proxy several upstreams in one process, but routing requests to separate upstreams would require repository prefix mappings and corresponding client rewrite rules. Spegel shares images already present on peers. With a single node there are no peers to serve an image that is missing from the node's runtime store.

The cache listens only on the node's IPv4 loopback interface. Containerd can reach it while pod networking and cluster DNS are still starting. Talos tries the mirror first and retains the original HTTPS registry as fallback. Existing Docker Hub authentication stays on the origin path. The mirrors use anonymous upstream access, and no private images or credentials are intentionally shared through them.

## Consequences

Repeated digest pulls can reuse cached content even when the upstream is unavailable. Mutable tags can require an upstream check. Cold pulls still depend on the upstream and count against its limit. Docker's blob CDN is reached through Docker Hub's registry redirects, so it needs no separate mirror.

The seven-day TTL expires cached content. Each upstream has a separate disk-backed `emptyDir` with a 4 GiB eviction threshold. Pod replacement discards all cached data, and any upstream exceeding its threshold can cause kubelet to evict the cache pod. The [operator guide](../registry-cache.md) covers rollout, verification and rollback.

[CNCF Distribution mirror documentation](https://distribution.github.io/distribution/recipes/mirror/)
