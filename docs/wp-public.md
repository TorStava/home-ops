# Public WordPress test platform

`wp-public` holds two public WordPress test stacks and their databases. Flux manages the namespace,
quota, defaults, network policies, admission and the namespace-scoped `stack-manager` account; stack
workloads and public routes are managed separately. The namespace and platform Kustomization are retained
when removed from Git, and pruning of the platform objects is disabled. Remove stacks first, then
remove the namespace and these four cluster-scoped admission policies and bindings manually: `wp-public-pod-tokens`, `wp-public-routes-gateway`, `wp-public-no-referencegrants`, and `wp-public-no-cross-namespace-routes`.

The quota permits 4 CPU and 8Gi of container limits, eight pods, six PVCs and 40Gi of storage.
Containers receive default requests and limits. LoadBalancer and NodePort Services are forbidden.
The platform stays in `flux-system`, so the shared cluster secret is not copied into the namespace.
The operator's Role follows `wp-test`. Issue a short-lived token with `kubectl -n wp-public create token
stack-manager --duration=1h` and use it in the kubeconfig described in the
[wp-test operator instructions](wp-test.md#using-the-stack-manager), setting `ns=wp-public` and replacing
the token assignment with `token=$(kubectl -n "$ns" create token stack-manager --duration=1h)`; renew it
when it expires. Replace the CA assignment with `ca=$(kubectl config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}')`. The cluster-admin kubeconfig must contain embedded CA data. Keep the token
private. No long-lived token Secret is created. The operator can read all Secrets in this namespace and exec
and port-forward into its pods. Do not put shared credentials here.

Workloads label WordPress pods `app.kubernetes.io/component: wordpress` and database pods
`app.kubernetes.io/component: database`. DNS is allowed; WordPress can reach database pods on TCP
3306, and pods can reach IPv4 internet addresses excluding private, CGNAT and link-local ranges.
The current node, pod and service networks fall inside those exclusions. Update the exclusions if
those networks change; IPv6 egress is not allowed. WordPress-labelled pods accept TCP 80 from the shared
Cilium gateway identity, which includes all Cilium gateways. Tor accepted this shared identity for the platform.
HTTPRoutes in this namespace may attach only to the external gateway listeners `https-wptest-a` and `https-wptest-b`. Admission denies routes in
other namespaces that reference these backends and denies ReferenceGrants in this namespace. Host traffic,
port-forward and service proxy bypass pod policy.

## Public hostnames and edge rules

The sites are `wptest-a` and `wptest-b` in a separate zone, `${SECRET_DOMAIN_BRTEST}` (a cluster variable the
operator adds to `cluster-secrets`). Only those two exact names exist: one gateway listener each, one
certificate for the two names (no wildcard), two tunnel ingress entries and two CNAMEs. The external-dns
domain filter lists the two names, not the zone, so it cannot touch the apex or mail records. Nothing here
creates an apex or MX/SPF/DKIM record, and there is no bucket. Routes themselves are not in Git; the
allowlist in `scripts/external-routes.allowlist` gets a line only if a route is ever committed.

Before publishing any route, enforce at the public edge a block on `/xmlrpc.php` and a per-IP limit
of 10 requests per minute on `/wp-login.php` and `/wp-admin/*`, followed by a 10-minute block. `admin-ajax.php`
and wp-cron are excluded. Cloudflare enforces them; the platform does not. `scripts/wp-public-edge` holds the
rule definitions. The order matters: `apply` comes before the routes exist, `verify` only after, because it
probes the live sites:

    export WP_PUBLIC_HOSTS="wptest-a.<zone> wptest-b.<zone>"   # exactly these two names, same zone
    scripts/wp-public-edge plan                    # print the two rules
    CLOUDFLARE_ZONE_ID=... CLOUDFLARE_API_TOKEN=... scripts/wp-public-edge apply
    # publish the routes (tunnel entries, CNAMEs), wait until the sites answer
    scripts/wp-public-edge verify                  # blocks the caller's IP for 10 minutes

The login limit counts per IP and Cloudflare data centre, not per hostname: both test hosts share one counter and
one 10 minute mitigation. `verify` therefore runs in a fixed order. (1) Baselines on both hosts, before anything is
tripped: `/wp-login.php` answers 200 and `admin-ajax.php` 200 or 400, both through Cloudflare, and `/xmlrpc.php` is
blocked (403). A failed baseline stops the run before the trip. (2) One trip, on the first host only: POSTs to
`/wp-login.php` until a Cloudflare 429 (within 14). (3) The first host's `/wp-admin/` is limited and `admin-ajax.php`
still answers as in its baseline; the second host, which got no login traffic, is limited on `/wp-admin/` too (that
shows one edge-wide counter, not an origin limiter) and its `admin-ajax.php` still answers. A bare 403, a 404, a 5xx
or a 429 without `cf-ray` counts as a failure, never as rate limiting. Run `verify` again only 10 minutes later: a
baseline that is already limited fails with that message. If `verify` fails, take the sites down
(`scale ... --replicas=0` below) and remove the routes until it passes.

`cf-ray` only proves a response crossed Cloudflare (origin responses carry it too), so `verify` proves behaviour, not
which rule answered. Rule identity is a manual go-live step, after `verify`: in the Cloudflare dashboard open
Security > Events, filter on the verify machine's IP and on the rule descriptions `wp-public: block xmlrpc` (action
block) and `wp-public: login and wp-admin limit` (action block, the rate-limit rule), and confirm both rules logged
events for the two hosts. No event for a rule means its 403 or 429 came from somewhere else: take the sites down.
Automating this needs the GraphQL analytics API and a second token scope; it was left out as too fragile for a
go-live gate.
`WP_PUBLIC_HOSTS` is required by every command; empty, missing, extra or mismatched names are refused.

`apply` replaces only the two rules it owns (by `ref`) in the zone's custom-rules and rate-limit phases and keeps
every other rule. It reads each phase first: only an HTTP 404 (no entrypoint yet) is treated as empty. Any other
read failure, or a failed write, aborts with a message and, for a failed read, without sending the PUT that would
replace the whole phase. The DNS token cannot edit WAF rules: use a token with Zone WAF edit, kept outside the repo.
Rate limiting by period and block time depends on the Cloudflare plan: a 60 s period with a 600 s block needs a
plan that allows it (the free plan allows 10 s only). The rule counts per IP and Cloudflare data centre
(`ip.src`, `cf.colo.id`), the characteristic every paid plan allows. `apply` fails with an API error if the plan
does not allow it; do not publish a route then.

Takedown: if a site is flagged or abused, `kubectl -n wp-public scale deploy <stack>-wordpress --replicas=0`
(stack-manager token) and tell Ember.

Ingress to WordPress pods comes from the shared gateway identity only (see above); this is not
external-gateway-only isolation.

The default and operator ServiceAccounts disable automatic token mounting, and admission rejects pod
requests to enable automount or project a token. Operators must not copy credentials into workload
Secrets or mount operator tokens explicitly. Any future routes to the external gateway also need the repository's
external route allowlist and review before deployment.

After merge, verify the Flux Kustomization is Ready and the namespace has baseline enforcement. From a
labelled WordPress test pod, use `kubectl exec` to verify DNS and HTTPS to a public address succeed,
while connections to the API Service, a service in another namespace and a private address time out.
Verify database connectivity, route admission and the external route. Run `wp-public-edge verify` once the routes are published; a failure means takedown until it passes. Test from separate pods for ingress; host-originated checks do not prove isolation.
