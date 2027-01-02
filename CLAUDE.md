# home-ops

A single-node home Kubernetes cluster (Talos Linux, Flux GitOps, Cilium), built from a cluster template. The repo is **public**: never put domains, IP addresses, hostnames, node names, account or object ids, usernames, private repo names or secret-store item names in a file, commit message, PR text or comment. Use `${SECRET_DOMAIN}`-style Flux variables, and `192.0.2.x` / `example.com` in examples.

## Layout

- `kubernetes/apps/<namespace>/<app>/`: one folder per app. `ks.yaml` is the Flux Kustomization; `app/` holds `helmrelease.yaml`, `externalsecret.yaml`, routes and `kustomization.yaml`.
- `kubernetes/components/`: shared Kustomize components (`common`, `cnpg`, `dragonfly`, `gatus`, `keda`, `volsync`). Each has its own README or is small enough to read.
- `kubernetes/flux/`: the cluster entry point (`cluster/ks.yaml`, `meta/`).
- `talos/`, `bootstrap/`, `templates/`, `makejinja.toml`: node config, first install and the template renderer.
- `scripts/`: CI checks, generators and operator tools; [scripts/README.md](scripts/README.md) lists each with its workflow and local command.
- `.taskfiles/` + `Taskfile.yaml`: operator tasks (`task --list`). `.mise.toml` pins the tools.

## How a change flows

1. Branch, edit, open a PR to `main`. Renovate opens the dependency PRs the same way (config: `.renovaterc.json5`).
2. CI runs `Flux Local` (test and diff of every HelmRelease and Kustomization), plus path-scoped checks for Authentik blueprints and for routes on the public gateway.
3. After merge, Flux pulls `main` and reconciles. Nothing is applied by hand except what the PR lists as a post-merge step.
4. Secrets come from ExternalSecrets (cluster-wide variables land in `cluster-secrets` and are substituted into every child Kustomization). Files under `*.sops.yaml` are SOPS-encrypted.

## Validate before you push

- Run `flux-local` as CI does: `flux-local test --enable-helm --all-namespaces --path kubernetes/flux/cluster`, and `flux-local diff helmrelease|kustomization` against `main`. `.github/workflows/flux-local.yaml` has the pinned image and the CI-only fixture for `cluster-secrets`: without it, substituted variables are null and chart schema checks fail for unrelated reasons. To reproduce CI, (1) write a `cluster-secrets` Secret manifest with placeholder `stringData` under `kubernetes/components/common/`, and (2) add it to that component's `resources` (CI does both, in the PR and the `main` checkout for the diff). Never commit either. `flux build kustomization --dry-run` skips Secret-based substitution (without `--dry-run` it queries the cluster API); see `.claude/rules/cluster.md`.
- Green flux-local does not check CRD field types. For a CNPG, Dragonfly or similar custom resource, render with `flux build kustomization … --dry-run` and `kubectl apply --dry-run=server`.
- `task check` runs every repo check CI runs (blueprints, external routes, Markdown links, secret keys, kubeconform, alert rules, script tests), one PASS/FAIL/SKIP line each; see `docs/ci-check-tests.md`. One check alone: `task check -- external-routes`. The Python checks need PyYAML (`pip install pyyaml pytest`, or the repo's venv).
- Renovate config: `npx --package renovate renovate-config-validator --strict`.

## Rules

- A new route on the public gateway needs a line in `scripts/external-routes.allowlist` in the same PR.
- A change that needs a manual step after merge (patch, backup, trigger) lists it in the PR body.
- Every change ships its docs: `docs/` for operator notes, `docs/adr/` for decisions, `GLOSSARY.md` for terms.
- A new `docs/<name>.md` also needs its `!/docs/<name>.md` line in `.gitignore` (`/docs/*` is ignored), or git silently skips it.
- Conventional commits. Squash merge: the commit bodies become history, so keep them true.
- Never print a secret value; compare with `[ a = b ]`, list keys with `jq '.data|keys'`.

## Where things are written down

- `docs/apps.md`: generated app inventory; regenerate with `python3 scripts/gen-app-inventory.py` after app manifest changes.
- `docs/README.md`: the index of every operator doc and ADR; add a line for a new doc (CI checks it, and relative Markdown links).
- `docs/`: `adr/` (decisions), `logs.md` and `logs-backup.md` (logging), `fleet-status-page.md`, `immich-direct.md`, `wp-test.md`, `talos-reboot-investigation.md`.
- `docs/runbooks/`: recovery and upgrade procedures, including [Talos etcd restore](docs/runbooks/restore-etcd.md) and the [Talos and Kubernetes upgrade](docs/runbooks/upgrade-talos-kubernetes.md).
- `GLOSSARY.md`: access groups and other terms.
- `.claude/rules/<area>.md`: one-line lessons per area (cluster, database, taskfiles, observability, authentik, renovate). Claude loads a file when you touch the paths its frontmatter lists; read the match before editing those files.
