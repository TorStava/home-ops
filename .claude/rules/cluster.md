---
paths:
  - "kubernetes/apps/**"
  - "kubernetes/components/**"
  - "kubernetes/flux/**"
---

# Cluster lessons

- Flux substitution: a `${VAR}` inside a `configMapGenerator` file is replaced like any other manifest text when the Kustomization has `postBuild.substituteFrom`; `$VAR` is left alone. A script or config that needs a literal `${VAR}` gets the generatorOptions annotation `kustomize.toolkit.fluxcd.io/substitute: disabled`. Check the rendered output, not the file on disk.
- `flux build kustomization … --dry-run` does not resolve `substituteFrom` from a Secret or ConfigMap (with only `substituteFrom`, `${VAR}` stays literal; once inline `postBuild.substitute` is present, missing variables are replaced with empty text by default, so `prefix-${VAR}` becomes `prefix-` and a field that was only `${VAR}` can become YAML null); without `--dry-run`, `flux build` queries the Kubernetes API instead. Two ways to exercise substitution: for flux-local, reproduce the CI fixture (a placeholder `cluster-secrets` Secret manifest under `kubernetes/components/common/`, listed in that component's `resources`, in each checkout you render, never committed); for `flux build`, put non-secret values inline in `postBuild.substitute` of a scratch copy, with a placeholder for every variable the rendered fields depend on. Either way the render is not the live one: the fixture adds a Secret resource, and the inline option has only the values you supplied.
- Green flux-local does not check CRD field types. A substituted `'100'` becomes a number, so a string field needs `'"100"'`. Render, then `kubectl apply --dry-run=server` the object.
- `flux build kustomization` needs `--namespace <ns>` when the Kustomization is not in `flux-system` or the file holds several.
- When faking domains for a dry run, give each variable its own value, or the Gateway fails on duplicate listeners.
- app-template renames the primary service to `<name>-app` once a second service exists: set `forceRename` (see the chart's values reference). A server-side apply dry run keeps fields owned by other managers; `kubectl replace --dry-run=server` checks the full object.
- After a Kustomization reconcile, `flux reconcile hr` as well when the HelmRelease should roll now; Helm reconciles on its own interval otherwise. A reloader only restarts on changes unless it is configured to act on create.
- A Gateway redirect that sets `scheme` can loop or mislead when TLS ends in front of the cluster (for example at a tunnel). Whether it is safe depends on where TLS terminates and how the redirect is set up: test the real path with `curl -I`.
- A Gateway API controller may evaluate an HTTPRoute before the Service it names exists and mark `ResolvedRefs=False`. After the first apply of a new app, check each route's status and touch the route (change an annotation) if it stays False.
- A HelmRelease whose values need a Secret that arrives later can fail in values resolution or in the Helm install; which one decides whether Flux retries by itself. Read the HelmRelease's conditions and the helm-controller version's retry behaviour (Flux HelmRelease docs, `install.remediation`) before you assume it recovers.
- KEDA ScaledObjects undo a plain `scale 0`: pause with the `autoscaling.keda.sh/paused-replicas` annotation.
- Setting `allocateLoadBalancerNodePorts: false` on an existing Service does not free the nodePorts Kubernetes already allocated; a one-off patch removing `nodePort` is needed. List it as a post-merge step.
- A NetworkPolicy does not make a workload unreachable: by default Cilium allows traffic from local endpoints' own host, and port-forward and `services/proxy` bypass pod-to-pod policy. Verify a claim of isolation with a probe from each path.
- A config that stops a container at start is "closed" only on the first install. With `RollingUpdate` and one replica, a bad value on rotation crash-loops the new pod while the old one keeps running with the old credential; use `Recreate` when that matters.
- Before `readOnlyRootFilesystem`, run the image writable and read-only with the PR's mounts, compare startup time and warnings, and `docker diff` the writable run for paths outside the mounted emptyDirs.
- After a squash merge, compare the result with the branch (`git diff <pre-merge> HEAD -- <paths>`): a branch based on old `main` can revert later changes.
- Deleting by name from a snapshot can remove a replacement of the same name. Make the object the claim (create it atomically, give dependents an ownerReference to its UID) and delete it with a UID precondition: `kubectl delete --raw /api/v1/namespaces/<ns>/configmaps/<name> -f - <<< '{"kind":"DeleteOptions","apiVersion":"v1","preconditions":{"uid":"<uid>"}}'` (409 when replaced). A k3s container (`rancher/k3s`, privileged) is enough to test this and garbage collection; mise's kubectl shim forces `KUBECONFIG=./kubeconfig` in the repo, so put the real binary first on PATH.
- The `wordpress:cli` image's MariaDB client requires TLS by default; a stack database without TLS needs `--skip-ssl` on every `mysql`/`mysqladmin` call. busybox `sh` supports `set -o pipefail`, which a download-into-restore pipeline needs so a failed `curl` is not masked.
- busybox `sed` has no `I` flag or `q <code>`, a giant regex there can print nothing with exit 0, and busybox grep/sed/awk run at 2-50 MB/s: for a fast stream guard in the `wordpress:cli` image use php/PCRE (about 100 MB/s) and fail loudly on every error path.
