# Immich direct upload (photos-direct)

A second address for Immich, `photos-direct.<domain>`, that does not go through Cloudflare, so the Immich phone app
can upload videos over 100 MB from outside the home without a VPN. Added Sun 29 Nov 2026.

## Why

Immich is normally reached at `photos.<domain>` through Cloudflare. Cloudflare refuses any request body over
100 MB with `413 Payload Too Large`, so a long video from the phone fails to upload. (Tested: 110 MB gets 413 via
Cloudflare.) The usual way around it, a VPN, is not possible on the phone that needs it.

## How it works

```
phone ──https──▶ home public IP :443 ──router port-forward──▶ gateway "direct" 192.168.1.7:443 (Envoy)
                                                                 └─ HTTPRoute photos-direct ─▶ immich-server:2283
```

- **Gateway `direct`** (`kubernetes/apps/kube-system/cilium/gateway/direct.yaml`), on its own LAN IP, 192.168.1.7:
  - It has one listener: HTTPS on 443, hostname `photos-direct.<domain>`, the same wildcard certificate as the
    other gateways.
  - It takes routes only from the namespace `immich-direct`.
  - It has no port 80.
- **The router forwards WAN TCP 443 to 192.168.1.7 and nothing else.** Never forward to the external gateway
  (192.168.1.9): it routes by Host header to every external app, so a forward there would expose all of them
  without Cloudflare.
- **HTTPRoute `photos-direct`** (`kubernetes/apps/immich-direct/photos-direct/app/httproute.yaml`) is the only
  route in that namespace. It sends only these to `immich-server`, and everything else gets 404:
  - `/.well-known/immich`, which the app uses to find the server;
  - `/api`, which covers uploads, sync, thumbnails, the websocket, and the OAuth login calls.

  The web UI is not served here. Use `photos.<domain>` in a browser.
- **ReferenceGrant** (`kubernetes/apps/self-hosted/immich/immich/referencegrant.yaml`) lets routes from
  `immich-direct` reach the Service `immich-server` and no other Service in `self-hosted`.
- **DNS:**
  - **Public:** an A record `photos-direct` → the home public IP, DNS only (not proxied). It is the DNSEndpoint
    `photos-direct` in `immich-direct`, and the existing `cloudflare-dns` external-dns writes it, as it writes the
    others.
  - **Dynamic address:** the home line is a residential connection with a dynamic address, so the address is not
    in git. Flux creates the DNSEndpoint once with a placeholder (192.0.2.1) and never overwrites it. The CronJob
    `photos-direct-ddns` runs `ddns.sh` every 5 minutes: it asks Cloudflare (`1.1.1.1/cdn-cgi/trace`) for the
    address the cluster's traffic leaves from, checks that it is a public IPv4 address, and patches the
    DNSEndpoint only when the address changed. Its token may only get and patch that one object, and a
    ValidatingAdmissionPolicy (`validatingadmissionpolicy.yaml`) lets that patch change only the record's target,
    to one IPv4 address. Any other change from the job's token is refused: another name, more records, proxied on,
    or a new TTL.
  - **Editing the record later:** Flux creates the DNSEndpoint once and never applies a later git edit to it
    (`IfNotPresent`), so a change to its TTL, proxied setting or name does not reach the cluster on its own. To
    apply one, merge it, then delete the object and let Flux create it again from the new revision:

    ```
    kubectl -n immich-direct delete dnsendpoint photos-direct
    flux reconcile kustomization photos-direct -n immich-direct --with-source
    kubectl -n immich-direct get dnsendpoint photos-direct -o yaml
    ```

    Keep `--with-source`: without it, Flux may still be on the old revision, recreate the old object, and from then
    on skip the edit without an error. The last command shows whether the edit landed.

    The public record then holds the placeholder (or is briefly gone) until the next DDNS run, at most about
    5 minutes.
  - **At home:** Pi-hole answers `photos-direct` with the gateway (192.168.1.7) directly, through
    pihole-external-dns and the gateway's `direct.<domain>` name.
- **Share links** keep using `photos.<domain>` through Cloudflare: Immich's `externalDomain` is unchanged.

The isolation was tested on the LAN with a copy of this gateway, before the port-forward existed:
- A request with any other Host header gets 404.
- A TLS handshake with any other name, or with no name at all, is reset.
- A route from another namespace is refused (`NotAllowedByListeners`).
- A backend other than `immich-server` is refused (`RefNotPermitted`).

## What it exposes

- **The home public IP is in public DNS.** Anyone who looks up `photos-direct.<domain>` learns it, and it is
  tied to the domain.
- **WAN port 443 reaches Envoy on 192.168.1.7.** Behind it is only the Immich API: no other app, and not the
  Immich web UI.
- **No Cloudflare protection on this path.** There is no WAF, no bot or DDoS filtering and no rate limiting at
  the edge. TLS ends at the cluster's Envoy.
- **What an unauthenticated caller can reach** is the same Immich API that is public through Cloudflare today:
  - server info, ping and features;
  - the OAuth start and callback;
  - shared-link access, which needs the link's key.

  Everything else answers 401. Keep Immich up to date; Renovate opens the updates.

