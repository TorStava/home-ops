# Public WordPress test platform

`wp-public` holds two public WordPress test stacks and their databases. Flux manages the namespace,
quota, defaults, network policies, admission, the namespace-scoped `stack-manager` account and both stacks.
Each site has its own Flux Kustomization and uses the same stack component, adapted from the
[wp-test stack](wp-test.md). The namespace and platform Kustomization are retained
when removed from Git, and pruning of the platform objects is disabled. Remove stacks first, then
remove the namespace and these four cluster-scoped admission policies and bindings manually: `wp-public-pod-tokens`, `wp-public-routes-gateway`, `wp-public-no-referencegrants`, and `wp-public-no-cross-namespace-routes`.

The quota permits 8 CPU and 8Gi of container limits, eight pods, six PVCs and 40Gi of storage.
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

The sites are `wptest-a` and `wptest-b` in a separate zone, `${SECRET_DOMAIN_BRTEST}` (a cluster variable in
`cluster-secrets` and in `scripts/cluster-secrets.keys`). Only those two exact names exist: one gateway listener
each, one certificate for the two names (no wildcard), two tunnel ingress entries and two CNAMEs. Nothing here
treats the apex, `www` or mail records as managed names. Each HTTPRoute is listed in
`scripts/external-routes.allowlist` and attaches to its matching listener. Cloudflare blocks XML-RPC and
the Apache backend also returns 403 for that endpoint.

## Zone safety

That zone also carries a live site and its mail. Three conditions hold, each enforced by
`scripts/check-wp-public-zone-safety.py` (CI workflow `WP Public Zone Safety`, tests in
`scripts/tests/test_wp_public_zone_safety.py` that loosen each fence and expect a failure):

1. **DNS: external-dns owns exactly two names.** The main external-dns (`cloudflare-dns`, `policy: sync`, owner
   `default`) does not list the zone. A second instance, `cloudflare-dns-brtest`, does: `domainFilters` are the two
   exact hostnames (not the zone), `policy: upsert-only` (it never deletes), its own `txtOwnerId: brtest`, source
   `crd` only and `--namespace=network`, so its records come only from the reviewed `wp-public` DNSEndpoint. The
   zone is selected by `--zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST}` (external-dns v0.23 matches the zone name
   against the domain filters, so the two hostnames alone would select no zone and nothing would be created); the
   hostname filters still decide which records can change. The check requires exactly that one zone-id argument and
   fails on any regex, exclude or `--domain-filter` argument that could widen it.
2. **Edge: the rules match only the two hosts.** Both Cloudflare expressions start with
   `http.host in {<wptest-a> <wptest-b>}` and every path condition is ANDed to it. `wp-public-edge` refuses an apex,
   `www`, a third name, a wildcard, two zones or swapped names, so the apex and `www` are never in a rule.
3. **Proof before apply: a dry run.** Before the first apply, `external-dns --dry-run` runs against the live zone
   with the `cloudflare-dns-brtest` arguments and the output is compared with the zone's mail baseline: MX, SPF,
   `google-site-verification`, DMARC, DKIM and NS and the apex and `www` records must be absent from the plan, and the
   plan must hold only creates of the two CNAMEs and their TXT ownership records. The operator who holds the
   Cloudflare token runs it and keeps the output outside Git.

Merging starts the writes: Flux installs the instance and the `wp-public` DNSEndpoint, and the instance
(`triggerLoopOnEvent`) writes to the zone within minutes. The dry run therefore happens **before** the merge, with
the full `cloudflare-dns-brtest` arguments including `--zone-id-filter`, and the DNSEndpoint applied into a scratch
namespace that `--namespace=` points at (the only changed argument). The external-dns CRD source does not read the
controller annotation, so an annotation cannot hide the object from another instance. What keeps the main `sync`
instance out is that its domain filters do not include the test zone;
`scripts/check-wp-public-zone-safety.py` enforces that. Never copy this recipe for names inside a zone the main
instance lists. Delete the namespace
afterwards. Expect records
read greater than zero and exactly four creates (the two CNAMEs and their two `k8s.cname-*` TXT records), no update
and no delete. A dry run without the zone id selects no zone and proves nothing.

Order: (1) the dry run as above, seen by the zone's owner; (2) check the live `cluster-secrets` holds
`SECRET_CF_ZONE_ID_BRTEST`; (3) merge; (4) diff `dig` for MX, SPF, DMARC, DKIM and NS against the baseline;
(5) `wp-public-edge apply`; (6) merge the site workload and route PR after the rules are active;
(7) seed the two fixtures and run `wp-public-edge verify`. Repeat the `dig` comparison after changes to the zone.

