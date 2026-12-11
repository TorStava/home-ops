# Self-hosted GitHub Actions runners

The `actions-runners` namespace runs [Actions Runner Controller](https://github.com/actions/actions-runner-controller)
(ARC, `gha-runner-scale-set-controller`) and one runner scale set per repository, plus an isolated Docker scale set for the second repository. A workflow opts in with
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
| `kubernetes/apps/actions-runners-docker/` | isolated Docker scale set for the second repository |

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
  `platform/app/network.yaml`: GitHub, GitHub's content, the Actions service host (a separate variable: Cilium's `*` does not cross dots, so the content rule does not cover it) and Actions blob storage, GHCR, npm, PyPI, Packagist, Docker Hub, Quay, Node, mise and Sigstore for artifact attestations.
  The names come from `RUNNERS_*` Flux variables in `cluster-secrets`. Cilium learns addresses from DNS, so this is a
  strong filter, not a complete exfiltration boundary. A job that fails to reach a host needs that host added to the
  list: add a variable, never a literal name.
- Pods use `ndots: 1`, so lookups of external names do not walk the cluster search domains first.
- Private repositories only. In each repository set Settings > Actions > "Fork pull request workflows" to require approval,
  and never use `pull_request_target` with a checkout of PR code.

### Docker scale set

The Docker-based tests of the second repository may use `runs-on: k3s-runner-docker`.
This set has zero idle runners and a maximum of two. Its separate `actions-runners-docker`
namespace has a four-pod quota and caps CPU, memory and ephemeral storage. A namespace-wide
NetworkPolicy denies ingress and egress; the runner-specific Cilium policy allows DNS and the
same HTTPS destinations as the ordinary runners. The Docker namespace also allows the registry CDN over HTTPS and the package archive and security
repositories over HTTP and HTTPS, using the three additional `RUNNERS_*` variables below. HTTP is
limited to those two hosts; APT verifies signed package indexes. Add variables to the policy, key
list and both CI fixtures if tests need additional endpoints.

The Docker daemon uses a pinned rootless Docker image with a shared pod-local socket and work directory;
there is no host socket or hostPath. The runner gets no service-account token. ARC needs the App
credential Secret in the namespace and creates a short-lived registration Secret per runner; no
other Secrets are supplied to the job containers. The existing controller and its listener run in
`actions-runners`. The nested mapping covers IDs 0–65534, including the unprivileged account used by package tools.

**Node escape risk:** the daemon sidecar uses an unmasked proc mount and unconfined seccomp and AppArmor profiles, plus one TUN device. A malicious job controls that
Docker daemon and could attempt to exploit the kernel or runtime, potentially reaching the node and
other workloads. `hostUsers: false` maps pod IDs to unprivileged host IDs, reducing the impact of
container root and capabilities on the host, but is not a security boundary against kernel flaws.
Use only trusted workflows and repositories. Do not add host mounts, host namespaces, or a service
account token. The pod's aggregate resource limits bound the rootless daemon and its children;
rootless Docker does not provide per-container cgroup limits here.

A live smoke on the current node admitted baseline but the default seccomp profile blocked
RootlessKit with `operation not permitted`. A non-privileged daemon with an unmasked proc mount,
unconfined profiles and a TUN device succeeded under privileged namespace enforcement. The
subordinate ID ranges fit within the 65,536 IDs mapped into the pod. Baseline rejects the
unconfined profiles; a future node-local seccomp profile may allow a lower enforcement level.

### Post-merge and smoke test

1. Add the three new Docker CDN and APT `RUNNERS_*` variables below to the secret store and confirm
   they reached the cluster Secret before merge. Confirm the remaining `RUNNERS_*` variables exist; add only
   genuinely missing endpoints using [cluster secret keys](cluster-secret-keys.md). The App is
   already installed on the second repository.
2. Reconcile Flux and check the new namespace, quota, policies, ExternalSecret and HelmRelease.
   Verify the runner has `hostUsers: false`, no service-account token and no hostPath.
3. Run a temporary workflow in the second repository using `runs-on: k3s-runner-docker` with
   `docker info` and `docker run --rm hello-world`, then run its Docker-based tests. In parallel,
   inspect the running pod with `kubectl -n actions-runners-docker exec <pod> -c runner -- cat
   /proc/self/uid_map`: the host offset must be nonzero and the range 65536. Confirm the token
   path is absent. Check a disallowed egress destination is blocked.
4. For a PSA re-check, try an otherwise identical disposable pod in a baseline-enforced test
   namespace and confirm Docker starts, not just that the pod is admitted. If it fails, record the
   failure, then repeat under privileged namespace enforcement. Clean up the test pod and namespace. Only
   lower the production label after the baseline Docker run works on the node.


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
`RUNNERS_DOCKER_DOMAIN`, `RUNNERS_DOCKER_CDN_DOMAIN`, `RUNNERS_DOCKER_LEGACY_CDN_DOMAIN`,
`RUNNERS_APT_ARCHIVE_DOMAIN`, `RUNNERS_APT_SECURITY_DOMAIN`, `RUNNERS_SIGSTORE_DOMAIN`, `RUNNERS_QUAY_DOMAIN`, `RUNNERS_NODE_DOMAIN`, `RUNNERS_MISE_DOMAIN` (service root hostnames, no wildcard; the policy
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
