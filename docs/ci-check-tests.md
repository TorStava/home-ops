# CI check script tests

From the repository root, with kubectl available and pytest and PyYAML installed, run:

```sh
python3 -m pytest -q scripts/tests
```

The workflow also runs `node --test scripts/tests/runner-cache.mjs` with synthetic registry responses. This checks prefix routing and refusal of private requests, including after a visibility change. See the [live probe](runbooks/runner-cache.md) before enabling clients.

The tests invoke the Authentik blueprint, external route and cluster-secret key validators, the app inventory
generator and the tools site renderer against temporary manifests. Inventory tests cover apps without a
HelmRelease, Kustomizations without a path or spec, identical app names across namespaces, `dependsOn`
namespace order, gateway filtering, image-name parsing, invalid directory names and stale Markdown output.
Cluster-secret key tests cover shared generator inputs, including enabled and disabled generators in the
same build, and require every substituting consumer to supply a key locally or in the cluster-wide list.
They also cover Kustomizations with a missing or empty `spec.path`, a path to a missing directory, a null
`postBuild.substitute`, and ks files with empty, list or GitRepository documents.
They need no cluster or credentials. The CI Check Script Tests workflow runs them for pull requests
that change files under `scripts/` or modify `talos/scripts/onvif-set-bitrate.sh`, the runner manifests
or the workflow itself.

The ONVIF tests use a mock camera to check profile and encoder tokens, including tokens that need
XML escaping. They inspect the outgoing XML to verify that only `RateControl/BitrateLimit` changes
and vendor namespace bindings survive. The script checks the selected encoder's bitrate on readback.
Unrelated SOAP headers cannot mask a different value. HTTP errors and SOAP faults fail the run.

The runner test uses `kubectl kustomize` to compare generated chart and image versions with the
controller and existing runner.

## Run every check before you push

`task check` runs the checks CI runs against this checkout and prints one line per check:

```text
PASS authentik-blueprints
FAIL external-routes
    not allow-listed: kubernetes/apps/<ns>/<app>/httproute.yaml HTTPRoute/<name> spec
SKIP alert-rules: the Docker daemon is not reachable
...
1 failed: external-routes
```

It runs every check even after one fails, prints a failed check's output under its `FAIL` line, and
exits 1 when any check failed. `task check -- external-routes markdown-links` runs only the named
checks; `task check -- --verbose` also prints the output of passing checks. The runner is
`scripts/check-all.py`; a new CI check gets its entry in its `CHECKS` list in the same PR.

| Check | Runs | Needs |
| --- | --- | --- |
| `authentik-blueprints` | `scripts/check-authentik-blueprints.py` | PyYAML |
| `external-routes` | `scripts/check-external-routes.py` | PyYAML |
| `markdown-links` | `scripts/check-markdown-links.py` | Python |
| `adr-numbers` | `scripts/check-adr-numbers.py` | Python |
| `cluster-secret-keys` | `scripts/check-cluster-secret-keys.py` | PyYAML, kubectl |
| `wp-public-zone-safety` | `scripts/check-wp-public-zone-safety.py` | PyYAML, jq, curl |
| `app-inventory` | `scripts/gen-app-inventory.py --check`, then `--gaps` | PyYAML |
| `tools-site` | `scripts/render-tools-site.py --check` | PyYAML |
| `alert-rules` | `scripts/test-alert-rules.py` ([alert rule tests](alert-rule-tests.md)) | PyYAML, Docker |
| `kubeconform` | flux-local render of a scratch copy, then `scripts/check-kubeconform.py` ([kubeconform](kubeconform.md)) | PyYAML, Docker, kubeconform, git |
| `script-tests` | `python3 -m pytest -q scripts/tests` | PyYAML, pytest, kubectl, jq, curl, openssl; flux-operator CLI optional (without it the ResourceSet render test is skipped and the check still prints `PASS`) |
| `runner-cache` | `node --test scripts/tests/runner-cache.mjs` | node |

The tools are pinned in `.mise.toml`, except curl, openssl, node (`runner-cache`) and Docker (`alert-rules`, `kubeconform`), which come from the system. PyYAML and pytest go into the repo's venv
(`pip install pyyaml pytest` with mise active). A check whose tool is missing prints
`SKIP <check>: <reason>` and does not fail the run; a missing Python module (PyYAML, pytest) is a
`FAIL` with the `pip install` hint, so a bare setup cannot pass; `task check -- --strict` counts a skip as a
failure. The `kubeconform` check copies the tracked and untracked (not ignored) files to a temporary
directory (git signing is off for its scratch commit), so the CI fixture never touches your checkout; it takes a few minutes.

Not covered: Flux Local (run it as `CLAUDE.md` shows), the YAML and shell lint workflow
([CI lint checks](ci-lint.md)), and the image build and end-to-end workflows.

`check-markdown-links.py` needs only Python. It fails on a relative link in a tracked
Markdown file whose target does not exist (fenced code and inline code are ignored), and
when a file under `docs/` or `docs/adr/` is missing from the index in
[README.md](README.md). A new doc gets its line in the index in the same PR.

## ADR numbers

`task check -- adr-numbers` runs it with the rest; alone it is `python3 scripts/check-adr-numbers.py`.

`check-adr-numbers.py` needs only Python. ADRs are `docs/adr/NNNN-title.md`, numbered
from 0001 without gaps. The check fails, naming the files, on two ADRs with the same
number, on a skipped number, and on a file in `docs/adr/` whose name starts with digits
but not in the four-digit form. The ADR Numbers workflow runs it for pull requests that
change `docs/adr/`, and for pushes to `main`, so a clash that lands turns `main` red.
Before opening an ADR PR, take the next free number on `main`. A check that passed
before another PR merged the same number is stale: merge `main` and re-run it before
this PR merges, and renumber yours (and its line in [README.md](README.md)) if it
fails.

## Flux Local Success (required check)

`Flux Local Success` in `.github/workflows/flux-local.yaml` is the only required check
of the Flux Local workflow. It needs `pre-job`, `test` and `diff`, and passes only when
`pre-job` succeeded and `test` and `diff` either succeeded (the PR modified something
under `kubernetes/`) or were skipped because it modified nothing there. A failed,
cancelled or unexpectedly skipped job turns it red, so a failing `pre-job` can no longer
slip through as two skipped jobs. `pre-job` uses `any_modified`, which counts deleted
files, so a PR that only deletes manifests still runs the tests.
