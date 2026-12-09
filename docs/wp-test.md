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
Secret), plus `jq`, `openssl`, `envsubst` and `tar`.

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

### Seed contract

A seed script (`--seed-script`) is applied **once per stack for a given content**. After it succeeds, the stack
stores the script's SHA-256 in a WordPress option; the same content is skipped by later `seed` calls (and prints
that it was skipped), so a seed that inserts a post or a user is not duplicated. Edit the script and it runs
again; `seed --force` runs it regardless. A seed that fails part way is not recorded and runs again on the next
call, so write seeds that tolerate a partial earlier run. Install, theme and plugin activation need no tracking:
they are idempotent in wp-cli.
- Database data is an `emptyDir` (1Gi limit): it survives a container restart, not the pod.

### `test-db`: database only, for PHPUnit

`scripts/wp-test-stack test-db NAME` starts only the database, with its data in memory (tmpfs, 256Mi), no
WordPress and no route. Reach it with `kubectl -n wp-test port-forward svc/NAME-db 3306:3306`; database and user are
`wordpress`, the password reaches your command through `with-creds`. The NetworkPolicy lets only WordPress pods reach a database, so the
port-forward (which the stack manager may do) is the way in.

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

`scripts/test-wp-test-stack` is an integration test against a throwaway cluster (it needs the wp-test platform's
namespace and RBAC, an HTTPRoute CRD and a stack-manager kubeconfig; set `WP_TEST_DOMAIN` to any domain and, for the
pending-pod check, `WP_TEST_ADMIN_KUBECONFIG`). It covers concurrent same-name `up`, the replacement race against
the reaper (`reap.sh` can be sourced to call `reap_one NAME UID`), a real install, the same seed twice, the URL
prefix and the READY state of pending and partial stacks.
