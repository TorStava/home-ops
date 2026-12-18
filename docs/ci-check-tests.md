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

To check the actual checkout after changing manifests, run:

```sh
python3 scripts/check-authentik-blueprints.py
python3 scripts/check-external-routes.py
python3 scripts/check-markdown-links.py
python3 scripts/check-cluster-secret-keys.py
python3 scripts/check-adr-numbers.py
```

`check-markdown-links.py` needs only Python. It fails on a relative link in a tracked
Markdown file whose target does not exist (fenced code and inline code are ignored), and
when a file under `docs/` or `docs/adr/` is missing from the index in
[README.md](README.md). A new doc gets its line in the index in the same PR.

## ADR numbers

`check-adr-numbers.py` needs only Python. ADRs are `docs/adr/NNNN-title.md`, numbered
from 0001 without gaps. The check fails, naming the files, on two ADRs with the same
number, on a skipped number, and on a file in `docs/adr/` whose name starts with digits
but not in the four-digit form. The ADR Numbers workflow runs it for pull requests that
change `docs/adr/`, and for pushes to `main`, so a clash that lands turns `main` red.
Before opening an ADR PR, take the next free number on `main`. A check that passed
before another PR merged the same number is stale: merge `main` and re-run it before
this PR merges, and renumber yours (and its line in [README.md](README.md)) if it
fails.
