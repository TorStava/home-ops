# wp-test: ephemeral WordPress test stacks

Throwaway WordPress + database stacks for plugin development and PHPUnit, in the `wp-test` namespace. Flux owns
the platform (quota, LimitRange, NetworkPolicies, RBAC, the reaper); the stacks themselves are created and deleted
by `scripts/wp-test-stack` with the `stack-manager` ServiceAccount and are never in git.

## Pieces

| What | Where |
| --- | --- |
| Platform (quota, policies, RBAC) | `kubernetes/apps/wp-test/platform/` |
| TTL reaper (CronJob, every 5 minutes) | `kubernetes/apps/wp-test/reaper/` |
| Stack template (not applied by Flux) | `kubernetes/templates-wp-test/` |
| Operator script | `scripts/wp-test-stack` |

The template is plain YAML with `${WPT_*}` placeholders, filled by the script with `envsubst`. It lives outside
`kubernetes/apps` so Flux never sees it.

## Use

Needs `kubectl` with a kubeconfig for the `stack-manager` ServiceAccount (token in the `stack-manager-token`
Secret), plus `curl`, `jq`, `openssl`, `envsubst` and `tar`.

```sh
scripts/wp-test-stack up demo --plugin ./my-plugin --seed-script tests/seed.php
scripts/wp-test-stack url demo          # https://wp-demo.<internal domain>
scripts/wp-test-stack with-creds demo -- CMD   # CMD gets the throwaway passwords in its environment
scripts/wp-test-stack cp demo ./my-plugin   # push code changes again, no registry needed
scripts/wp-test-stack wp demo option get siteurl
scripts/wp-test-stack list
scripts/wp-test-stack down demo
```

`up NAME` options: `--wp-image` (default `wordpress:6.9-php8.3-apache`), `--db-image` (`mariadb:10.6` or
`mysql:8.4`), `--ttl` (`8h` default; `90m`, `2h`; 1 minute to 48 hours), `--plugin DIR` (copied into
`wp-content/plugins/<slug>`, `.git` and `node_modules` left out), `--slug`, `--theme`, `--seed-script` (a `.php`
run with `wp eval-file`, or a `.sh`, path relative to the plugin, under 10 MB, fictional data only),
`--plugin-image` with `--slug` and an optional `--pull-secret`, and `--no-seed`.

- The hostname is `wp-<name>` under the internal domain, one stack per name. The domain is read from the
  namespace's `cluster-secrets` Secret, or set `WP_TEST_DOMAIN`. Traffic goes through the internal gateway only
  (a ValidatingAdmissionPolicy refuses anything else), plain HTTP to the pod.
- `up` waits for readiness, copies the plugin, runs `wp core install` (admin user `admin`), activates the plugin
  and theme and runs the seed script. `seed NAME` repeats the install and activate steps (which are idempotent) and the seed script under the seed
  contract below.
  wp-cli runs in a sidecar container sharing the WordPress files, not in a Job, because a separate pod could not
  see the copied plugin without a second PVC (the quota holds six).
- `--plugin-image`: the image must hold the plugin at `/plugin` and have `sh` and `cp`; an init container copies it
  into `wp-content/plugins/<slug>`. The pull Secret itself is created separately by Tor, not by this tooling.
- Passwords are generated per stack with `openssl rand`, kept in Secrets `<name>-db` and `<name>-admin`, never fixed.
  The script never prints them, and error messages are scrubbed of them. `with-creds NAME -- CMD...` runs `CMD` with
  `WP_TEST_DB_PASSWORD` and `WP_TEST_ADMIN_PASSWORD` in its environment, for example
  `with-creds demo -- sh -c 'printf %s "$WP_TEST_ADMIN_PASSWORD" | wl-copy'` to paste the admin password at the login
  form, or `with-creds demo -- sh -c 'mysql -h 127.0.0.1 -uwordpress -p"$WP_TEST_DB_PASSWORD" wordpress'` through a
  port-forward.
