# Self-hosted GitHub Actions runners

The `actions-runners` namespace runs [Actions Runner Controller](https://github.com/actions/actions-runner-controller)
(ARC, `gha-runner-scale-set-controller`) and one runner scale set per repository. A workflow opts in with
`runs-on: k3s-runner` for the first repository or `runs-on: k3s-runner-2` for the second. Runners are ephemeral: one pod per job, deleted when the job ends. A scale set starts at 0 pods
(`minRunners: 0`) and grows to 4 (`maxRunners: 4`), subject to the shared quota. Raise the maximum and quota only
when the host load is GREEN.

## Layout

| Folder | Holds |
| --- | --- |
| `kubernetes/apps/actions-runners/platform/` | PriorityClass `runners-low`, ResourceQuota, LimitRange, network policies, the ExternalSecret `gha-runner-app` |
| `kubernetes/apps/actions-runners/controller/` | the ARC controller HelmRelease |
| `kubernetes/apps/actions-runners/repo-1/` | the scale set for the first repository |
| `kubernetes/apps/actions-runners/repo-2/` | the scale set for the second repository |

## Limits and isolation

- Baseline Pod Security is enforced on the namespace. Runner pods drop all capabilities, forbid privilege escalation, run as
  a fixed non-root user and get no Kubernetes API token (`automountServiceAccountToken: false`).
- No Docker socket and no Docker-in-Docker. A job that needs `docker build` stays on a GitHub-hosted runner until a
  rootless builder exists. `sudo` and `apt-get` do not work either (no privilege escalation).
- `runners-low` has a negative value and does not preempt: runners wait behind normal workloads and may be evicted first.
- ResourceQuota: 12 pods, CPU requests 8 / limits 16, memory requests 16Gi / limits 32Gi, ephemeral storage requests 20Gi /
  limits 40Gi. A runner pod requests 1 CPU, 2Gi memory and 2Gi ephemeral storage, with limits 3 CPU, 7Gi and 9Gi. The
  controller and listeners count against the same quota. CPU, memory and ephemeral-storage limits allow four runners
  at once across both sets; a fifth waits for quota. Raising `maxRunners` beyond four also requires raising the quota.
- Egress of runner pods (label `app.kubernetes.io/component: runner`) is denied except DNS and HTTPS to the names in
  `platform/app/network.yaml`: GitHub, GitHub's content, the Actions service host (a separate variable: Cilium's `*` does not cross dots, so the content rule does not cover it) and Actions blob storage, GHCR, npm, PyPI, Packagist, Docker Hub, Quay, Node and mise.
  The names come from `RUNNERS_*` Flux variables in `cluster-secrets`. Cilium learns addresses from DNS, so this is a
  strong filter, not a complete exfiltration boundary. A job that fails to reach a host needs that host added to the
  list: add a variable, never a literal name.
- Pods use `ndots: 1`, so lookups of external names do not walk the cluster search domains first.
- Private repositories only. In each repository set Settings > Actions > "Fork pull request workflows" to require approval,
  and never use `pull_request_target` with a checkout of PR code.

The second repository’s test suite includes Docker-based `test/jump-host.sh`, `test/docker-network-sweep.sh`,
`test/docker-prune.sh` and `test/tv-host.sh`. These tests cannot run on these runners without Docker.

## Credentials

The scale sets authenticate as a GitHub App (Administration read/write, Metadata read) installed only on the named
repositories. The ExternalSecret `gha-runner-app` reads one store item, whose name is the `RUNNERS_APP_SECRET_ITEM`
variable, with the fields `github_app_id`, `github_app_installation_id` and `github_app_private_key`. Runner pods never see
these; only the controller and listener use them. Rotate the key yearly: generate a new one, update the field, and
the secret refreshes within minutes (restart the listener pod if registration fails afterwards).

## Variables

All live in the store's cluster secret item and are listed in `scripts/cluster-secrets.keys`:
`RUNNERS_GITHUB_DOMAIN`, `RUNNERS_GITHUB_CONTENT_DOMAIN`, `RUNNERS_ACTIONS_SERVICE_DOMAIN`, `RUNNERS_ACTIONS_BLOB_DOMAIN`, `RUNNERS_GHCR_DOMAIN`,
`RUNNERS_NPM_DOMAIN`, `RUNNERS_PYPI_DOMAIN`, `RUNNERS_PYPI_FILES_DOMAIN`, `RUNNERS_PACKAGIST_DOMAIN`,
`RUNNERS_DOCKER_DOMAIN`, `RUNNERS_DOCKER_CDN_DOMAIN`, `RUNNERS_QUAY_DOMAIN`, `RUNNERS_NODE_DOMAIN`, `RUNNERS_MISE_DOMAIN` (service root hostnames, no wildcard; the policy
adds the subdomain patterns), `RUNNERS_APP_SECRET_ITEM`, and `RUNNERS_REPO_<n>_URL` (the repository URL a scale set
registers against). Add each to the store and confirm it reached the live Secret before merging
(see [cluster secret keys](cluster-secret-keys.md)).

## Add a repository

1. Install the GitHub App on the repository ("Only select repositories").
2. Add `RUNNERS_REPO_<n>_URL` to the store; add the name to `scripts/cluster-secrets.keys` and a placeholder to both
   fixtures in `.github/workflows/flux-local.yaml`.
3. The chart names every object after `runnerScaleSetName`, so two scale sets named `k3s-runner` cannot share a
   namespace. For a new repository either give it its own namespace (copy `platform/`, `controller` is shared only
   within a namespace, so it needs its own too) or a distinct name with a matching `runs-on` label. The second set already uses `k3s-runner-2`.
   Copy `repo-1/` to `repo-<n>/`, rename the Kustomization, OCIRepository and HelmRelease, change the URL variable and
   list the folder in `kustomization.yaml`.
4. Regenerate the inventory if needed: `python3 scripts/gen-app-inventory.py`.

## Verify

```sh
kubectl -n actions-runners get autoscalingrunnersets,pods
kubectl -n actions-runners get resourcequota actions-runners
```

An idle scale set shows the controller and one listener pod, no runner pods. A workflow with `runs-on: k3s-runner` makes a
runner pod appear and vanish after the job. Check that the pod mounts no service account token
(`/var/run/secrets/kubernetes.io` is absent) and that a request to a host outside the list times out.