The cert-manager DNS-01 solver lists the zone too: it can write only `_acme-challenge` TXT records for the two
certificate names.

Before publishing any route, enforce at the public edge a block on `/xmlrpc.php` and a per-IP limit
of 10 requests per minute on `/wp-login.php` and `/wp-admin/*`, followed by a 10-minute block. `admin-ajax.php`
and wp-cron are excluded. Cloudflare enforces them; the platform does not. `scripts/wp-public-edge` holds the
rule definitions. The order matters: `apply` comes before the routes exist, `verify` only after, because it
probes the live sites:

    export WP_PUBLIC_HOSTS="wptest-a.<zone> wptest-b.<zone>"   # exactly these two names, same zone
    scripts/wp-public-edge plan                    # print the two rules
    CLOUDFLARE_ZONE_ID=... CLOUDFLARE_API_TOKEN=... scripts/wp-public-edge apply
    # merge the site workload and route PR, seed both fixtures, and wait until they answer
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
(see takedown below) until it passes.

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

Takedown: if a site is flagged or abused, run `scripts/wp-public-reset <site> --down` with the
stack-manager kubeconfig and tell Ember. This scales WordPress to zero. It takes the reset lock so a
concurrent reset cannot scale the site up again. If the lock is held by a running reset, stop that
reset before taking the site down. A deliberate fixture reset brings the site back up.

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

## Who operates what

| Who | What |
| --- | --- |
| Flux | The namespace, platform, both stacks, their routes and Gatus checks. |
| The operator (a human or an agent with a `stack-manager` token) | Fixture seeding and resets, plugin pushes, takedown. |
| Whoever holds the Cloudflare token | Edge rules (`scripts/wp-public-edge`), tunnel entries and CNAMEs. The operator's token cannot do this. |
| Tor | Adding `SECRET_DOMAIN_BRTEST`, the Cloudflare tokens, the go-live and any teardown of the namespace. |

The operator scripts need `kubectl` with the `stack-manager` kubeconfig (above), `jq` and `envsubst`.

## Seed the sites and verify go-live

Before merging the site PR, confirm both zone variables are present in live `cluster-secrets`
and that the DNS token covers the test zone. If a variable is missing, add it at the source and
force-sync the cluster ExternalSecret. Confirm the certificate is Ready, both listeners are
Programmed and the two Cloudflare rules are active. The routes reconcile on merge.

Each site has a WordPress Deployment (PHP 8.3 Apache with automatic core updates and a WP-CLI
sidecar), a MariaDB StatefulSet, a 5Gi database claim and a 10Gi WordPress claim. Configure
BackupRidge to write local backups to `/backups`, a separate 5Gi PVC outside the document root.
There is no object-storage target or VolSync. Gatus probes each site over public HTTPS every five
minutes as a status-only check.

Database NetworkPolicies allow WordPress pods and reset Jobs in this namespace to reach either
database on port 3306. Each database authenticates with its own generated credentials.

1. Check that each site's three ExternalSecrets (`<site>-db`, `<site>-db-root`, `<site>-admin`)
   are Ready. External Secrets Operator generates each password once. No secret-store item
   creation is needed. Keep the credentials in the cluster.
2. Wait for WordPress to create `/var/www/html/wp-config.php` on each site's volume. The WP-CLI
   readiness probe keeps an uninstalled site out of its Service. Seed each site directly with
   the reset script below. The fixture must have one administrator, the BackupRidge mu-plugin
   with the test-site notice and noindex, and robots that disallow crawling.
3. From outside the cluster, verify HTTPS and the fixture notice on both sites, check
   `/robots.txt` and the noindex directive, then run `scripts/wp-public-edge verify` and check
   the Cloudflare security events. From each WordPress pod, use `wp core is-installed` in the
   `wpcli` container and check that the other public hostname and `https://api.wordpress.org/`
   are reachable.

## Reset a site from a fixture

