# Tools zone: hosting a one-page tool

The tools zone is a public zone with a landing page at the apex and one subdomain per tool. The decision is in
`docs/adr/0003-tools-zone-wildcard.md`. The domain is the Flux variable `${SECRET_DOMAIN_TOOLS}`; never write it in
git. Examples here use `example.com`.

## How it fits together

- `kubernetes/apps/tools/platform/`: the namespace's quota, limit range, network policies and admission rules.
  Prune is off, so deleting a folder never drops the isolation.
- `kubernetes/apps/tools/edge/`: Kustomization `tools-edge`: the wildcard Certificate (in `kube-system`, next to the
  gateway) and the DNSEndpoint for the apex and wildcard.
- `kubernetes/apps/tools/site/`: an nginx pod serving the landing page (`index.html`), the links page
  (`tools.html`) and the 404 page from a ConfigMap. The pages are rendered, not hand-written.
- `kubernetes/apps/tools/tools.yaml`: the list of tools. `scripts/render-tools-site.py` renders both pages from it.
  CI (`Tools Site`) fails when the committed pages are stale.
- `kubernetes/apps/tools/_template/`: the files a new tool starts from.
- `docs/design.md`: how the public screens look and what they must meet.

A tool is a static, unprivileged nginx image built and pushed to a **private** ghcr package by the tool's own repo, serving port 8080 with
`GET /healthz` answering 200 and writing nothing outside `/tmp`. Its route attaches only to the zone's listeners,
for a hostname in the zone, to a Service in `tools`. Admission refuses anything else.

## Cluster key

`SECRET_DOMAIN_TOOLS` comes from `cluster-secrets` and is listed in `scripts/cluster-secrets.keys`. The
kustomize-controller does not fail on a variable the Secret lacks: it substitutes an empty string (only `flux-local`
is strict, and its CI fixture always supplies the key). So the zone is built to fail small on purpose:

- Shared Kustomizations (cert-manager, cilium-gateway, cloudflare-dns, cloudflare-tunnel) write
  `${SECRET_DOMAIN_TOOLS:-tools.invalid}`. A missing key leaves a harmless `tools.invalid` listener, filter and tunnel
  rule, and they keep reconciling. The gateway refers to the fixed Secret name `tools-production-tls`, not to a name
  built from the domain.
- Only tools Kustomizations (`tools-edge`, `tools-platform`, `tools-site`, `tools-<tool>`) use the bare variable.
  `tools-edge`, `tools-platform` and `tools-site` each carry a `zone-guard.yaml` ConfigMap named
  `tools-zone-guard-<part>-${SECRET_DOMAIN_TOOLS}`: with the key missing the name ends in `-`, the API server rejects
  it and the whole apply stops, so those Kustomizations go not-Ready and apply nothing (the objects already in the
  cluster stay). `tools-<tool>` depends on `tools-platform`, so it waits. `scripts/tests/test_tools_zone_guard.py`
  checks the guards and that no shared path uses the bare variable. A new `${SECRET_*}` name needs a line in `scripts/cluster-secrets.keys` in the same PR.

## Private images and the pull secret

Tool images stay in private ghcr packages; the cluster never pulls anonymously. The platform
(`kubernetes/apps/tools/platform/app/externalsecret-ghcr-pull.yaml`) makes one Secret, `ghcr-pull`
(`kubernetes.io/dockerconfigjson`), in the `tools` namespace for every tool. It reads a secret-store item with two
fields, `username` and `token`, and two cluster variables name what to read:

- `TOOLS_GHCR_PULL_ITEM`: the store item's name.
- `TOOLS_GHCR_REGISTRY`: the registry host.

Both come from `cluster-secrets` and are listed in `scripts/cluster-secrets.keys`. Their values, like the item name,
never go in git. A tool's HelmRelease lists the secret under `defaultPodOptions.imagePullSecrets`; the template does.
The chart (`ghcr.io/bjw-s-labs/helm/app-template`) is public, so the OCIRepository needs no secret.

Making the token: a GitHub personal access token (classic) for an account that can read the package, scope
`read:packages` and nothing else, with an expiry. Put it in the item's `token` field and the account name in
`username`. Never use a token with write, delete or repo scopes.

