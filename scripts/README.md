# scripts

Every script and data file in this folder: what it does, which workflow runs it, and how to run it
yourself. Run each command from the repository root. The Python checks need PyYAML
(`pip install pyyaml`, or the repo's venv) unless the table says otherwise.

`tests/` holds the pytest and promtool fixtures for these scripts, and `lib/common.sh` holds the
logging helpers `bootstrap-apps.sh` sources. Neither is listed below. A new script gets its row
here in the same PR.

## Pre-merge checks

They need no cluster and no credentials. Exit status 1 with one line per problem, 0 when everything passes.

| Script | Purpose | Workflow | Run locally |
|---|---|---|---|
| [check-authentik-blueprints.py](check-authentik-blueprints.py) | Authentik app blueprints: one provider and application per file, access-group binding, `!Env` names, configMapGenerator entry. | [Authentik Blueprints](../.github/workflows/authentik-blueprints.yaml) | `python3 scripts/check-authentik-blueprints.py` |
| [check-external-routes.py](check-external-routes.py) | Every route on the public `external` gateway is in `external-routes.allowlist`, and no listed route is stale. | [External Routes](../.github/workflows/external-routes.yaml) | `python3 scripts/check-external-routes.py` |
| [check-cluster-secret-keys.py](check-cluster-secret-keys.py) | Every `${SECRET_*}` variable a manifest uses is listed in `cluster-secrets.keys` ([docs](../docs/cluster-secret-keys.md)). | [Cluster Secret Keys](../.github/workflows/cluster-secret-keys.yaml) | `python3 scripts/check-cluster-secret-keys.py` |
| [check-markdown-links.py](check-markdown-links.py) | Relative Markdown links resolve, and `docs/README.md` lists every doc. Python only, no PyYAML. | [Markdown Links](../.github/workflows/markdown-links.yaml) | `python3 scripts/check-markdown-links.py` |
| [check-wp-public-zone-safety.py](check-wp-public-zone-safety.py) | Nothing in the repo can touch the shared test zone outside its two test hostnames ([docs](../docs/wp-public.md)). Calls `wp-public-edge plan`, so it also needs bash and jq. | [WP Public Zone Safety](../.github/workflows/wp-public-zone-safety.yaml) | `python3 scripts/check-wp-public-zone-safety.py` |
| [check-kubeconform.py](check-kubeconform.py) | Validates flux-local's full render against Kubernetes and CRD schemas, minus `kubeconform.allowlist` ([docs](../docs/kubeconform.md)). Needs kubeconform and a flux-local render. | [Kubeconform](../.github/workflows/kubeconform.yaml) | See [kubeconform.md](../docs/kubeconform.md): `fixture` writes the CI-only secret fixture (never commit it), `check rendered.yaml` runs the check. |
| [test-alert-rules.py](test-alert-rules.py) | Runs the promtool fixtures in `tests/*-alerts.yaml` against the committed PrometheusRules; fails on a rule without a fixture ([docs](../docs/alert-rule-tests.md)). Needs Docker for the pinned promtool image. | [Alert Rule Tests](../.github/workflows/alert-rule-tests.yaml) | `python3 scripts/test-alert-rules.py` |
| [gen-app-inventory.py](gen-app-inventory.py) | Generates [docs/apps.md](../docs/apps.md) from the app manifests. `--check` fails when the committed file is stale. `--gaps` prints apps with a route and no Gatus check and exits 1 when one has no reason in [gatus-coverage.exceptions](gatus-coverage.exceptions). | [App inventory](../.github/workflows/app-inventory.yaml) (`--check`, `--gaps`) | `python3 scripts/gen-app-inventory.py` after an app manifest change |
| [render-tools-site.py](render-tools-site.py) | Renders the tools zone's landing and links pages from `kubernetes/apps/tools/tools.yaml` ([docs](../docs/tools-hosting.md)). `--check` fails when the committed pages are stale. | [Tools Site](../.github/workflows/tools-site.yaml) (`--check`) | `python3 scripts/render-tools-site.py` |
| [flux-local-retry.sh](flux-local-retry.sh) | Runs the pinned flux-local image and retries (3 attempts, 20 s apart) only when the output shows a fetch error such as a 503 from a Helm chart index; any other failure returns at once (#1909). | [Flux Local](../.github/workflows/flux-local.yaml), [Kubeconform](../.github/workflows/kubeconform.yaml) | `FLUX_LOCAL_IMAGE=<image> scripts/flux-local-retry.sh test --enable-helm --all-namespaces --path /github/workspace/kubernetes/flux/cluster` |
| [cnpg-rollback-rehearsal.sh](cnpg-rollback-rehearsal.sh) | Runs the [Turvis CNPG rollback](../docs/runbooks/turvis-cnpg-rollback.md) runbook's blocks end to end in a throwaway kind cluster (CNPG, the Barman Cloud plugin, Flux from a scratch Garage bucket): a recovery that fails, the way back to the fresh backup, a second rollback, the access check. Never touches the live cluster: kubectl, flux and helm are pinned to the kind kubeconfig past any mise shim, and it stops before its first change on another context. Helpers in `lib/cnpg-rehearsal.sh`; `tests/test_cnpg_rehearsal.py` tests those rails and the runbook's stop checks against a fake kubectl (in CI Check Script Tests). Needs Docker, kind, kubectl, helm, flux, jq, yq, the AWS CLI and openssl; about 20 minutes. | [CNPG Rollback Rehearsal](../.github/workflows/cnpg-rollback-rehearsal.yaml) | `scripts/cnpg-rollback-rehearsal.sh` (`KEEP=1` keeps the kind cluster) |

The tests for these scripts run in [CI Check Script Tests](../.github/workflows/check-script-tests.yaml) on any
change under `scripts/`: `python3 -m pytest -q scripts/tests` (needs pytest, PyYAML and kubectl), and
`node --test scripts/tests/runner-cache.mjs` (needs Node); see [ci-check-tests.md](../docs/ci-check-tests.md). [Lint](../.github/workflows/lint.yaml) runs shellcheck on every
shell script here ([ci-lint.md](../docs/ci-lint.md)).

## Data files the checks read

| File | Read by | Change it when |
|---|---|---|
| [external-routes.allowlist](external-routes.allowlist) | `check-external-routes.py` | A route joins or leaves the public gateway (same PR). |
| [cluster-secrets.keys](cluster-secrets.keys) | `check-cluster-secret-keys.py` | A key reaches the live `cluster-secrets` Secret (names only, never values). |
| [kubeconform.allowlist](kubeconform.allowlist) | `check-kubeconform.py` | A schema failure is not a defect; every line needs a reason. |

## Operator tools

They act on a live cluster or an external service, so no workflow runs them; their tests (where listed) run in CI
Check Script Tests against fakes. Read the linked doc before the first run.

| Script | Purpose | Tests | Run |
|---|---|---|---|
| [bootstrap-apps.sh](bootstrap-apps.sh) | First install: waits for the nodes, applies namespaces, SOPS secrets and CRDs, then syncs the Helm releases. | shellcheck only | `task bootstrap:apps` |
| [securitycontext-inventory.py](securitycontext-inventory.py) | Lists every HelmRelease with the securityContext its values set; reads manifests only ([docs](../docs/security-context-audit.md)). | none | `python3 scripts/securitycontext-inventory.py [--count]` (last column: containers with probes) |
| [tools-takedown](tools-takedown) | Takes tools in the tools zone dark and restores them from a snapshot ([docs](../docs/tools-takedown.md)). Needs kubectl and flux. | `tests/test_tools_takedown.py` | `scripts/tools-takedown status` |
| [wp-test-stack](wp-test-stack) | Ephemeral WordPress test stacks in the `wp-test` namespace ([docs](../docs/wp-test.md)). Needs a stack-manager kubeconfig and `WP_TEST_DOMAIN`. | `test-wp-test-stack` | `scripts/wp-test-stack list` |
| [test-wp-test-stack](test-wp-test-stack) | Integration test for `wp-test-stack` and the reaper, against a throwaway cluster ([docs](../docs/wp-test.md)). | itself | `KUBECONFIG=... WP_TEST_DOMAIN=example.test scripts/test-wp-test-stack` |
| [wp-public-edge](wp-public-edge) | Cloudflare edge rules for the two public WordPress test sites: `plan`, `diff`, `apply`, `verify` ([docs](../docs/wp-public.md)). | `tests/test_wp_public_edge.py`, zone safety check | `WP_PUBLIC_HOSTS='wptest-a.example.com wptest-b.example.com' scripts/wp-public-edge plan` |
| [wp-public-reset](wp-public-reset) | Resets one public WordPress test site from a fixture ([docs](../docs/wp-public.md)). Needs kubectl (stack-manager kubeconfig), jq, curl and envsubst. | `tests/test_wp_public_reset.py` | `WP_PUBLIC_HOSTS='wptest-a.example.com wptest-b.example.com' scripts/wp-public-reset wptest-a --db SRC --content SRC --print-job` |
| [wait-job.sh](wait-job.sh) | Waits for a Job to be Complete or Failed (exit 0/1/2 for complete/failed/timeout); used by `task kubernetes:plex-music-videos`. | `tests/test_wait_job.py` | `sh scripts/wait-job.sh <ns> <job> [timeout] [poll]` |
| [plex-music-videos/](plex-music-videos/README.md) | Mirrors single music videos into Plex (TV-show view by artist and year, plus links into the music library's global music videos folder). Mounted into the nightly `downloads/plex-music-videos` CronJob; reuses `plex-courses`. | `tests/test_plex_music_videos.py` | `task kubernetes:plex-music-videos MODE=dry-run` ([docs](../docs/plex-music-videos.md)) |
| [plex-courses/](plex-courses/README.md) | Builds a Plex TV-show view of the video courses with hardlinks. Also mounted into the nightly `downloads/plex-courses` CronJob. | none (shellcheck does not apply) | See [its README](plex-courses/README.md). |
