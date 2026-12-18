# ADR 0010 — Docker Hub mirror for Docker runners without a per-read upstream check

**Status** Accepted (home-ops#1733).

## Context

Rootless Docker in the runner pods used the [runner cache](../runbooks/runner-cache.md) (Zot behind
NGINX) on TCP 5000 as its Docker Hub mirror. The runner cache's trust boundary checks every read with
Hub: for each manifest and blob request NGINX gets a fresh anonymous pull token and sends an upstream
`HEAD` before Zot serves anything, warm content included. A denial or an outage blocks the read, so an
image whose visibility changed or that was taken down stops being served at once.

Fresh runner daemons were reported to hit Hub's anonymous rate limit on that path. The cause was not
established: no `429` appeared in the failed CI job logs searched in review, and the Zot and NGINX logs
were not captured. What the code shows:

- Zot v2.1.24 on-demand sync is sparse (it fetches only the digests a client asks for), and NGINX waits
  up to 30 minutes for a cold fill, so neither whole-index fetches nor a proxy timeout explain extra
  counted pulls.
- The per-read check contacts Hub for every warm read: one token request and one `HEAD` per manifest and
  per blob. `HEAD` requests do not count as pulls, but they add requests to the shared anonymous address.
- All egress from the node shares one public address, so the runner cache, the node's
  [registry cache](../registry-cache.md), Talos and any origin fallback draw from one anonymous budget.

The post-merge checks in the [operator guide](../registry-cache.md#docker-runners) measure that budget,
so the decision can be revisited if the limit is still reached.

## Decision

Unprefixed Docker Hub pulls from Docker runners go to a separate CNCF Distribution pull-through cache,
`dockerhub-mirror` in `kube-system`. It serves cached manifests and blobs by digest without contacting
Hub until they expire (72 hours), and checks mutable tags with a `HEAD` request. MCR pulls and explicitly
prefixed pulls (`$CACHE:5001/<registry>/…`) stay on the runner cache and keep its per-read check.

This relaxes the per-read check for unprefixed Hub content only:

- A digest cached before a takedown or a visibility change can be served to runner jobs for up to
  72 hours afterwards.
- Cached digests stay available while Hub is down.
- A tag reference falls back to the cached tag on any upstream error (404 after a takedown, 401 after a
  visibility change, 429, or an outage), so the 72-hour window covers tags as well as digests.

Why this is acceptable:

- The mirror is anonymous. It can only hold content that any anonymous client could pull from Hub at fill
  time, and it never receives or forwards credentials. Private Hub pulls go direct to the origin.
- Cilium limits pod-to-pod ingress to the Docker runner pods in `actions-runners-docker`, and the intended
  clients are CI jobs of the repositories that have a Docker scale set. Paths outside pod policy are
  trusted: the cluster keeps Cilium's `allow-localhost` default, so the node itself, every `hostNetwork`
  pod, `kubectl port-forward` and the API server's service proxy can also reach it. The same
  trusted-path note is in the
  [runner cache runbook](../runbooks/runner-cache.md#image-names-and-trust-boundary).
- A digest pin already lets any client keep and reuse content it pulled once. A runner job could
  `docker save` the same image. The window adds availability, not new access.
- Content can be withdrawn at once: the [operator guide](../registry-cache.md#purge-the-docker-hub-mirror)
  purges one repository or the whole cache. A pod restart alone keeps the cache, because it is on disk.

## Consequences

- The [runner cache trust boundary](../runbooks/runner-cache.md#image-names-and-trust-boundary) covers only prefixed and
  MCR pulls. Never point another client at `dockerhub-mirror` without revisiting this ADR.
- Blobs are stored on the builders disk, not the system disk that etcd shares (#1703). The mirror has no
  size-based cleanup. The builders disk alerts bound it, and the TTL expires unused content.
- Cold pulls still count against Hub's anonymous limit, which this mirror does not raise. Warm digest
  pulls make no upstream request.
