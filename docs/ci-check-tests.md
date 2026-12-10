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
python3 scripts/check-markdown-links.py
python3 scripts/check-cluster-secret-keys.py
```

`check-markdown-links.py` needs only Python. It fails on a relative link in a tracked
Markdown file whose target does not exist (fenced code and inline code are ignored), and
when a file under `docs/` or `docs/adr/` is missing from the index in
[README.md](README.md). A new doc gets its line in the index in the same PR.
