# Kubeconform schema check

Flux Local proves every Kustomization and HelmRelease renders, but not that the objects have valid
field types. The Kubeconform workflow renders the whole cluster the same way and validates it with
[kubeconform](https://github.com/yannh/kubeconform): the Kubernetes schemas plus the
[Datree CRD catalog](https://github.com/datreeio/CRDs-catalog) for CNPG, KEDA, VolSync, Gateway API,
Dragonfly and the rest. A wrong type (`'100'` where a string is needed, a number where KEDA wants a
string) or an unknown field fails the PR. The job fails on any unlisted failure; making it a required check in branch protection is a repository setting.

## How it runs

The workflow (`.github/workflows/kubeconform.yaml`) runs on pull requests that touch `kubernetes/**`,
the check script, its allow-list or the two workflows it reads. Docs-only PRs skip it. A new push
cancels the run in progress; the job times out after 20 minutes.

1. `python3 scripts/check-kubeconform.py fixture` writes the CI-only `cluster-secrets` fixture. The
   values come from the heredoc in `.github/workflows/flux-local.yaml`, so there is one copy.
2. `flux-local build all` renders every Kustomization and HelmRelease. flux-local replaces each
   secret value with a `..PLACEHOLDER_<KEY>..` marker.
3. `python3 scripts/check-kubeconform.py check rendered.yaml` swaps each marker for its fixture value
   (so a host name is a host name, a port a number), runs kubeconform with `-strict`, and compares the
   failures with `scripts/kubeconform.allowlist`.

The catalog URL is pinned to a commit of the Datree repo, and kubeconform to a release with a checksum.
Update both on purpose (a catalog bump can surface new failures). Kinds with no schema in either
source are skipped (`-ignore-missing-schemas`), and `Secret` is skipped.

## Run it locally

Needs Docker, `kubeconform` and PyYAML. Work in a scratch copy of the checkout, because the fixture
edits `kubernetes/components/common/` (never commit that):

```sh
cp -r . /tmp/kc && cd /tmp/kc
python3 scripts/check-kubeconform.py fixture
docker run --rm --user "$(id -u)" -e HOME=/tmp -e GIT_CONFIG_COUNT=1 \
  -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/w -v "$PWD":/w -w /w \
  ghcr.io/allenporter/flux-local:v8.4.0 build all /w/kubernetes/flux/cluster --enable-helm \
  --output-file /w/rendered.yaml
python3 scripts/check-kubeconform.py check rendered.yaml
```

The copy needs a real `.git` directory (flux-local calls `git rev-parse`); in a worktree, replace the
`.git` file with `git init` and a commit.

## The allow-list

`scripts/kubeconform.allowlist` has one line per failure that is not a defect, each with a reason:
`<Kind> <name-glob> <json-pointer>[ props=<a,b>]  # <reason>`. A resource is allowed only when every
error is covered by a line, so a new kind of error on the same object still fails. A plain line covers
its pointer and everything under it (used for render artifacts). A `props=` line covers only the
"additional properties ... not allowed" error at exactly that pointer, and only when the rejected
names are exactly the listed ones.

Empty and comment-only YAML documents in the render, and the stray `Pulled:`/`Digest:` document
flux-local emits for each OCI chart, are dropped before validation. A nonempty document with no `kind` is not: kubeconform reports it and the check fails. A line that no
longer matches anything fails the check; delete it. To allow a new failure, first decide whether it is
real: fix it if so, and list it only when the render, not the manifest, is wrong. A new line also
needs the expected list in `test_repo_allowlist_only_exempts_pushsecret_selector` in
`scripts/tests/test_kubeconform.py` updated, or the script tests fail.

The remaining exception is the `lets-encrypt-tls` PushSecret. Flux expands
`${SECRET_DOMAIN/./-}` in the secret name, but flux-local leaves the expression in place.
`scripts/tests/test_kubeconform.py` pins this exact exception because a plain entry for a whole
container would also hide errors in its `securityContext`. Remove the exception and update the
test when flux-local supports the replacement.

## Fixture types

`check-kubeconform.py check` substitutes the fixture values into the YAML text; neither flux-local nor
kubeconform does. flux-local puts a `..PLACEHOLDER_<KEY>..` marker in place of each value and writes
the render without the manifest's original quotes. The first fixture copy in the Flux Local workflow,
the one the script reads, needs inner quotes for KEDA trigger metadata and CNPG `max_connections`.
For example, `SCALER_THRESHOLD: '"80"'` inserts `"80"` so the YAML parser reads a string.
`CNPG_DISABLED_SERVICES` supplies the component's default list as YAML text. The second copy, in the
diff job, keeps the same quotes only so the 2 copies keep the same values.
These fields now go through schema validation without exceptions.

## Container security settings

Kubernetes ignored the container-level `fsGroup` and `fsGroupChangePolicy` fields removed from
Tdarr, Tdarr Node, both Bambu Studio containers, the pgAdmin init container and the
Pi-hole exporter. Existing pod settings are unchanged. Adding a pod-level group can change
ownership on mounted volumes and needs a separate storage check.

The dnscrypt-proxy container and Pi-hole exporter still have writable root filesystems.
Kubernetes ignored the removed `readOnlyRootFileSystem` spelling. Before enabling
`readOnlyRootFilesystem`, compare writable and read-only startup with the same mounts and
inspect writes as described in the [cluster rules](../.claude/rules/cluster.md). Follow-up:
[#1902](https://github.com/TorStava/home-ops/issues/1902).