After a restore test a site is wiped and re-seeded from a known-good fixture: a database dump (`.sql` or
`.sql.gz`) and a `.tar.gz` of `wp-content` (one top-level `wp-content/` directory, as `tar czf fixture.tgz
wp-content` makes it). Fictional data only. The URL inside the fixture is replaced by the site's own.

    export WP_PUBLIC_HOSTS="wptest-a.<zone> wptest-b.<zone>"
    scripts/wp-public-reset wptest-a \
      --db https://<fixture host>/site.sql.gz --content https://<fixture host>/content.tgz \
      [--plugin ./backupridge.zip] [--from-url https://<url in the fixture>]

Each source is an `https://` URL or a local file. A URL is fetched inside the cluster (the platform allows internet
egress), so a 5 GB fixture does not pass through the operator's machine; a signed URL is kept in a short-lived
Secret, not in the Job spec or the log. A local file is streamed into the Job with `kubectl exec`: fine for a plugin
zip, slow for a large fixture. The steps, in order: take the per-site lock; scale WordPress to 0 and wait for its
pods to go, then start the Job (`kubernetes/templates-wp-public/reset-job.yaml`). It empties the
database, wipes `wp-content`, restores both, runs `wp search-replace` to the site URL, sets the fixture
administrator password from `<site>-admin`, randomizes every other user's password, revokes all
users' application passwords and sessions, and installs and activates the optional plugin zip. The
script scales WordPress back up and releases the lock after the Job succeeds.

- It touches only objects named after the site (`<site>-wordpress`, `<site>-db`, `<site>-html`, `<site>-reset`, `<site>-reset-lock`, and one per-run Secret), so
  the other site keeps serving. Running it again is safe: it drops and wipes before it restores, and a second run
  while one is active is refused.
- Pinned: the namespace is `wp-public` and the sites are `wptest-a` and `wptest-b`; no variable changes them. The
  volume must be `<site>-html` (`WP_PUBLIC_HTML_PVC` may only repeat that name) and mounted by the site's own
  Deployment (the script reads the Deployment), and the image must be a `wordpress:cli` one. The Job template repeats
  the pins inside the pod (namespace, site name, the exact claim name `<site>-html`, database host), so rendering it by
  hand cannot point it at another site or at an unrelated claim that merely starts with the site name. The pod has no
  API access, so it cannot read the Deployment: for direct use, check that `<site>-wordpress` mounts `<site>-html`
  yourself before you apply it.
- One reset per site: the script first creates the ConfigMap `<site>-reset-lock` (`kubectl create` fails if it exists),
  with `data.owner` (a run id) and `data.state: held`. The script never deletes the lock: it releases it by replacing
  the object it read with `state: released`, and the API server refuses that when the UID or resourceVersion has
  moved on, so a lock another run replaced or took is never touched. A released lock is taken over the same way. The
  fixture Secret is named per run (`<site>-reset-<run id>`) and is made with `kubectl create`, which fails if the name
  exists, so a Secret that is not ours is never updated. The script records the UID of the Secret it created, only
  after the create succeeded, and deletes it at the end with a UID precondition in the DELETE body (sent through `kubectl proxy`
  and curl, because `kubectl delete --raw` sends an empty body; curl is needed): a Secret that was replaced meanwhile
  is left alone, and a failed create deletes nothing. A create response without a UID cannot prove ownership: the run
  stops with the Secret left in place (check it by hand). The delete's curl is bounded (`--connect-timeout 5`,
  `--max-time 20`, `WPR_CURL_MAX_TIME` to change), and the proxy is killed and reaped on every exit path, an interrupt
  included, so a stalled API server cannot hold the proxy or the lock. A refused run (lock held, earlier Job unfinished) writes and
  deletes nothing. A Job counts as running
  until it reports Complete or Failed, so a Job whose pod has not started yet also blocks a new run. After a killed
  run the lock stays `held`: check that no Job `<site>-reset` runs, then
  `kubectl -n wp-public patch configmap <site>-reset-lock --type merge -p '{"data":{"state":"released"}}'` (or delete the
  ConfigMap). For CI that renders the template itself, create the lock, and set `state: released` after the run; name the
  Secret yourself and pass it as `WPR_SECRET`.
- The Job restores as the site's own `wordpress` database user (rights on database `wordpress` only, never root): it
  drops that user's tables, not the database. **That account is the real privilege boundary.** The guard is a second
  line: it stops the dump at the first statement that leaves the database (`USE`, `CREATE/DROP/ALTER DATABASE`,
  `SCHEMA`, `USER`, `GRANT`/`REVOKE`, `SET GLOBAL`/`PASSWORD`, client commands such as `source` and `\!`, `LOAD`,
  `SHUTDOWN`, and any table written as `` `db`.`table` ``, including a `DELIMITER` other than `;` or `;;`).
  It is a streaming PHP/PCRE filter (php is in the `wordpress:cli` Job image): it reads stdin in blocks of at least
  1 MiB cut at a newline, checks each block, and forwards it only if it passes, so a refused statement never reaches
  mysql. Statement starts are found after `;`, after a newline for client commands, and after comments, including
  versioned comments (`/*! ... */`, `/*M! ... */`), which are read as code. It does not track quotes, so it is
  deliberately conservative: a statement word after a `;` is refused even inside a string (a post that contains
  `; USE mysql;` stops the restore; re-export without it). A backslash that is not a plain string escape, an
  `sql_mode` that changes escapes, a line over 128 MiB, a pattern error, a read error or a missing php all fail the
  Job (`set -o pipefail`).
  Make the dump with `mysqldump --no-tablespaces <database>` (not `--databases`); triggers and routines are fine.
