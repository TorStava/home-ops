# Fleet status page (design)

Status: **design, for review**. No manifests yet. Written Mon 30 Nov 2026.

The workstation builds one self-contained HTML page about the work its agents are doing: open items, pull
requests, timers, branches. It has inline CSS and a little inline JavaScript, and loads no external font or
script. Today it goes to Nextcloud, whose viewer blocks the script. This design hosts the page in the cluster,
so Tor can open it on a phone, from home or away.

The page lists private work details, so **every path that reads the page goes through Authentik**. The one way to
change it is a LAN-only upload endpoint that needs a token.

## Shape

```
phone ─▶ Cloudflare tunnel ─▶ gateway external ─▶ authentik embedded outpost ─▶ fleet-status :8080  (read, GET)
                                                     (proxy provider, Operators)        │
                                                                                         ▼ emptyDir /srv/www
workstation (LAN) ─▶ gateway internal ─▶ HTTPRoute fleet-push ───────────────▶ fleet-status :8081  (write, PUT + token)
```

## (a) Where it lives

- `kubernetes/apps/self-hosted/fleet-status/`, laid out like `gods-eye-view`: a `ks.yaml` (dependsOn
  `security/authentik`, the `gatus/external` component), and `app/` with an app-template HelmRelease, an
  ExternalSecret, two HTTPRoutes and a CiliumNetworkPolicy.
- Read hostname `fleet.${SECRET_DOMAIN}`. `status.` is taken: Gatus serves it.
- Upload hostname `fleet-push.${SECRET_DOMAIN}`, on the internal gateway only.
- Image: `nginxinc/nginx-unprivileged`, pinned by tag and digest under the usual Renovate rules. It runs as a
  non-root user with a read-only root filesystem, with `/tmp` and the content directory on an emptyDir. The stock
  build includes the DAV module, which handles `PUT`. Phase 2 checks this with `nginx -V` on the pinned image.
- A homepage annotation on the read route (group Tools).

## (b) Reading the page: Authentik in front, no other path

- **HTTPRoute `fleet-status`** on the `external` gateway (`https`). Its only backend is
  `ak-outpost-authentik-embedded-outpost:9000`, exactly as `gods-eye-view` does, with the existing
  ReferenceGrant `self-hosted-httproute-ref-authentik-outpost`. One new line in
  `scripts/external-routes.allowlist`.
- **Authentik blueprint `apps/fleet-status.yaml`**: a proxy provider (mode `proxy`,
  `external_host https://fleet.${SECRET_DOMAIN}`,
  `internal_host http://fleet-status.self-hosted.svc.cluster.local:8080`). The application is bound to
  **Operators** only, the same as Grafana and gods-eye. It goes in the `authentik-blueprints` ConfigMap, with a
  meta-apply plus one provider line in `outposts.yaml`. The login has MFA (`login-security.yaml`). Proxy
  providers have no client secret to keep, because Authentik manages them.
- Why a proxy provider and not forward-auth: the repo already runs this pattern (gods-eye-view), and the outpost
  is the route's only backend. With forward-auth, the gateway would call Authentik and then route to the app
  itself, so one wrong filter would put the app on the internet unprotected.
- **CiliumNetworkPolicy** on the pod, with ingress default-deny:
  - `:8080` is open only to the Authentik server pods in `security`, which run the embedded outpost.
  - `:8081` is open only to the internal gateway's Envoy (Cilium identity `ingress`).
  - Nothing else in the cluster can reach either port, so no pod can bypass Authentik or reach the upload port
    directly. This is tighter than gods-eye-view. Phase 2 tests it from a debug pod: it must be refused.