## Authentication

- **Password login is off** (`passwordLogin.enabled: false` in the HelmRelease). `POST /api/auth/login` answers
  `401 Password login has been disabled`, so there is no password form to guess at. Immich has no login rate
  limit of its own.
- **The only way in is OAuth via authentik** (PKCE). authentik:
  - requires MFA, and makes a user without a device set one up;
  - locks a username after repeated failures (reputation policy);
  - allows Immich only to the Guests group and has no self-enrollment.

  Immich's `autoRegister` therefore only creates accounts for people Tor already added in authentik.
- **The app's OAuth redirect is `app.immich:///oauth-callback`.** It is the same for any server address, and the
  authentik blueprint already allows it, so login via photos-direct needs no new redirect URI.
- **Other credentials the API accepts** are session tokens, API keys and share-link keys. All are long and random.

## Limits on this path

| Layer | Limit |
|---|---|
| Cloudflare | Not in the path, so its 100 MB limit does not apply. |
| Envoy (Cilium gateway) | No body size limit. The route timeouts are 0s, so there is no cap on how long a request may take. The stream idle timeout is 5 minutes: Envoy closes an upload only if no bytes move for 5 minutes. |
| Immich | Server request timeout is 24 h. No upload size limit. |

Tested through the copy of the gateway, before the port-forward existed:
- 110 MB to `/api/assets` without login gets 401, not 413.
- 2 GiB throttled to about 6 MB/s takes over 5 minutes and arrives complete.

A 2 GB video on a 1 MB/s uplink takes about 35 minutes, well inside the limits.

## Monitoring

- **Gatus** (`gatus.yaml`):
  - `photos-direct` (internal group): the whole path at home, from Pi-hole through TLS and the route to Immich,
    via `/api/server/ping`.
  - `photos-direct-dns` (external group): the public record exists at 1.1.1.1 and is no longer the placeholder.

  The public path itself (internet → router → gateway) is checked once by hand after the port-forward. Checking it
  from inside the cluster would need the router to loop traffic back to its own WAN address.
- **Metrics:** Envoy metrics for this gateway are in Prometheus, under the cluster
  `kube-system/cilium-gateway-direct/self-hosted_immich-server_2283` (`envoy_cluster_*`). Hubble's HTTP flow
  metrics cover it the same way as the other gateways.
- **Logs:**
  - **The gateway's access log** (see the next section): which client address sent each request, in Loki.
  - Immich's own logs, in Loki as before.
  - The DDNS job's logs: namespace `immich-direct`. A run that still fails after two retries fires `KubeJobFailed`. The job never logs the
    address.

## Access log (which client sent what)

This gateway is the one path that skips Cloudflare, so Cloudflare's logs do not show who connects. The gateway writes
its own access log: one JSON line per request, only for this gateway (external and internal write none).

- **How:** the gateway has its own GatewayClass, `cilium-direct`, which points at the `CiliumGatewayClassConfig`
  `direct` (`kubernetes/apps/kube-system/cilium/gateway/direct-class.yaml`). Cilium takes access-log settings from the
  class, not from one Gateway, which is why `direct` has a class of its own. Envoy writes the line to the stdout of the
  `cilium-envoy` pod in `kube-system`. Alloy picks it up like any pod log and gives it the stream label
  `log_stream="direct-gateway-access"` (`loki.process "pods"` in the Alloy config). Loki keeps that stream **30 days**
  (`retention_stream` in the Loki HelmRelease); everything else is kept 90 days (`docs/logs.md`).
- **Fields:** `time`, `client_ip`, `method`, `path`, `status`, `bytes_in`, `bytes_out`, `duration_ms`, `user_agent`,
  `gateway`. `bytes_in` is the size of the request body and `bytes_out` the size of the response body (headers are not counted, so a plain GET has `bytes_in` 0).
- **What it holds:** requests that reach HTTP. A TLS connection with another name than `photos-direct.<domain>`, or
  with no name (a scanner going by IP), is closed before HTTP and leaves no line, so the log and the 401/404 alert
  only see clients that know the name.
- **What is not logged:** the query string (Immich puts keys and tokens in it for shared links: `path` is cut at the
  first `?`), the `Authorization` header, cookies and every other header. The fields are listed one by one in
  `direct-class.yaml`; a new field is a new line there, so check each addition against this list. `path` and
  `user_agent` are cut at 512 and 256 characters.
- **The client address is the real one**, not the router's or a node's. On this single-node cluster Envoy takes the
  connection on the node that received it, so nothing rewrites the source. Checked from the LAN with a request to the
  gateway: the line shows the address that sent it. Do not set `externalTrafficPolicy: Local` on the class to
  "preserve" it: the gateway Service has no Endpoints, so the L2 announcer then no longer answers for 192.168.1.7 and
  the gateway goes dark (tested). A request that comes through the router's port-forward shows the address the router
  passes on, which is the real client unless the router rewrites it; confirm this once after the forward exists, with
  a request from outside.
