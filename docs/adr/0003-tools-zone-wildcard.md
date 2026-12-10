# Tools zone: one wildcard zone, isolation at the gateway identity

Status: accepted (Wed 9 Dec 2026, #1381, same pattern as #1355 option a).

## Context

Tor wants small one-page web tools on the cluster, one subdomain per tool, on a new public zone, plus a landing page.
New tools should need no DNS, certificate or tunnel edit. The zone sits on the Cloudflare account the existing
external-dns token already sees; per-hostname token scoping is not possible below a zone.

## Decision

- **One wildcard zone.** One wildcard certificate (DNS-01), one wildcard and one apex tunnel entry, one wildcard and
  one apex CNAME, one wildcard listener and one apex listener on the `external` gateway. A tool is a folder and a
  route; nothing at the edge changes. No mail records.
- **Isolation at the gateway identity, as for wp-public.** Every Cilium gateway shares the reserved `ingress`
  identity, so the public gateway cannot be told apart from the internal ones at the network layer. The `tools`
  namespace therefore allows ingress only from that identity (default deny otherwise), and the boundary is enforced
  at admission: the tools listeners accept routes from `tools` only; routes in `tools` may attach only to those
  listeners, with hostnames in the zone, to Services in `tools`; no cross-namespace ReferenceGrants.
- **Static pages from a ConfigMap.** The landing and links pages are rendered from `tools.yaml` by a script and
  committed; CI fails when they are stale. This replaces the idea of a `tools-site` image: the pages are a few KB, so
  no registry, build or pin flow is needed, and adding a tool is still one list entry.
- **Variable for the domain.** `SECRET_DOMAIN_TOOLS`, like the other zones, so no domain is in git.
- **A missing key fails small** (re-land of #1387 after its revert #1442, which broke shared Kustomizations). Shared
  files use `${SECRET_DOMAIN_TOOLS:-tools.invalid}`; the Certificate and DNSEndpoint live in the tools-only
  `tools-edge` Kustomization, and the gateway refers to a fixed Secret name. Only tools Kustomizations can fail, and they fail on purpose: the controller substitutes an empty string for a
  missing key, so each carries a `zone-guard.yaml` ConfigMap whose name ends in `-` when the key is empty.

## Consequences

- A wildcard certificate and record cover names that are not deployed; an unknown subdomain gets the tunnel's 404 or
  the gateway's no-route response, not a site.
- A compromised cluster admin or a Cilium host-path bypass is out of scope for the namespace policies; the namespace
  holds static sites only.
- The platform Kustomization has prune off so deleting a folder cannot silently drop the isolation.