Renewing: before the expiry, make a new token with the same scope and replace the item's `token`. The ExternalSecret
re-reads every hour (`kubectl -n tools annotate externalsecret ghcr-pull force-sync=$(date +%s) --overwrite` to hurry
it); running pods keep working, and the next pod start or upgrade uses the new token. An expired token breaks only new
pulls: a restart or rollout then ends in `ImagePullBackOff`.

Network: image pulls are made by the node's container runtime, not by the pod, so the namespace's default-deny egress
policy does not affect them and the registry needs no rule there.

## Add a tool

1. In the tool's repo: publish the image to a private ghcr package, pinned by tag and digest. Give the account in
   the pull item read access to the package (package settings, "Manage Actions access"/access list).
2. Copy the files in `kubernetes/apps/tools/_template/` to `kubernetes/apps/tools/<tool>/` as the table in that
   folder's README says, replace `__TOOL__` and `__OWNER_REPO__`, and drop the `.tmpl` extension.
3. List `./<tool>/ks.yaml` under `resources` in `kubernetes/apps/tools/kustomization.yaml`.
4. Add an entry to `kubernetes/apps/tools/tools.yaml` (`name`, `host`, `description`, `icon`), then run
   `python3 scripts/render-tools-site.py` (needs PyYAML) and commit the changed pages.
5. Add the route to `scripts/external-routes.allowlist` (one line: the file, the kind and name, the path to the
   route).
6. Validate: `python3 scripts/check-external-routes.py`, `python3 scripts/render-tools-site.py --check` and
   flux-local as the repo `CLAUDE.md` describes.
7. Open the PR. The first tool needs the store item and the two cluster variables live in `cluster-secrets` before
   merge (list that in the PR body); later tools reuse them. After merge, check the pod pulled the image (no
   `ImagePullBackOff`) and check `https://<tool>.example.com/` answers 200 and the tool shows on the landing
   page. No DNS, certificate or tunnel edit is needed: the wildcard covers it.

## Remove a tool

1. Delete the tool's entry from `tools.yaml` and run `python3 scripts/render-tools-site.py`.
2. Delete its line from `scripts/external-routes.allowlist`.
3. Remove `./<tool>/ks.yaml` from `kubernetes/apps/tools/kustomization.yaml`.
4. Delete `kubernetes/apps/tools/<tool>/`. The tool's Kustomization has prune on, so Flux removes its route, Service
   and pod. The wildcard keeps resolving the name; it then gets the gateway's no-route response.

## Takedown (abuse, a leaked secret, a broken or harmful tool)