- **Personal data:** the client address is personal data. That is why this stream has its own, shorter retention (30
  days). Do not copy lines into issues, chat or the repo. To remove an address earlier, use the delete API
  (`docs/logs.md`, "Deleting logs"), selecting `{log_stream="direct-gateway-access"}`. Loki logs the text of every
  query and delete request it gets, so a request that names one address writes that address into Loki's own log
  (kept 90 days); prefer a query without the address and filter in Grafana.

Read it in Grafana (Explore, Loki):

```logql
# every request, newest first, as a table
{log_stream="direct-gateway-access"} | json

# which addresses sent requests in the last day, and how often
sum by (client_ip) (count_over_time({log_stream="direct-gateway-access"} | json [1d]))

# answers that are not 2xx or 3xx, per address, 1 hour
sum by (client_ip, status) (count_over_time({log_stream="direct-gateway-access"} | json | status=~"4..|5.." [1h]))

# uploads (bytes_in over 1 MB)
{log_stream="direct-gateway-access"} | json | method="POST" | bytes_in > 1000000
```

A line looks like this (address masked):

```json
{"bytes_in":0,"bytes_out":19,"client_ip":"<client-ip>","duration_ms":3,"gateway":"kube-system/direct","method":"GET","path":"/api/server/ping","status":200,"time":"2026-11-29T16:40:02.795Z","user_agent":"Immich_Android_1.2.3"}
```

**Alert:** `DirectGatewayErrorBurst` (`kubernetes/apps/observability/loki/app/rules/direct-gateway.yaml`, severity
warning) fires when one client address gets more than 30 answers with status 401 or 404 in 10 minutes. Only
`/.well-known/immich` and `/api` are routed, so many 404s mean someone is scanning, and many 401s mean guessed keys or
tokens. It goes through Alertmanager's default route (Pushover), like the other Loki rules. The alert text carries no
address: find it with the second query above. The threshold of 30 is a guess, not measured: if it fires for a known
client, look at the lines and raise the number in the rule.

**After the first rollout**, check that no line escaped the labelled stream. The gateway and Alloy are reconciled
separately and Alloy only reads its config on a restart, so lines written before Alloy runs the new config land in the
ordinary 90-day stream. This must return nothing:

```logql
{namespace="kube-system", app="cilium-envoy", log_stream=""} |= "\"gateway\":\"kube-system/direct\""
```

If it returns lines, delete them with the delete API (`docs/logs.md`, "Deleting logs") using that selector.

If the access log has to be turned off, remove the `telemetry` block from `direct-class.yaml`.

## On the phone

The family member uses their own login, as on `photos`.

1. Open the Immich app.
2. Open the profile picture (top right), then **Sign out**.
3. On the login screen, set the server URL to `https://photos-direct.<domain>`.
4. Tap **Next**, then **Login with Authentik**. Log in as usual, with the second factor.
5. Turn backup on again, if it was on.

At home this works too: Pi-hole sends the name straight to the gateway. To go back, sign out and set the server
URL to `https://photos.<domain>` again.

## Turning it off

1. **Remove the port-forward** of WAN TCP 443 on the router. This alone closes the exposure at once.
2. **Remove the public record and the gateway:** revert the PR, or delete all of these:
   - `kubernetes/apps/immich-direct/` (it also holds the cluster-wide ValidatingAdmissionPolicy
     `photos-direct-ddns`, which Flux prunes with it);
   - `kubernetes/apps/kube-system/cilium/gateway/direct.yaml` and its line in that `kustomization.yaml`;
   - `kubernetes/apps/self-hosted/immich/immich/referencegrant.yaml` and its line.

   Flux prunes the DNSEndpoint, and cloudflare-dns then deletes the public record.
3. **Delete the empty namespace by hand.** Flux never prunes namespaces here:
   `kubectl delete namespace immich-direct`.

Do not just delete the DNSEndpoint while Flux still manages it. Flux recreates it with the placeholder, and the
DDNS job then points it at the home address again.

To pause without git (after removing the port-forward), stop Flux and the job first, then delete the record:

```
flux suspend kustomization photos-direct -n immich-direct
flux suspend helmrelease photos-direct-ddns -n immich-direct
kubectl -n immich-direct patch cronjob photos-direct-ddns -p '{"spec":{"suspend":true}}'
kubectl -n immich-direct delete dnsendpoint photos-direct
```

Without the CronJob suspended, it fails every 5 minutes on the missing object and fires `KubeJobFailed`. To
resume, do it in this order. Flux recreates the record with the placeholder, and the next job run sets the
address:

```
kubectl -n immich-direct patch cronjob photos-direct-ddns -p '{"spec":{"suspend":false}}'
flux resume helmrelease photos-direct-ddns -n immich-direct
flux resume kustomization photos-direct -n immich-direct
```

Phones set to photos-direct stop uploading until their server URL is set back to `photos`.

The router's own DDNS client is an alternative to the CronJob. It would need a Cloudflare token on the router and a
record outside external-dns, which is why this setup does not use it.
