# ADR 0009 — Client addresses at the Cilium gateways

**Status** Accepted. The gateway configuration stays at zero trusted forwarded hops.

## What the gateways forward

The pinned Cilium chart defaults to `gatewayAPI.useRemoteAddress: true` and
`gatewayAPI.xffNumTrustedHops: 0`. Its generated Envoy HTTP connection manager appends
the downstream peer to `X-Forwarded-For` (XFF) and can retain values supplied by the
caller to its left. Envoy uses the connection peer as its client address and sets
`X-Envoy-External-Address` on edge requests. The backend's socket peer is the proxy.
See the [pinned chart defaults](https://github.com/cilium/cilium/blob/v1.20.4/install/kubernetes/cilium/values.yaml)
and [Cilium's source IP documentation](https://docs.cilium.io/en/stable/network/servicemesh/gateway-api/gateway-api/#source-ip-visibility).

| Path | Gateway class | Address Envoy selects with zero trusted hops |
| --- | --- | --- |
| Cloudflare edge → tunnel connector → external Gateway Service | `cilium` | The peer of the origin connection, normally the tunnel connector |
| LAN → internal Gateway | `cilium` | The LAN client if its source address survives to Envoy |
| LAN or router port forward → direct Gateway | `cilium-direct` | The source address delivered by the network. The [direct access log](../immich-direct.md#access-log-which-client-sent-what) records Envoy's selected address. |

Cloudflare sends the visitor address in `CF-Connecting-IP` and can preserve an existing
XFF prefix. The in-cluster tunnel connector forwards HTTP to the external Gateway
Service. That Service is also a LoadBalancer, so the manifests give no guarantee
that a request to that listener traversed the tunnel. A direct request can carry a
caller-supplied `CF-Connecting-IP` all the way to the backend. See [Cloudflare's header reference](https://developers.cloudflare.com/fundamentals/reference/http-headers/).

## Decision

Keep the Cilium defaults. Cilium 1.20.4 configures original-IP detection for all
Gateway API listeners via the chart values. The
[`CiliumGatewayClassConfig` spec](https://github.com/cilium/cilium/blob/v1.20.4/pkg/k8s/apis/cilium.io/v2alpha1/gatewayclassconfig_types.go)
offers no per-class trusted-hop override. Increasing the global hop count would
allow direct and LAN clients to select the address Envoy trusts, and it would also
trust headers from connections that bypass the tunnel on the external listener.
The direct Gateway already has evidence of LAN source preservation with
`externalTrafficPolicy: Cluster`. See the [direct Gateway notes](../immich-direct.md#access-log-which-client-sent-what).

For direct and LAN routes, the gateway-appended rightmost XFF entry represents the
peer observed by Envoy. A backend can use it only when it knows the request came
from that gateway and parses from the trusted end of the chain. For tunnel routes,
reliable visitor attribution needs an origin reachable exclusively through the
trusted connector and a proxy or application that validates and normalizes the
Cloudflare address before passing it downstream. Until those conditions are
verified, the external gateway's trusted address is the origin peer. Treat
forwarding headers as untrusted input for security decisions.

Keycloak's `KC_PROXY_HEADERS: xforwarded` enables forwarded header parsing for the
reverse proxy. It does not authenticate the origin of the headers. Frigate uses its own
authentication and leaves the forwarded user header unmapped. Forwarded identity
and the client address are separate trust decisions.

## Verification

Live verification is pending on [issue #1261](https://github.com/TorStava/home-ops/issues/1261).

A curl matrix against the chart-pinned Cilium Envoy binary and a local echo
backend confirmed that the forged XFF address stayed in the chain while Envoy
selected the connection peer. A forged `X-Envoy-External-Address` was overwritten
on the tested edge requests. `CF-Connecting-IP` passed through as supplied,
including on a direct connection. The local tunnel case used representative incoming headers. The deployed checks
below cover the Cloudflare edge, cluster datapath and backend interpretation.

For the deployed tunnel path, the existing echo route can show the forwarded
headers. Send only synthetic headers and inspect the output locally. For the
other paths, use an operator-only backend probe where available. To verify how
an application interprets the headers, check its effective address separately.
Compare a baseline with the same request carrying a documentation IP in XFF,
`X-Envoy-External-Address` and `CF-Connecting-IP`. Check the tunnel route, internal
and direct LAN routes, and an external Gateway connection that bypasses the edge
with the correct Host and TLS name. For each, check that the forged address is
never treated as the effective client by a consumer that relies on Envoy's
selection. For the direct Gateway, also compare the access log's `client_ip`
with the known source. Record outcomes without publishing actual addresses.