- Creating a stack first claims the name: the anchor ConfigMap is created atomically (of two concurrent `up` calls
  for one name, one wins and the other stops without touching anything). Every other object has the anchor as its
  owner, so deleting the anchor, with a UID precondition, removes exactly that claim's objects through garbage
  collection. A failed `up` cleans up only its own claim; `down` and the reaper refuse to delete an anchor that has
  been replaced since they looked.
- `list` shows READY=yes only when every expected pod (database; WordPress as well in a full stack) exists and has
  its Ready condition true. A pending pod or a partial stack is `no`.

### Composer dependencies

`up NAME --plugin DIR` and `cp NAME DIR` run `composer install --no-dev -o` when `DIR/composer.json` exists and
`DIR/vendor/autoload.php` is missing. The script uses Docker's `composer:2` image, so you don't need Composer
on the host. It mounts the plugin directory writable and runs as your user. Use a trusted checkout because
Composer can run project scripts. The generated `vendor/` and any new `composer.lock` stay in the checkout.

For plugins with `composer.json`, both commands use `flock` on the plugin directory before checking the
autoloader. Overlapping calls on the same checkout wait for Composer to finish running project scripts.
If the install fails or a timeout sends SIGTERM, the command removes any autoloader it generated before
releasing the lock. A waiting copy or a later retry then runs Composer again.

If locking or installation fails, or the autoloader is still missing, `up` stops before creating the stack
and `cp` leaves the installed plugin untouched. Both commands reuse an existing autoloader, so you can build
the dependencies yourself and should refresh `vendor/` when dependencies change.
Plain plugins and `--plugin-image` need neither `flock` nor Docker.

### Seed contract

A seed script (`--seed-script`) is applied **once per stack for a given content**. After it succeeds, the stack
stores the script's SHA-256 in a WordPress option; the same content is skipped by later `seed` calls (and prints
that it was skipped), so a seed that inserts a post or a user is not duplicated. Edit the script and it runs
again; `seed --seed-script <path> --force` runs it regardless. A seed that fails part way is not recorded and runs again on the next
call, so write seeds that tolerate a partial earlier run. Install, theme and plugin activation need no tracking:
they are idempotent in wp-cli.
- Database data is an `emptyDir` (1Gi limit): it survives a container restart, not the pod.

### `test-db`: database only, for PHPUnit

`scripts/wp-test-stack test-db NAME` starts only the database, with its data in memory (tmpfs, 256Mi), no
WordPress and no route. Reach it with `kubectl -n wp-test port-forward svc/NAME-db 3306:3306`; database and user are
`wordpress`, the password reaches your command through `with-creds`. The NetworkPolicy lets only WordPress pods reach a database, so the
port-forward (which the stack manager may do) is the way in.

## DNS and certificate for stack hostnames

No cluster change is needed; the existing pieces already cover `wp-<name>.${SECRET_DOMAIN}`:

- **Name resolution.** `pihole-external-dns` (`kubernetes/apps/network/`) watches `gateway-httproute` objects in every
  namespace, filters on `${SECRET_DOMAIN}` and runs with `policy: sync`. The stack's HTTPRoute attaches to the
  internal gateway, so external-dns publishes a CNAME `wp-<name>.<domain>` to the gateway's internal name in Pi-hole,
  and removes it when the route goes (`down` or the reaper). LAN clients that use Pi-hole resolve it; it is not in
  public DNS. Allow about a minute after `up` for the record to appear (the controller reacts to route events).
- **Certificate.** The internal gateway's `https` listener serves the `*.${SECRET_DOMAIN}` certificate
  (`kubernetes/apps/kube-system/cilium/gateway/certificate.yaml`). A wildcard covers exactly one label, and
  `wp-<name>` is one label, so there is no certificate warning. A name with a dot in it would not match: stack names
  cannot hold dots.
- **Cost.** None beyond the existing hardware: no new component, record set or certificate.

Check by hand: `getent hosts "$(scripts/wp-test-stack url NAME | sed 's#https://##')"` resolves, and
`curl -sSI "$(scripts/wp-test-stack url NAME)"` returns a WordPress response without `-k`.

