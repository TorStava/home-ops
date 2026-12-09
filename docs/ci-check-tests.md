# CI check script tests

From the repository root, with pytest and PyYAML installed in your Python
environment, run:

```sh
python3 -m pytest -q scripts/tests
```

The tests invoke the Authentik blueprint and external route validators and the tools site renderer against
temporary manifests. They need no cluster or credentials. The CI Check Script
Tests workflow runs them for pull requests that change files under `scripts/`
or change the workflow itself.

To check the actual checkout after changing manifests, run:

```sh
python3 scripts/check-authentik-blueprints.py
python3 scripts/check-external-routes.py
```