- Guard speed, measured in `wordpress:cli-php8.3` (busybox 1.37, PHP 8.3, PCRE JIT) on a synthetic 1.15 GB dump of
  inserts, routines and long text rows: the guard alone runs at about **107 MB/s** (10.8 s), the same with the
  container limited to one CPU; `cat dump | guard | wc -c` on one CPU runs at about 57 MB/s, because cat and wc
  share that CPU. For comparison, busybox on the same machine: `awk` about 6 MB/s, `sed` about 50 MB/s, `grep` about
  30-40 MB/s, and a quote-aware `sed` guard under 2.5 MB/s. No busybox regex tool reaches 100 MB/s, which is why the
  guard is PHP. The 5 GB fixture is mostly the `wp-content` archive, not the SQL dump, so the guard sees only the
  dump part; the restore itself (mysql) is the larger cost.
- Only the `wp-content/` subtree of the archive is extracted, into `wp-content/.wpr-stage`, and refused if it holds
  anything outside `wp-content`, a symlink, hard link or special file. Then the old content is wiped and the staged
  tree moved in. Ship an archive without links (`tar czf fixture.tgz wp-content`, as above).
- A failed run leaves WordPress at 0 replicas, so a half-restored site never serves. Read the Job log the script
  prints, fix the cause and run the same command again.
- The stack objects follow the `wp-test` naming (Deployment `<site>-wordpress`, StatefulSet `<site>-db`, Secret
  `<site>-db` with key `password` used for the `wordpress` user (which owns database `wordpress`), the site's core files and `wp-config.php` on
  the volume `<site>-html`). Only `wp-content` is replaced.
- Other settings: `WP_PUBLIC_RESET_IMAGE`, `WP_PUBLIC_REPLICAS`, `WP_PUBLIC_RESET_TIMEOUT` (default 1800 s).
  `--print-job` shows the rendered Job without running it.
- The time is bounded by the fixture download and the volume and database write speed. The five minute budget for a
  5 GB fixture needs roughly 20 MB/s end to end; the guard is well above that, but the whole reset was not measured
  on the cluster, so time the first real reset and note the result here.

For CI, either call the script, or take the lock and scale the Deployment to 0 yourself and render the template as its
header shows (`envsubst` with the `WPR_*` names, then `kubectl apply`), put the fixture URLs in a Secret of your own name (the `WPR_SECRET` value)
(keys `db`, `content`, `plugin`) and set the `WPR_*_SRC` values to `url`. The Job cannot scale: pods here may not
mount a token.

## Plugin push

Without a reset, CI can use the stack-manager kubeconfig and the `wpcli` container. Set
`pod` to the running pod for the intended site and `slug` to the plugin directory name.

    kubectl -n wp-public cp ./plugin-dir "$pod:/var/www/html/wp-content/plugins/$slug" -c wpcli
    kubectl -n wp-public exec "$pod" -c wpcli -- wp --path=/var/www/html plugin activate "$slug"

When the site must start clean, reset with `--plugin ./plugin.zip`. Keep licence keys and
credentials out of fixtures and plugin builds.

## Rotate the throwaway credentials

The database user, database root and WordPress administrator have separate, per-site, generated
Secrets. Regenerating a Secret does not change the password stored by MariaDB or WordPress.
For database rotation, take the site down, regenerate the affected Secret through External Secrets
Operator and either update the corresponding MariaDB account or rebuild the database from a fixture.
Restart consumers after changing their environment. For administrator rotation, regenerate
`<site>-admin` and reseed with the reset script. Keep credentials out of command output.
The stack-manager token expires after an hour.

## Tear down

Scale the site down with `scripts/wp-public-reset <site> --down`. For permanent teardown, remove the
site's Flux Kustomization and route allowlist entry from Git and remove its retained StatefulSet
database PVC. The zone operator handles the two exact DNS records and Cloudflare rules. To remove
the platform, follow the first section.