Act first, tidy later. Tools are static nginx pages with no data, so taking one offline loses nothing and bringing it
back is safe. This is the manual runbook and stays the fallback. Scripted takedown: docs/tools-takedown.md (#1428).

Names, all in the `tools` namespace unless noted:

| What | A tool | The landing page |
| --- | --- | --- |
| Kustomization (`flux-system`) | `tools-<tool>` | `tools-site` |
| HelmRelease | `<tool>` | `tools-site` |
| Deployment, Service, HTTPRoute | `<tool>` | `tools-site` |

`tools-platform` holds the NetworkPolicies and admission rules and must never go down: never suspend it. `tools-edge`
holds the certificate and DNS records; leave it up too, so a restore needs no wait for a new certificate. Neither is a
tool or has a HelmRelease; leave both out of every list below.

Suspend first, so Flux does not put back what you delete or scale.

### Take one tool offline

```sh
tool=mytool                                                 # the tool's name; for the landing page: tool=tools-site
ks=tools-$tool                                              # the Kustomization; for the landing page: ks=tools-site
flux suspend kustomization "$ks" -n flux-system
flux suspend helmrelease "$tool" -n tools
kubectl -n tools delete httproute "$tool"
kubectl -n tools scale deployment "$tool" --replicas=0
```

### Take the whole zone offline

Every tool and the landing page. Suspending `tools-site` alone leaves every tool subdomain serving.

```sh
tools=$(flux get kustomization -n flux-system --no-header | awk '{print $1}' \
  | grep '^tools-' | grep -vx -e tools-platform -e tools-edge -e tools-site | sed 's/^tools-//')
echo $tools                                                 # check the list: your tools, no platform, edge or site
for t in $tools; do
  flux suspend kustomization "tools-$t" -n flux-system
  flux suspend helmrelease "$t" -n tools
done
flux suspend kustomization tools-site -n flux-system
flux suspend helmrelease tools-site -n tools
kubectl -n tools delete httproute --all
kubectl -n tools scale deployment --all --replicas=0
```

A tool merged while the zone is dark would start serving: hold merges to `kubernetes/apps/tools/` until you bring the
zone back.

### Verify

Set `domain` to the real tools domain (`example.com` is a placeholder) and `tool` to a tool. Compare with the row that
matches what you did.

```sh
domain=example.com; tool=mytool; other=othertool           # other: a tool you did not take down
kubectl -n tools get httproute,pods
flux get kustomization -n flux-system | grep '^tools-'
flux get helmrelease -n tools
for h in "$domain" "$tool.$domain" "$other.$domain"; do
  curl -sS -o /dev/null -w "$h %{http_code}\n" "https://$h/"
done
```

| State | Routes and pods | Kustomizations and HelmReleases | `https://$domain/` | `https://$tool.$domain/` | `https://$other.$domain/` |
| --- | --- | --- | --- | --- | --- |
| One tool down | The tool's route and pod are gone; every other route and pod is still there, Running | The tool's two are `SUSPENDED True`; all others and `tools-platform` are `False` | 200 | 404 or connection error | 200 |
| Whole zone down | `No resources found` for routes; no pod Running | Every `tools-*` Kustomization except `tools-platform` is `True`; every HelmRelease is `True`; `tools-platform` is `False` | 404 or connection error | 404 or connection error | 404 or connection error |
| One tool restored | The route is back and the pod is `1/1 Running` | The tool's two are `SUSPENDED False`, Ready `True` | 200 | 200 | 200 |
| Whole zone restored | Every route is back; every pod is `1/1 Running`, including `tools-site` | All `SUSPENDED False`, Ready `True` | 200 | 200 | 200 |

For a single tool the `$domain` and `$other` columns are the check that you did not take down more than you meant to.
A 200 where the table says 404 means a route or pod survived: look for a Kustomization you did not suspend.

### Bring it back

The HelmReleases here set no `driftDetection`, so Helm does not correct live drift by itself. Resuming alone changes
nothing: a release with no new chart or values does not run an upgrade, and a deleted route or a scaled Deployment stays
that way. Two steps restore them:

1. `flux reconcile kustomization ... --with-source` re-applies the HelmRelease from git.
2. `flux reconcile helmrelease ... --force` makes helm-controller run one Helm upgrade even though nothing changed.
   Helm renders the chart and recreates a resource it finds missing (the HTTPRoute), and its three-way merge puts back
   `replicas: 1` on the Deployment, which the chart sets explicitly.

Resume first, because a suspended object ignores reconcile requests:

```sh
tool=mytool                                                 # for the landing page: tool=tools-site
ks=tools-$tool                                              # for the landing page: ks=tools-site
flux resume kustomization "$ks" -n flux-system
flux resume helmrelease "$tool" -n tools
flux reconcile kustomization "$ks" -n flux-system --with-source
flux reconcile helmrelease "$tool" -n tools --force
kubectl -n tools get httproute,deployment "$tool"           # route present, deployment 1/1
```

For the whole zone, run the block for the landing page (`tool=tools-site`, `ks=tools-site`) and for every tool in the
list from "Take the whole zone offline" (`tool=<name>`, `ks=tools-<name>`; `tools-platform` and `tools-edge` were never suspended). Then
run "Verify" and compare with the "restored" rows.

If the Deployment still shows 0 replicas after the forced upgrade, the release was not upgraded: check
`flux get helmrelease -n tools` for a failed or stalled release, run `flux reconcile helmrelease "$tool" -n tools --reset
--force`, and as a last step `kubectl -n tools scale deployment "$tool" --replicas=1` (the chart's value).

### Make it permanent, and after an exposure

To remove a tool for good, follow "Remove a tool" in a PR; resume the others you suspended. If a credential or
personal data was exposed, treat it as an incident: rotate the credential, and note the outcome in the PR.
