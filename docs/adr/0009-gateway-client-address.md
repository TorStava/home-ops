# ADR 0009 — Client addresses at the Cilium gateways

**Status** Accepted. The gateway configuration stays at zero trusted forwarded hops.

## What the gateways forward

The pinned Cilium chart defaults to `gatewayAPI.useRemoteAddress: true` and
`gatewayAPI.xffNumTrustedHops: 0`. Its generated Envoy HTTP connection manager appends
the downstream peer to `X-Forwarded-For` (XFF) and can retain values supplied by the
caller to its left. Envoy uses the connection peer as its client address and sets
`X-Envoy-External-Address` on edge requests. The backend's socket peer is the proxy.
See the [pinned chart defaults](https://github.com/cilium/cilium/blob/v1.20.4/install/kubernetes/cilium/values.yaml),
[Envoy’s request classification rules](https://www.envoyproxy.io/docs/envoy/latest/configuration/http/http_conn_man/headers#internal-and-external-requests),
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

Keep zero trusted hops. Cilium 1.20.4 configures original-IP detection for all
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

Keep [issue #1261](https://github.com/TorStava/home-ops/issues/1261) open until
the remaining deployed results are recorded there. The Cloudflare tunnel and
internal listener still need all three requests in the matrix. The external
bypass and direct LAN still need the isolated `envoy-only` request. The baseline
and combined forged-header results for those two paths came from
[PR #1574](https://github.com/TorStava/home-ops/pull/1574).

A curl matrix against the chart-pinned Cilium Envoy binary and a local echo
backend confirmed that the forged XFF address stayed in the chain while Envoy
selected the connection peer. A forged `X-Envoy-External-Address` was overwritten
on the tested edge requests. `CF-Connecting-IP` passed through as supplied,
including on a direct connection. The local tunnel case used representative
incoming headers. A separate run of the three requests below against the
chart-pinned binary with zero trusted hops selected the connection peer each
time, including when only `X-Envoy-External-Address` was supplied. The deployed
checks cover the Cloudflare edge, cluster datapath and backend interpretation.

### Deployed curl matrix

Set the HTTPS URLs and listener addresses in your local shell. Use the existing
echo route for both external requests, an operator-only probe that reports the
effective address for the internal Gateway, and the existing Immich
`/api/server/ping` route for the direct Gateway. Run the tunnel request from a
client using public DNS and run the other requests from the LAN. Use no cookies
or credentials. Keep response bodies and log lines local.

```sh
probe_listener() (
  probe_request() (
    label=$1
    shift
    status=0
    printf '\n--- %s ---\n' "$label"
    curl -q --noproxy '*' --max-time 15 -fsS \
      -A "gateway-address-check/$label" "$@" 2>&1 || status=$?
    printf '\n%s curl exit status: %s\n' "$label" "$status"
    exit "$status"
  )

  result=0
  probe_request baseline "$@" || result=$?
  probe_request forged "$@" \
    -H 'X-Forwarded-For: 192.0.2.111' \
    -H 'X-Envoy-External-Address: 192.0.2.112' \
    -H 'CF-Connecting-IP: 192.0.2.113' || result=$?
  probe_request envoy-only "$@" \
    -H 'X-Envoy-External-Address: 192.0.2.112' || result=$?
  exit "$result"
)

probe_listener "$TUNNEL_ECHO_URL"
probe_listener --resolve "$ECHO_HOST:443:$EXTERNAL_GATEWAY_IP" "$TUNNEL_ECHO_URL"
probe_listener --resolve "$INTERNAL_HOST:443:$INTERNAL_GATEWAY_IP" "$INTERNAL_PROBE_URL"
probe_listener --resolve "$DIRECT_HOST:443:$DIRECT_GATEWAY_IP" "$DIRECT_PING_URL"
```

Each host variable must match the host of its URL. With `--resolve`, curl
connects to the specified listener while preserving the hostname for TLS
verification and routing. Each invocation attempts all three requests and
returns a nonzero status if any request fails. Record the labeled curl statuses
separately. The `envoy-only` case keeps XFF absent at the client because
supplying XFF can change Envoy's
request classification and trigger edge header rewriting. An origin proxy may
add its own XFF before the request reaches Envoy.

For the tunnel check, use a known public egress address for the same IP family
as the request. Confirm that the response passed through Cloudflare and that the
echo backend handled each request before comparing the headers. For the internal
check, use a temporary operator-restricted HTTPS route bound only to the internal
Gateway. Use a probe that reports the effective address from its request handling
or access log, then remove the route after testing.

| Path | What to compare | Live result from the baseline and combined forged requests |
| --- | --- | --- |
| Cloudflare tunnel | Confirm the response came through Cloudflare. At echo, compare the rightmost XFF entry and the Envoy address header when present with the origin peer. Separately check that the Cloudflare visitor header matches the known public client address. | Pending: requires a client outside the LAN. |
| External listener bypass | If the connection is blocked, record where it stopped. If echo answers, compare the rightmost XFF entry and the Envoy address header when present with the LAN peer. Record whether the caller-supplied Cloudflare header arrived. | Reachable; both requests succeeded. Baseline XFF contained the private peer. With forged headers, the synthetic XFF prefix remained and the real peer was appended on the right; Envoy overwrote its external-address header with the private peer, and the synthetic Cloudflare header passed through. |
| Internal LAN | Compare the probe's effective address with the known LAN client address. Record any source address translation. | Pending: requires an operator-only probe. |
| Direct LAN | In the [direct access log](../immich-direct.md#access-log-which-client-sent-what), find each request by its user agent and test time. Compare `client_ip` with the known LAN client address. | Reachable; both requests succeeded. The access log recorded the private LAN peer as `client_ip` for both; forged headers had no effect. |

An echoed XFF prefix only shows header transport. Verification requires an
address selected by Envoy or by the consumer being tested. Check the effective
address in the isolated header case even when the response echoes the supplied
value. Envoy only guarantees that it sets `X-Envoy-External-Address` on edge
requests. Where an application parses forwarding headers itself, check its
effective address separately.
Record whether each probe reached its intended listener, which kind of peer the
consumer selected, and whether any synthetic value became the effective client.
Keep actual addresses and hostnames out of the results.
