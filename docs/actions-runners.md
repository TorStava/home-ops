# Self-hosted GitHub Actions runners

The `actions-runners` namespace runs [Actions Runner Controller](https://github.com/actions/actions-runner-controller)
(ARC, `gha-runner-scale-set-controller`). Each job gets an ephemeral runner pod that ARC removes
when the job ends. Each scale set keeps a listener even when `minRunners: 0`.

| Workflow `runs-on` | Maximum runners per set |
| --- | --- |
| `k3s-runner` and `k3s-runner-2` (existing sets) | 4 each |
| `k3s-runner-docker` (existing Docker set) | 2 |
| `k3s-runner-<id>` and optionally `k3s-runner-<id>-docker` | 2 each by default |

The first two repositories keep their existing releases until a separate migration.
Only raise a maximum when host load is GREEN. Quotas can reduce concurrency below these maxima.

## Layout

| Folder | Holds |
| --- | --- |
| `kubernetes/apps/actions-runners/platform/` | PriorityClass `runners-low`, ResourceQuota, LimitRange, network policies, the ExternalSecret `gha-runner-app` |
| `kubernetes/apps/actions-runners/controller/` | the ARC controller HelmRelease |
| `kubernetes/apps/actions-runners/scale-sets/` | ResourceSet for new repositories, including optional Docker sets |
| `kubernetes/apps/actions-runners/repo-1/` | the scale set for the first repository |
| `kubernetes/apps/actions-runners/repo-2/` | the scale set for the second repository |
| `kubernetes/apps/actions-runners-docker/` | Docker platform and the existing Docker set |

## Add a repository

1. Choose an unused numeric slot from 3 through 20. Keep the mapping private. Tor installs the
   runner GitHub App on the repository or grants it access to all repositories under that installation.
   Only enable trusted private workflows. Require approval for fork PRs.
2. Tor adds the repository URL as `RUNNERS_REPO_<id>_URL` in the cluster secret store item.
   Before enabling the input, confirm the key has synced. For slot 3, this prints only a boolean.

   ```sh
   kubectl -n flux-system get secret cluster-secrets -o json | jq -e '.data | has("RUNNERS_REPO_3_URL")'
   ```

3. Add **one line** under `spec.inputs` in
   [resourceset.yaml](../kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml).
   For slot 3, replace the disabled example. Never repeat a slot.

   ```yaml
   - { id: 3 }
   ```

   To also run trusted Docker jobs, use e.g. `- { id: 3, docker: true, maxRunners: 1 }`
   instead. Read [Docker scale set](#docker-scale-set) first. The maximum applies separately
   to each set. Zero drains new work. Each Docker set adds another listener.
4. After reconciliation, [verify](#verify) the listener and run a small workflow with
   `runs-on: k3s-runner-3`. Docker jobs use `runs-on: k3s-runner-3-docker`.
   To retire a slot, move workflows off both labels, wait for jobs to finish, then remove
   the input and confirm its releases are gone before removing the store key.
   When retiring the last slot, restore the disabled example. An empty list makes
   the operator render once without an ID.

Flux substitutes variables before the operator expands the ResourceSet. The generated
OCIRepository and HelmRelease live in `flux-system`, where `valuesFrom` reads just the
corresponding `cluster-secrets` key into `githubConfigUrl`. A missing key fails that release.
Helm installs the chart into the appropriate runner namespace, where the App Secret lives.
The disabled input generates no objects. Do not use it to pause an existing set, since
the operator prunes objects that disappear from its output.

The [key list](../scripts/cluster-secrets.keys) reserves slots 3–20 for `valuesFrom`
and [both CI fixtures](../.github/workflows/flux-local.yaml) have placeholders.
CI caps the fleet at 20 listeners. Count three existing sets, one for each enabled slot
and one more for each Docker option. A set with `maxRunners: 0` still has a listener.
To extend the range, update all three lists and check listener capacity first.
See [cluster secret keys](cluster-secret-keys.md).

## Limits and isolation

- Baseline Pod Security is enforced on the namespace. Runner pods drop all capabilities, forbid privilege escalation, run as
  a fixed non-root user and get no Kubernetes API token (`automountServiceAccountToken: false`).
- No Docker socket and no Docker-in-Docker. Use the separate Docker label for trusted jobs that
  need a daemon. `sudo` and `apt-get` do not work either (no privilege escalation).
- `runners-low` has a negative value and does not preempt: runners wait behind normal workloads and may be evicted first.
- ResourceQuota covers 32 pods, CPU requests 8 / limits 16, memory requests 16Gi / limits 32Gi, ephemeral storage requests 20Gi /
  limits 40Gi. A runner pod requests 1 CPU, 2Gi memory and 2Gi ephemeral storage, with limits 3 CPU, 7Gi and 9Gi. The
  controller and **all** listeners count against this quota. With 20 listeners at 500m each and the controller
  at 500m, 5.5 CPUs of limits remain. Only one 3-CPU ordinary runner fits then. Extra jobs wait for
  capacity while ARC retries pod creation. Docker job pods have a separate quota.
- Egress of runner pods (label `app.kubernetes.io/component: runner`) is denied except DNS and HTTPS to the names in
  `platform/app/network.yaml`: GitHub, GitHub's content, the Actions service host (a separate variable: Cilium's `*` does not cross dots, so the content rule does not cover it) and Actions blob storage, GHCR, npm, PyPI, Packagist, Docker Hub, Quay, Node, mise and Sigstore for artifact attestations.
  The names come from `RUNNERS_*` Flux variables in `cluster-secrets`. Cilium learns addresses from DNS, so this is a
  strong filter, not a complete exfiltration boundary. A job that fails to reach a host needs that host added to the
  list: add a variable, never a literal name.
- Pods use `ndots: 1`, so lookups of external names do not walk the cluster search domains first.
- Private repositories only. In each repository set Settings > Actions > "Fork pull request workflows" to require approval,
  and never use `pull_request_target` with a checkout of PR code.

### Docker scale set

The existing set and generated Docker sets share `actions-runners-docker`.
Each pod has limits of 5 CPU and 10Gi across the runner and daemon.
The namespace allows four pods but limits of 10 CPU and 20Gi allow at most two
Docker jobs in total. A namespace-wide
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

1. Confirm the Docker CDN and APT variables reached the cluster Secret. Add missing endpoints
   using [cluster secret keys](cluster-secret-keys.md).
2. Check Flux reconciliation, the Docker namespace, quota, policies, ExternalSecret and HelmRelease.
   Verify the runner has `hostUsers: false`, no service-account token and no hostPath.
3. Run a temporary workflow using the repository's Docker label with
   `docker info` and `docker run --rm hello-world`, then run its Docker-based tests. In parallel,
   inspect the running pod with `kubectl -n actions-runners-docker exec <pod> -c runner -- cat
   /proc/self/uid_map`: the host offset must be nonzero and the range 65536. Confirm the token
   path is absent. Check a disallowed egress destination is blocked.
4. For a PSA re-check, try an otherwise identical disposable pod in a baseline-enforced test
   namespace and confirm Docker starts, not just that the pod is admitted. If it fails, record the
   failure, then repeat under privileged namespace enforcement. Clean up the test pod and namespace. Only
   lower the production label after the baseline Docker run works on the node.


## Playwright image follow-up

Use an `ubuntu-24.04` base. Install browser system dependencies and matching Playwright
browser revisions at image build time in a path readable by the runner. Jobs cannot
use `sudo` or install packages with `apt`. Rebuild when the pinned browser revisions change.

If a job must download browsers, review these HTTPS destinations, including redirects.
The names below are proposed variables only. No policy grants them yet.

| Proposed variable | Host to resolve for the pinned version |
| --- | --- |
| `RUNNERS_PLAYWRIGHT_CDN_DOMAIN` | Playwright CDN for browser builds, FFmpeg and Chrome for Testing |
| `RUNNERS_PLAYWRIGHT_DOWNLOAD_DOMAIN` | Microsoft PRSS download host for the ESRP mirror and redirects |
| `RUNNERS_PLAYWRIGHT_STORAGE_DOMAIN` | Google Cloud Storage host for the Chrome for Testing redirect |

Run `npx playwright install --dry-run` with the pinned package on the build host and
follow each URL with `curl -IL` there. Check the final hosts before proposing narrowly
scoped egress rules. Keep hostnames out of git.

## Credentials

The scale sets authenticate as a GitHub App (Administration read/write, Metadata read) installed on the selected
repositories or the entire account. The ExternalSecret `gha-runner-app` reads one store item, whose name is the `RUNNERS_APP_SECRET_ITEM`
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
registers against). Confirm each required key reached the live Secret before enabling the set
(see [cluster secret keys](cluster-secret-keys.md)).

## Preview a change

Use the Flux Operator CLI matching the deployed version. Flux Local checks the
Kustomization and ResourceSet manifest. Expand an enabled example separately to
check the generated chart sources and releases. Kustomize copies the chart spec and both
images from the existing Docker manifests into each input. Renovate tracks those manifests.
The local reference resources are excluded from the output. CI checks the generated chart tag
against the controller and the runner image against the first set. Renovate groups both
ARC charts in one PR. Keep them together because a minor mismatch can delete live sets.
Keep the version sources or replace them before migrating the hand-managed sets.

```sh
app=kubernetes/apps/actions-runners/scale-sets/app
kubectl kustomize --load-restrictor LoadRestrictionsNone "$app" |
  yq '.spec.inputs = [.spec.inputs[0]] | .spec.inputs[0].disabled = false | .spec.inputs[0].docker = true' |
  flux-operator build rset -f - | kubectl apply --dry-run=server -f -
```

## Verify

```sh
kubectl -n flux-system get resourceset actions-runner-sets
kubectl -n flux-system get helmreleases -l resourceset.fluxcd.controlplane.io/name=actions-runner-sets
kubectl -n actions-runners get autoscalingrunnersets,pods
kubectl -n actions-runners-docker get autoscalingrunnersets,pods
kubectl -n actions-runners get resourcequota actions-runners
```

An idle scale set shows the controller and one listener pod, no runner pods. A workflow with `runs-on: k3s-runner` makes a
runner pod appear and vanish after the job. Check that the pod mounts no service account token
(`/var/run/secrets/kubernetes.io` is absent) and that a request to a host outside the list times out.
