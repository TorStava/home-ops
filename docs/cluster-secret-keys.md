# Cluster secret keys check

Flux substitutes `${VAR}` in every Kustomization from the `cluster-secrets` Secret, filled by an
ExternalSecret from the secret store. The substitution is strict: a variable the Secret lacks
fails the post-build step of every Kustomization that uses it. flux-local cannot catch this,
because its CI fixture (in `.github/workflows/flux-local.yaml`) supplies a placeholder for each
variable. Two incidents (#1387, #1389) merged a new `SECRET_DOMAIN_*` before the key existed in
the store and were reverted.

`scripts/check-cluster-secret-keys.py` closes that gap. It runs in the `Cluster Secret Keys`
workflow for PRs that touch `kubernetes/`, the script, the list or the flux-local workflow.

## What it checks

It collects every `${VAR}` under `kubernetes/` where `VAR` starts with `SECRET_` or is a key the
flux-local fixture supplies, and compares the names with `scripts/cluster-secrets.keys`: the
names (never values) of the keys in the live Secret. An unknown name fails the check, with the
files that use it.

The following references do not require a key in the live Secret.

- `$${VAR}`, the escaped form that Flux leaves as a literal `${VAR}`.
- `${VAR:-default}`, `${VAR:=default}` and `${VAR-default}`, which cannot fail when unset.
- Names supplied by `postBuild.substitute` in every Kustomization that substitutes the reference.
- Resources with the annotation or label `kustomize.toolkit.fluxcd.io/substitute: disabled`.
  The check evaluates each YAML document, each item in a Kubernetes `List` and each generated
  ConfigMap separately. The `List` wrapper's metadata does not apply to its items.
- Secret generator inputs, which Kustomize base64-encodes before Flux runs substitution.

The check follows each use of a shared file, including `patches.path`, built-in generators
listed under `generators` and the legacy `bases`, `env`, `patchesStrategicMerge` and
`patchesJson6902.path` fields. For example, a file used
by a Secret generator can also patch a ConfigMap. The patch consumer still needs the keys
in the patch when substitution is enabled.

Each overlay can change substitution through `commonAnnotations`, `labels` or `commonLabels`.
An overlay that changes a disabled annotation to `enabled` still leaves substitution off if
the resource also has a disabled label.

For patched builds, components that set substitution, and generator merges or replacements,
the check uses `kubectl kustomize` to see which keys remain in resources with substitution
enabled. This includes ordinary resources and generated ConfigMaps. For example, removing
all labels can re-enable a ConfigMap without naming the substitution label in the patch.
The check applies Flux `spec.patches` and `spec.components` in a temporary copy.

Consumers are found by `spec.path`, never by Kustomization name. Two apps with the same name
in different namespaces keep separate `postBuild.substitute` names. A Flux Kustomization
without `spec.path` (or with an empty one) is not a consumer, so its substitute names excuse
nothing. The pathless Kustomizations in the real tree (the CRD ones under
`kubernetes/apps/database/`) build another GitRepository, so skipping them is right. A
pathless Kustomization on this repo's own source would build the whole repo; that case is
not modelled.

A disabled generator skips only its own input file. Another generator or resource that uses the
same file, even in the same `kustomization.yaml`, still has its references checked.
A `spec.path` that points to a missing directory builds nothing and is not an error.

Variables from a `substituteFrom` ConfigMap are only checked if they start with `SECRET_` or
appear in the fixture, so give them other names.

## Adding a key

1. Add the key to the secret store and wait for the ExternalSecret to sync it. Confirm it is in
   the Secret: `kubectl -n flux-system get secret cluster-secrets -o json | jq '.data|keys'`.
   Never print values.
2. Add the name to `scripts/cluster-secrets.keys` in the same PR as the manifest that uses it. For runner
   attestation egress, the key is `RUNNERS_SIGSTORE_DOMAIN`.
3. If the flux-local fixture needs a placeholder for it, add one in both places in
   `.github/workflows/flux-local.yaml`.
4. Put the store step in the PR body. Do not merge until the key is live in the Secret.

## Reserved runner URLs

Lines marked `# valuesFrom only` reserve [runner slots](actions-runners.md#add-a-repository).
These names are excluded from the strict substitution check’s list of live keys.
Keep the reservations when refreshing the list. Verify each URL key in the live Secret
before enabling its input. The generated HelmRelease reads it directly using `valuesFrom`.
CI checks that each reserved key appears in both fixtures and each input uses a unique
reserved slot with valid options. Leave the marker in place when the slot becomes active.

## Refreshing the list

```sh
kubectl -n flux-system get secret cluster-secrets -o json | jq -r '.data|keys[]'
```

Compare the output with the committed list. For every reserved slot, including active
slots, keep only the entry marked `# valuesFrom only`. CI rejects a second, unmarked
entry because a strict reference could break when the slot retires. Remove any other
unmarked keys that are no longer live.

## Run it

Install `kubectl` for local rendering. No cluster connection is needed.

```sh
pip install pyyaml
python3 scripts/check-cluster-secret-keys.py
```

Tests: `python3 -m pytest -q scripts/tests` (see [CI check script tests](ci-check-tests.md)).
