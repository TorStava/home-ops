# CI check script tests

From the repository root, with kubectl available and pytest and PyYAML installed, run:

```sh
python3 -m pytest -q scripts/tests
```

The workflow also runs `node --test scripts/tests/runner-cache.mjs` with synthetic registry responses. This checks prefix routing and refusal of private requests, including after a visibility change. See the [live probe](runbooks/runner-cache.md) before enabling clients.

The tests invoke the Authentik blueprint and external route validators and the tools site renderer against
temporary manifests. They need no cluster or credentials. The CI Check Script
Tests workflow runs them for pull requests that change files under `scripts/`
or change the runner manifests or workflow itself. The runner test uses `kubectl kustomize`
to compare generated chart and image versions with the controller and existing runner.

`test_app_inventory.py` and the `test_secret_keys_*` cases in `test_ci_checks.py` pin the
edge cases of the two generated or gating checks:

- App inventory (`scripts/gen-app-inventory.py`). An app with no HelmRelease gets a dash for
  its image, because images in plain Deployments are not resolved. Route-only apps still
  show their gateway. A `ks.yaml` with no `spec.path`, a null spec or no content is still
  listed. Apps with the same name in different namespaces get one row each, sorted by
  namespace. `dependsOn` uses the entry's namespace first, then the Kustomization's, then the
  directory's. `*.sops.yaml` files and image names that are variables are skipped. A
  directory with a non-Kubernetes name is an error.
- Cluster secret keys (`scripts/check-cluster-secret-keys.py`). See
  [what it checks](cluster-secret-keys.md#what-it-checks) for the scoping rules the tests
  enforce. The rules cover a disabled and an enabled generator over one file, a Kustomization
  without a path, same-named apps in two namespaces, and a path to a missing directory.

To check the actual checkout after changing manifests, run:

```sh
python3 scripts/check-authentik-blueprints.py
python3 scripts/check-external-routes.py
python3 scripts/check-markdown-links.py
python3 scripts/check-cluster-secret-keys.py
```

`check-markdown-links.py` needs only Python. It fails on a relative link in a tracked
Markdown file whose target does not exist (fenced code and inline code are ignored), and
when a file under `docs/` or `docs/adr/` is missing from the index in
[README.md](README.md). A new doc gets its line in the index in the same PR.