- The read server answers only `GET`/`HEAD`, and only for `/` (the page). Response headers:
  - `Cache-Control: no-store`
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: no-referrer`
  - `Content-Security-Policy: default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline';
    img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`

  The page can also carry a `<meta>` CSP that pins its own script by hash. The browser applies both policies,
  which narrows `script-src` further.
- Before the first upload, the read server shows a small placeholder ("No page yet") from a ConfigMap.
- Gatus checks `fleet.` from outside, like every route through the outpost: unauthenticated, it ends on the
  Authentik login page.

## (c) Getting the page into the cluster: a push over the LAN

**Pick: the workstation `PUT`s the page to a second nginx server block on `:8081`, reached only through the
internal gateway, with a bearer token.**

- **HTTPRoute `fleet-push`** on the `internal` gateway (`https`), hostname `fleet-push.${SECRET_DOMAIN}`,
  backend: Service port `push` (8081). The internal gateway has a LAN address only. Nothing on the WAN forwards
  to it, and the tunnel goes only to the external gateway, which has no route for this name, so a request
  through Cloudflare gets 404. External-dns publishes internal routes to Pi-hole only, so the name has no public
  DNS record. The internal gateway's TLS listener serves the cluster's wildcard certificate, so the token never
  crosses the LAN in clear text.
- **The push server does one thing.** `location = /fleet-status.html` accepts only `PUT`
  (`dav_methods PUT`, `limit_except PUT { deny all; }`). Every other path or method gets 404 or 405, `GET`
  included: the LAN can write the page but never read it this way. The request needs
  `Authorization: Bearer <token>` (otherwise 401). Further limits:
  - request body at most 1 MB (the page is about 100 KB);
  - `limit_req` of a few requests per second;
  - the access log has no Authorization header.
- **Atomic replace.** nginx writes the request body to `client_body_temp_path`, on the same emptyDir, and then
  renames it over the page, so a reader never sees half a page.
- **The token** is 32 random bytes from the workstation, kept in two places:
  - in its secrets directory (mode 600);
  - in Bitwarden Secrets Manager as the secret `fleet-status`, a JSON value `{"PUSH_TOKEN": "…"}`, read by
    the ExternalSecret through `dataFrom.extract`, like `gods-eye-view` (this provider ignores
    `remoteRef.property`).

  The ExternalSecret template writes a small nginx `map` snippet. nginx includes it from a read-only Secret
  mount, so the token is never in git, in an env var or in the nginx config. Reloader restarts the pod
  when the token changes.

  nginx compares the token as an exact string, not in constant time. With a 256-bit random token, on the LAN,
  behind a rate limit, that is acceptable.
- **Storage: emptyDir, not a PVC.** The page is derived data. It is rebuilt in full on every fleet event, and
  by a 15-minute timer on the workstation, which also keeps the page's relative ages fresh. After a pod restart,
  the page comes back within 15 minutes and shows the placeholder until then. So there is nothing to back up
  (no VolSync), no volume to bind, and no state to migrate. If the placeholder gap turns out to matter, switching
  to a 64 Mi PVC changes one `persistence` block.

### Options not picked

- **Pull from Nextcloud.** The cluster would need a Nextcloud app password, and app passwords open the whole
  account, not one folder. It would also need a poller and a schedule, and Nextcloud is outside the cluster. The
  credential is broader and there are more moving parts.
- **`kubectl apply` a ConfigMap from the workstation.** This needs a Kubernetes API credential that a timer
  uses unattended, and an object that lives outside git. Every fleet event would also write a revision to etcd,
  and a ConfigMap is capped at 1 MiB.
- **Upload through the tunnel** (with an Authentik service account or a token header). That would put a write
  endpoint on the internet. The workstation is on the LAN, so it has no need for one.
- **Caddy instead of nginx.** The stock Caddy image has no `PUT`; it would need a custom build with the WebDAV
  plugin.

## (d) The client

The workstation's status tool gets a second upload target, separate from its Nextcloud upload. The client lives
outside this repo. The contract with this repo is:

```
PUT https://fleet-push.<domain>/fleet-status.html
Authorization: Bearer <token>
Content-Type: text/html; charset=utf-8
→ 201 or 204 on success, 401 wrong token, 413 too large, 404/405 anything else
```

If one target fails, the other still runs, and each failure is reported on its own.

## (e) The credential

One new credential: the push token (no expiry; rotated by hand). It is written in the workstation's credentials
register, outside this repo. To rotate it:

1. Write a new random value to the token file and to the Bitwarden secret.
2. Wait for the ExternalSecret to refresh (5 minutes) and Reloader to restart the pod.
3. Run one upload.

Between the two writes, pushes get 401. The page then stays one version old until the next push.

## Phase 2 checks

- `flux-local` and a server dry run of the new kustomization.
- `scripts/check-authentik-blueprints.py` and `scripts/check-external-routes.py`.
- Live, after the merge:
  - `fleet.` without a session goes to the Authentik login.
  - A user outside Operators is refused.
  - `fleet-push.` through Cloudflare gets 404.
  - On the LAN, `GET` on `fleet-push.` gets 405, a `PUT` with no token or a wrong one gets 401, and the right
    token gets 201 or 204.
  - A debug pod in `self-hosted` cannot connect to either port.
  - `ui-check` of the page at phone width.
