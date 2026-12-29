# ADR 0014 — ECR Public mirror for Docker runners

**Status** Accepted (home-ops#1886).

## Context

The failures in home-ops#1886 (`Data limit exceeded` from `public.ecr.aws` at "Initialize containers") came
from a `ci` job on GitHub-hosted `ubuntu-latest` runners, not from the in-cluster runners: ECR Public limits
anonymous data per source address, and that address belongs to GitHub's shared runner pool. No in-cluster
Docker job pulled from `public.ecr.aws` before this change. The mirror is wanted so that such a job can move
to the Docker runners (`k3s-runner-4-docker`) without trading GitHub's limit for one on the node's single
public address, and for future workflows with ECR Public images. On its own it does not fix a job that stays
GitHub-hosted. Docker Hub was already handled by [ADR 0013](0013-runner-dockerhub-mirror.md).

## Decision

Run `ecrpublic-mirror`, an anonymous CNCF Distribution pull-through cache in `kube-system`, and point the
rootless daemon at it for `public.ecr.aws` through a containerd `hosts.toml` (the daemon's
`--registry-mirror` is Hub-only). The origin stays as fallback (the runner egress policy allows the registry and blob host variables), so an outage of the mirror costs only the
cache. No workflow changes.

It accepts the same trade-offs as ADR 0013: no per-read upstream check, so a digest cached before a
takedown or visibility change can be served for up to 72 hours, and cached content stays available while
ECR Public is down. It is anonymous, reachable only from Docker runner pods under Cilium policy (plus the
trusted paths listed in ADR 0013), and never holds credentials. Never point another client at it without
revisiting this ADR.

## Consequences

- Blobs live on the builders disk (`/var/mnt/builders/ecrpublic-mirror`), bounded by the TTL and the
  builders disk alerts.
- Cold pulls still count against the anonymous limit.
- The registry and blob host names are `RUNNERS_ECR_PUBLIC_DOMAIN` and `RUNNERS_ECR_PUBLIC_BLOB_DOMAIN` in `cluster-secrets`; no wildcard.
- The runner pods' `insecure-registries` gains the mirror Service name.
