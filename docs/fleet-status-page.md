# Fleet status page

Status: design approved Mon 30 Nov 2026; manifests in `kubernetes/apps/self-hosted/fleet-status/`.

The workstation builds one self-contained HTML page about the work its agents are doing: open items, pull
requests, timers, branches. It has inline CSS and a little inline JavaScript, and loads no external font or
script. Today it goes to Nextcloud, whose viewer blocks the script. This hosts the page in the cluster, so Tor can
open it on a phone, from home or away.

The page lists private work details. **Every route to it through a gateway goes through Authentik**, and ordinary
pods cannot reach it directly. The node and the pods that run on the host network can still reach it; see
[What the network policy does not cover](#what-the-network-policy-does-not-cover). The one way to change the page
is a LAN-only upload endpoint that needs a token.

## Shape

```
phone ─▶ Cloudflare tunnel ─▶ gateway external ─▶ authentik embedded outpost ─▶ fleet-status :8080  (read, GET)
                                                     (proxy provider, Operators)        │
                                                                                         ▼ emptyDir /srv
workstation (LAN) ─▶ gateway internal ─▶ HTTPRoute fleet-push ───────────────▶ fleet-status :8081  (write, PUT + token)
```

## Where it lives

- `kubernetes/apps/self-hosted/fleet-status/`, laid out like `gods-eye-view`:
  - a `ks.yaml`, which depends on `security/authentik`;
  - `app/` with an app-template HelmRelease, an ExternalSecret, two HTTPRoutes, a CiliumNetworkPolicy, and the
    nginx config in `app/resources/`.
- Read hostname `fleet.<domain>`. `status.` is taken: Gatus serves it.
- Upload hostname `fleet-push.<domain>`, on the internal gateway only.
- Image: `nginxinc/nginx-unprivileged` (includes the DAV module, which handles `PUT`), pinned by tag and digest. It
  runs as uid 101 with a read-only root filesystem. Everything nginx writes is under `/tmp` and `/srv`, both
  emptyDirs.
- The nginx config is generated from `app/resources/nginx.conf` with Flux substitution turned off, so nginx's own
  `$variables` reach it unchanged.

## Reading the page: Authentik in front

- **HTTPRoute `fleet-status`** on the `external` gateway (`https`). Its only backend is
  `ak-outpost-authentik-embedded-outpost:9000`, the same as `gods-eye-view`, through the ReferenceGrant
  `self-hosted-httproute-ref-authentik-outpost`. It is listed in `scripts/external-routes.allowlist`.
- **Authentik blueprint `apps/fleet-status.yaml`**: a proxy provider with
  `internal_host http://fleet-status.self-hosted.svc.cluster.local:8080`. The application is bound to
  **Operators** only. It is in `outposts.yaml`, so the embedded outpost serves it.
- **How an Operators member gets in.** All three ways need membership in Operators:
  - Username and password: the second factor (MFA) is required, as `login-security.yaml` sets it.
  - The Google login: no Authentik MFA. Google's own sign-in covers it.
  - An app password sent as HTTP Basic: no MFA. The outpost accepts Basic and Bearer credentials on every proxy
    provider, and `intercept_header_auth` does not turn that off.
- **Why a proxy provider and not forward-auth:** the repo already runs this pattern (gods-eye-view), and the
  outpost is the route's only backend. With forward-auth, the gateway would call Authentik and then route to the
  app itself, so one wrong filter would put the app on the internet unprotected.
- The read server answers only `GET` and `HEAD`, and only on `/`. If no page has been uploaded since the pod
  started, it serves a placeholder. Any other method gets 403, and any other path gets 404. Every response carries
  these headers:
  - `Cache-Control: no-store`
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: no-referrer`
  - `Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline';
    img-src data:; base-uri 'none'; form-action 'none'; connect-src 'self'; frame-ancestors 'none'`
  - `connect-src 'self'` is there because the page polls its own URL every 60 s to update itself. Without it
    `default-src 'none'` blocks that fetch. It allows no other origin.
- **The page pins its own script.** The page shows PR and issue titles, and anyone can choose a title in a public
  repo. One missed escape in the generator would run script in an Operators session. So the page carries a
  `<meta http-equiv="Content-Security-Policy">` with `script-src 'sha256-…'` of its one inline script. The browser
  applies both policies, so only that exact script runs. This is a requirement on the generator, not an option.

## The network policy

`ciliumnetworkpolicy.yaml` denies ingress to the pod by default, then allows:

- `:8080` (read) only from the Authentik server pods in `security`, which run the embedded outpost;
- `:8081` (push) only from the Cilium identity `ingress`.

The kubelet probes on `:8082` come from the host, which Cilium always lets in (below).

Two limits:

- **`ingress` is all three gateways.** One Envoy serves `internal`, `external` and `direct`, and the policy cannot
  tell them apart. So two things keep the push port off the internet:
  - Only the internal gateway has a route to it. `scripts/check-external-routes.py` fails any PR that attaches a
    route to `external` without a line in the allowlist.
  - `direct` takes routes only from the `immich-direct` namespace.

  No other pod behind a gateway has a policy in this repo, so the live check "the right token gets 201/204" is the
  proof that the allow rule works.
- **What the network policy does not cover.** Cilium lets host traffic into every pod, whatever the policy says,
  because the host firewall is off (the Loki policy notes the same). The cluster has one node, so everything on the
  host network counts as host. The policy does not stop these from reading `:8080` without Authentik, or from
  reaching `:8081` (where the token is still needed):
  - the node itself;
  - any `hostNetwork` pod, such as Music Assistant in its own namespace;
  - anyone allowed to use `pods/portforward` or `services/proxy`.

  **Accepted.** Each of these is already cluster-admin, or a compromise of the node or of a host-network pod.
  Closing the gap would mean the read server checking the caller itself, for example with a secret header that the
  outpost adds: a larger design for a page that holds nothing a cluster admin cannot already see. The live checks
  below include one that shows the host path is open, so the limit is on record.

## Getting the page into the cluster: a push over the LAN

The workstation `PUT`s the page to a second nginx server, on `:8081`, which is reached only through the internal
gateway.

- **HTTPRoute `fleet-push`** on the `internal` gateway (`https`), hostname `fleet-push.<domain>`, backend Service
  port `push` (8081). The internal gateway has a LAN address only, and nothing on the WAN forwards to it. The
  tunnel goes only to the external gateway, which has no route for this name. External-dns publishes internal
  routes to Pi-hole only, so the name has no public DNS record. The gateway terminates TLS with the cluster's
  wildcard certificate, so the token does not cross the LAN in clear text.
- **The push server does one thing.** `location = /fleet-status.html` with `dav_methods PUT`:
  - any method other than `PUT` gets 405, `GET` included, so the LAN can replace the page but never read it here;
  - a request without `Authorization: Bearer <token>`, or with a wrong one, gets 401;
  - a body over 1 MB gets 413 (the page is about 100 KB);
  - any other path gets 404.

  The access log (combined format) records neither the Authorization header nor the body. There is no rate limit.
  The token's 256 random bits make guessing it hopeless on their own. (`limit_req` would not count the 401s anyway:
  `return` runs before it.)
- **Atomic replace.** nginx writes the request body to `/srv/.upload`, on the same emptyDir as the page, then
  renames it over `/srv/fleet-status.html`. A reader never sees half a page.
- **The token** is 32 random bytes, written as hex. Hex keeps `"`, `$` and `;` out of the nginx config, and costs
  no entropy even though nginx `map` compares strings without case. The token lives in two places:
  - in the workstation's secrets directory (mode 600);
  - in Bitwarden Secrets Manager as the secret `fleet-status`, a JSON value `{"PUSH_TOKEN": "…"}`, read by the
    ExternalSecret through `dataFrom.extract`.

  The ExternalSecret template writes one line, `"Bearer <token>" 1;`, as `token.map`. nginx includes the file
  from a read-only Secret mount. The token is never in git, in an env var or in the nginx config itself.
  A wrong value fails closed: nginx does not start, and nothing accepts a push.
  - A value that is not exactly 64 lowercase hex characters: the template writes a line nginx rejects
    (`[emerg] invalid number of the map parameters`). This ESO has no `fail` function. At the first start and on a
    rotation alike, the pod does not come up. The Deployment uses `Recreate`, so on a rotation the old pod is
    stopped first and does not go on taking the old token.
  - No `PUSH_TOKEN` key: the template fails. At the first start there is then no Secret, so no pod. **On a rotation
    ESO keeps the old Secret**, so the old token stays valid until the ExternalSecret error is fixed. The rotation
    steps below check for this.

  Reloader restarts the pod when the Secret changes. The HelmRelease retries its install without limit, so a first
  install that ran before the Secret existed heals by itself once the Secret arrives.
- **Storage: emptyDir, not a PVC.** The page is derived data. The workstation rebuilds it on every fleet event and
  on a 15-minute timer, which also keeps the page's relative ages fresh. After a pod restart, the placeholder
  shows for up to 15 minutes.

### Options not picked

- **Pull from Nextcloud.** The cluster would need a Nextcloud app password, and app passwords open the whole
  account, not one folder. It would also need a poller and a schedule, and Nextcloud is outside the cluster.
- **`kubectl apply` a ConfigMap from the workstation.** This needs a Kubernetes API credential that a timer
  uses unattended, and an object that lives outside git. Every fleet event would also write a revision to etcd,
  and a ConfigMap is capped at 1 MiB.
- **Upload through the tunnel.** That would put a write endpoint on the internet, and the workstation is on the
  LAN.
- **Caddy.** The stock image has no `PUT`; it would need a custom build with the WebDAV plugin.

## The client contract

```
PUT https://fleet-push.<domain>/fleet-status.html
Authorization: Bearer <token>
Content-Type: text/html; charset=utf-8
→ 201 (created) or 204 (replaced); 401 no or wrong token; 405 not PUT; 413 over 1 MB; 404 other path
```

The client:

- refuses a push URL that is not `https://`;
- refuses to send an empty or cut-off page, since a `PUT` with the right token replaces the page whatever the body;
- never prints the token;
- runs this upload separately from its Nextcloud upload, so one failing does not stop the other.

## Monitoring

Gatus checks two things:

- `fleet.` from outside. This check ends on the Authentik login page, so it proves the tunnel, the route and the
  outpost, not the pod.
- A `GET` on the push host from the LAN, which must get 405. Only the pod answers that, so this check goes red
  when the pod is down.

## Rotating the token

1. Write a new random hex value to the token file and to the Bitwarden secret.
2. Wait for the ExternalSecret to refresh (5 minutes) and Reloader to restart the pod. Check that the
   ExternalSecret reports `SecretSynced`.
3. Run one upload, and confirm it gets 201 or 204.
4. Confirm that a `PUT` with the old token gets 401. If it gets 201 or 204, the old Secret is still in use: see the
   ExternalSecret's error.

Between the two writes, pushes get 401, and the page stays one version old.

## Checks

Before merge:

- `flux-local` and a server dry run.
- `scripts/check-authentik-blueprints.py` and `scripts/check-external-routes.py`.
- `flux build` output: the nginx config in it must equal `app/resources/nginx.conf` (no variable blanked).
- The ExternalSecret template against a fake store: a good token, a short one, a non-hex one, a missing key.
- nginx in docker with the same mounts (read-only root, uid 101, tmpfs):
  - placeholder, then the page after a push;
  - every status code in the contract;
  - security headers on the read server;
  - no token in the log;
  - fails to start without `token.map`.

Before the merge: Tor creates the token, so the Secret exists when the pod is first installed.

Live, after the merge:

- `fleet.` without a session goes to the Authentik login, and a user outside Operators is refused.
- `dig @1.1.1.1 fleet-push.<domain>` returns no record.
- A request to the external gateway's address with `Host: fleet-push.<domain>` gets 404.
- On the LAN, `fleet-push.`:
  - `GET` gets 405;
  - `PUT` with no token or a wrong one gets 401;
  - `PUT` with the right token gets 201 or 204.
- A non-host debug pod in `self-hosted` cannot connect to `:8080` or `:8081`.
- `kubectl port-forward` to `:8080` does answer: the host path above, on record.
- `ui-check` of the page at phone width.
