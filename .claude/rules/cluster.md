---
paths:
  - "kubernetes/apps/**"
  - "kubernetes/components/**"
  - "kubernetes/flux/**"
---

# Cluster lessons

- cluster-apps patches `substituteFrom` into every child Kustomization, so a script or config inside a `configMapGenerator` has its `${VAR}` blanked (`$VAR` survives). Grep the `flux build --dry-run` output, not the file on disk; the fix is the generatorOptions annotation `kustomize.toolkit.fluxcd.io/substitute: disabled`.
- Green flux-local does not check CRD types. A Flux variable `'100'` lands as a number; a string field needs `'"100"'`. Render with `flux build kustomization <name> --path <dir> --kustomization-file <ks.yaml> --dry-run`, then `kubectl apply --dry-run=server` on the object. `--dry-run` leaves cluster-secrets variables null: fill them before a `kubectl diff`.
- `flux build kustomization` needs `--namespace <ns>` when the Kustomization is not in `flux-system` or the ks file holds several.
- When faking domains for a server dry run, give each variable its own value, or the Gateway fails on duplicate listeners.
- app-template renames the primary service to `<name>-app` once a second service exists: set `forceRename`. A server-side apply dry run keeps fields owned by other managers; use `kubectl replace --dry-run=server` for a full-object check.
- After a Kustomization reconcile, run `flux reconcile hr` too, or the old pod keeps running. The reloader here has no `--reload-on-create`.
- A Gateway redirect behind the tunnel must not set `scheme`. When a route 404s, read the CiliumEnvoyConfig for the gateway.
- Cilium's Gateway controller can check an HTTPRoute before the HelmRelease in the same Kustomization has made its Service, set `ResolvedRefs=False BackendNotFound` and not look again. After the first apply of a new app, check every route's `ResolvedRefs`; touch the route with an annotation if it is False.
- A HelmRelease with no `install.remediation` goes Stalled when its Secret arrives only after merge, and stays so. Ask for remediation, or list the step after merge.
- KEDA ScaledObjects undo a plain `scale 0`: pause with the pause annotation.
- `allocateLoadBalancerNodePorts: false` on an existing Service does not free its nodePorts: a one-off JSON patch removing `nodePort` per port is needed (git has none, so Flux keeps it). List it as a post-merge step.
- "Nothing can reach it" is false under Cilium on a single node: every `hostNetwork` pod is the host and passes any policy, as do port-forward and `services/proxy`. The `ingress` identity is shared by every gateway, so a policy cannot say "internal gateway only".
- "Fails closed" has two moments: a config that stops the container at start is closed only on first install. With `RollingUpdate` and one replica, a bad Secret on rotation crash-loops the new pod while the old one keeps the old credential; ask for `Recreate`.
- Run an image as the cluster does before pinning `readOnlyRootFilesystem`: run it writable and read-only with the PR's mounts, compare startup time and warnings, and `docker diff` the writable run for paths outside the emptyDirs.
- A stale-branch squash can silently revert other PRs. Check it with `git diff <pre-merge> HEAD -- <paths>`.