These stacks are internal only. The two public test sites (`wptest-a`, `wptest-b`) are a different platform in
another zone, with their own external-dns instance fenced to those two names; see
[wp-public](wp-public.md#zone-safety). A `wp-test` stack never gets a public name.

## How-to for agents

The script needs the domain: `export WP_TEST_DOMAIN=<internal domain>` (the `wp-test` namespace has no
`cluster-secrets` Secret to read it from, on purpose) and `KUBECONFIG` pointing at the stack-manager kubeconfig.

### Pilot: a plugin from a PR branch (dojo-events)

```sh
work=$(mktemp -d)
git clone --branch <pr-branch> --depth 1 <plugin-repo-url> "$work/dojo-events"
scripts/wp-test-stack up dojo-181 --plugin "$work/dojo-events" --ttl 4h \
  --seed-script <path/to/the/repo's/seed-step, relative to the plugin>
scripts/wp-test-stack url dojo-181
```

`up` does the rest: copies the plugin into `wp-content/plugins/dojo-events` (the folder name is the slug), runs
`wp core install`, `wp plugin activate dojo-events` and the seed script. Seed data is fictional only. The seed
step must be a `.php` (run with `wp eval-file`) or `.sh` file inside the plugin; a repo whose seed step is something
else needs a small wrapper script in the repo.

### Database: mariadb:10.6 or mysql:8.4

```sh
scripts/wp-test-stack up maria-demo --plugin ./my-plugin                      # mariadb:10.6 (default)
scripts/wp-test-stack up mysql-demo --plugin ./my-plugin --db-image mysql:8.4  # mysql:8.4
```

For PHPUnit without WordPress, `test-db` takes the same `--db-image`:

```sh
scripts/wp-test-stack test-db unit-maria                       # mariadb:10.6
scripts/wp-test-stack test-db unit-mysql --db-image mysql:8.4
kubectl -n wp-test port-forward svc/unit-mysql-db 3306:3306 &   # then run the tests through with-creds
```

### Test from a browser (Playwright)

```sh
WP_URL=$(scripts/wp-test-stack url dojo-181)
scripts/wp-test-stack with-creds dojo-181 -- sh -c 'WP_URL="$0" WP_ADMIN_PASSWORD="$WP_TEST_ADMIN_PASSWORD" npx playwright test' "$WP_URL"
```

The admin user is `admin`; the password stays in the environment of the command and is never printed. A project
whose config reads `WP_URL` (such as the member register's e2e) needs only that override.

### Change code and run again

```sh
scripts/wp-test-stack cp dojo-181 "$work/dojo-events"      # push edits, no image or registry
scripts/wp-test-stack seed dojo-181 --seed-script <same seed path as in up> --force   # run the seed again (otherwise once per script content)
scripts/wp-test-stack wp dojo-181 option get siteurl
```

### Finish

```sh
scripts/wp-test-stack down dojo-181
```

Stacks also expire by themselves (TTL `8h` by default, 1 minute to 48 hours, checked every 5 minutes), and five
fit at a time. Take the TTL you need, not the maximum, and `down` when done.

### Failure modes

| Symptom | Cause and fix |
| --- | --- |
| `no domain: set WP_TEST_DOMAIN` | Export the internal domain; the namespace has no `cluster-secrets`. |
| `stack 'x' already exists` | Name taken: `down` it, or use `seed` to repeat install and activate. |
| Refused as the sixth stack, or a quota message | Five full stacks run at once; `list`, then `down` one you do not need. |
| URL does not resolve right after `up` | The Pi-hole record takes about a minute; also check the host uses Pi-hole for DNS. |
| Certificate warning | The hostname has more than one label, or the host reaches the gateway by IP. Use `url` as printed. |
| `READY=no` in `list` | A pod is pending or not ready: `kubectl -n wp-test get pods -l wp-test/name=NAME` and `describe`. Often quota or a slow image pull. |
| Seed skipped | Same content was applied already (see the seed contract): edit it, or pass the same `--seed-script <path>` and `--force` to `seed` (without `--seed-script`, `seed` runs no seed). |
| Stack gone | TTL expired; the reaper removed it. Create it again. |
| Plugin edits not visible | Run `cp` again; the copy is a snapshot, not a mount. |

### Pilot status

The pilot (`up` from the dojo-events PR branch, load by URL from the LAN, Playwright, `down`) runs after this change
merges, because the builder applies nothing to the cluster; the result is reported on the issue.

## Limits and expiry

- Quota (platform): 8 CPU / 10Gi limits, 12 pods. A full stack is 1.5 CPU / 1.5Gi (WordPress pod 1 CPU / 1Gi
  with the wp-cli sidecar, database 0.5 CPU / 512Mi), so five fit and a sixth does not. The script counts stacks and
  refuses the sixth with a message before creating anything (`WP_TEST_MAX_STACKS`); if the quota still rejects an
  apply, it removes the half-made stack and says so.
- Every object carries `wp-test/name` and `wp-test/ttl-hours`. Each stack also has an anchor ConfigMap
  `<name>-stack` with the annotation `wp-test/expires-at` (epoch seconds), which gives minute precision.
- The reaper runs every 5 minutes with its own ServiceAccount (it reads the anchors; it cannot read Secrets) and
  deletes the anchor of each stack past expiry with a UID precondition, so a stack that was removed and recreated
  under the same name after the reaper's snapshot is left alone; garbage collection removes the rest (route,
  workloads, services, Secrets). Without the annotation it falls back to creation time plus the
  `wp-test/ttl-hours` label (8h if missing). `DRY_RUN=1` in the Job only prints.
- Expiry is checked every 5 minutes, so a 1-minute TTL stack goes within about 6 minutes.

## After merge, check once

1. `scripts/wp-test-stack up check --ttl 1m` then `url check` serves WordPress; within ~6 minutes `list` shows it
   gone (the reaper works).
2. `kubectl -n wp-test get cronjob wp-test-reaper` and a Job's logs.

## Tests

`python3 -m pytest -q scripts/tests/test_wp_test_stack.py` checks plugin copies, retries after failures and timeouts,
and overlapping calls with a stub `kubectl`. The test that builds and copies a plugin with `composer:2` needs Docker.

`scripts/test-wp-test-stack` is an integration test against a throwaway cluster (it needs Docker, the wp-test platform's
namespace and RBAC, an HTTPRoute CRD and a stack-manager kubeconfig; set `WP_TEST_DOMAIN` to any domain and, for the
pending-pod check, `WP_TEST_ADMIN_KUBECONFIG`). It covers concurrent same-name `up`, the replacement race against
the reaper (`reap.sh` can be sourced to call `reap_one NAME UID`), activation of a plugin that requires the
Composer autoloader, the same seed twice, the URL prefix and the READY state of pending and partial stacks.

## What Flux manages

All under `kubernetes/apps/wp-test/`:

| Object | Purpose |
|---|---|
| Namespace `wp-test` | Pod Security `baseline` enforced (cluster-apps patch), warn and audit `baseline`; `prune: disabled`. |
| ResourceQuota, LimitRange | Sized for 3 concurrent stacks (12 pods, 6 PVCs, 30Gi); no LoadBalancer or NodePort Services. |
| NetworkPolicy, CiliumNetworkPolicy | Default deny in both directions, plus the allows below. |
| ServiceAccount, Role, RoleBinding, token Secret `stack-manager-token` | The stack manager. |
| ValidatingAdmissionPolicy and binding `wp-test-routes-internal-only` | HTTPRoutes in `wp-test` may attach only to the internal gateway's `https` listener. |

The Flux Kustomization object `wp-test` lives in `flux-system` (with `targetNamespace: wp-test`), and the namespace
does **not** use the `common` component. Reason: `common` copies the shared `cluster-secrets` Secret into the
namespace so the child Kustomization can substitute from it, and the stack manager can read every Secret in
`wp-test`. In `flux-system` the Kustomization reads `cluster-secrets` in place. Nothing in `wp-test` holds a shared
credential. The only Secrets there are the manager's own token and the stacks' throwaway database passwords.

## Label contract

Every stack workload must carry one of these pod labels; the policies select on them and nothing else is allowed:

| Label | Allowed traffic |
|---|---|
| `app.kubernetes.io/component: wordpress` | In: the gateway (port 80). Out: the database (3306), DNS, and the internet on 80 and 443 (private ranges and link-local excluded). |
| `app.kubernetes.io/component: database` | In: WordPress pods (3306). Out: DNS only. |

A pod without either label gets DNS egress only and no ingress. Routes must use parent `kube-system/internal`,
section `https`; anything else is refused by the admission policy.

## Using the stack manager

Build a kubeconfig from the token Secret. Run this with a cluster-admin kubeconfig, and keep the output private
(it holds a long-lived token; do not paste it anywhere):

```sh
ns=wp-test
token=$(kubectl -n "$ns" get secret stack-manager-token -o jsonpath='{.data.token}' | base64 -d)
ca=$(kubectl -n "$ns" get secret stack-manager-token -o jsonpath='{.data.ca\.crt}')
server=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
cat > stack-manager.kubeconfig <<KC
apiVersion: v1
kind: Config
clusters: [{name: home, cluster: {server: "$server", certificate-authority-data: "$ca"}}]
users: [{name: stack-manager, user: {token: "$token"}}]
contexts: [{name: wp-test, context: {cluster: home, user: stack-manager, namespace: wp-test}}]
current-context: wp-test
KC
chmod 600 stack-manager.kubeconfig
```

The manager can create and delete Services, PVCs, ConfigMaps, Secrets, Deployments, StatefulSets, Jobs and
HTTPRoutes, read pods, and exec and port-forward into them, all inside `wp-test`. It cannot touch the quota,
LimitRange, policies or RBAC, cannot create ExternalSecrets or ServiceAccounts, and has no access outside the
namespace. Clean up a stack by deleting everything carrying its label; Flux never prunes stack objects.

## Checks after merge

With cluster-admin:

```sh
flux get kustomization wp-test -n flux-system              # Ready, applied revision is the merge commit
kubectl get ns wp-test --show-labels                       # enforce, warn, audit = baseline
kubectl -n wp-test get quota,limitrange,networkpolicy,ciliumnetworkpolicy
kubectl get validatingadmissionpolicybinding wp-test-routes-internal-only
kubectl -n wp-test get secret                              # only stack-manager-token: no cluster-secrets
```

Boundary checks, as the stack manager (`--as=system:serviceaccount:wp-test:stack-manager` works with admin):

```sh
SM=--as=system:serviceaccount:wp-test:stack-manager
kubectl $SM -n wp-test auth can-i create deployments            # yes
kubectl $SM -n wp-test auth can-i update resourcequotas         # no
kubectl $SM -n wp-test auth can-i create networkpolicies        # no
kubectl $SM -n wp-test auth can-i create externalsecrets        # no
kubectl $SM -n kube-system auth can-i get secrets               # no
kubectl $SM -n flux-system auth can-i get secrets               # no
kubectl $SM -n wp-test get secret cluster-secrets               # NotFound
```

Network checks: from a labelled WordPress test pod, DNS and `https` to a public host work, while a connection to a
private-range address, the Kubernetes API Service or another namespace fails; a pod without labels reaches nothing.

## Removing the platform

Deleting `kubernetes/apps/wp-test` from git does **not** remove anything from the cluster: the Kustomization has
`prune: false` and the namespace is `prune: disabled`. That is deliberate. Stacks outlive Flux's inventory, and the
network policies and the admission binding are what isolate them; if Flux pruned the policies while the stacks kept
running, those workloads would lose default deny. Teardown order:

1. Delete every stack (`kubectl -n wp-test delete deploy,sts,job,svc,pvc,httproute,cm,secret -l <stack label>`).
2. Confirm `kubectl -n wp-test get pods` is empty.
3. Only then delete the namespace and the leftover platform objects by hand
   (`kubectl delete ns wp-test`; also `kubectl delete validatingadmissionpolicy,validatingadmissionpolicybinding
   wp-test-routes-internal-only`, which are cluster-scoped and outlive the namespace).

For the same reason, deleting a platform file from `platform/app/` leaves the object in place until it is deleted
by hand. Edits to a file still apply.
