# Tools zone: hosting a one-page tool

The tools zone is a public zone with a landing page at the apex and one subdomain per tool. The decision is in
`docs/adr/0003-tools-zone-wildcard.md`. The domain is the Flux variable `${SECRET_DOMAIN_TOOLS}`; never write it in
git. Examples here use `example.com`.

## How it fits together

- `kubernetes/apps/tools/platform/`: the namespace's quota, limit range, network policies and admission rules.
  Prune is off, so deleting a folder never drops the isolation.
- `kubernetes/apps/tools/site/`: an nginx pod serving the landing page (`index.html`), the links page
  (`tools.html`) and the 404 page from a ConfigMap. The pages are rendered, not hand-written.
- `kubernetes/apps/tools/tools.yaml`: the list of tools. `scripts/render-tools-site.py` renders both pages from it.
  CI (`Tools Site`) fails when the committed pages are stale.
- `kubernetes/apps/tools/_template/`: the files a new tool starts from.
- `docs/design.md`: how the public screens look and what they must meet.

A tool is a static, unprivileged nginx image built and pushed to ghcr by the tool's own repo, serving port 8080 with
`GET /healthz` answering 200 and writing nothing outside `/tmp`. Its route attaches only to the zone's listeners,
for a hostname in the zone, to a Service in `tools`. Admission refuses anything else.

## Add a tool

1. In the tool's repo: publish the image, pinned by tag and digest.
2. Copy the files in `kubernetes/apps/tools/_template/` to `kubernetes/apps/tools/<tool>/` as the table in that
   folder's README says, replace `__TOOL__` and `__OWNER_REPO__`, and drop the `.tmpl` extension.
3. List `./<tool>/ks.yaml` under `resources` in `kubernetes/apps/tools/kustomization.yaml`.
4. Add an entry to `kubernetes/apps/tools/tools.yaml` (`name`, `host`, `description`, `icon`), then run
   `python3 scripts/render-tools-site.py` (needs PyYAML) and commit the changed pages.
5. Add the route to `scripts/external-routes.allowlist` (one line: the file, the kind and name, the path to the
   route).
6. Validate: `python3 scripts/check-external-routes.py`, `python3 scripts/render-tools-site.py --check` and
   flux-local as the repo `CLAUDE.md` describes.
7. Open the PR. After merge, check `https://<tool>.example.com/` answers 200 and the tool shows on the landing
   page. No DNS, certificate or tunnel edit is needed: the wildcard covers it.

## Remove a tool

1. Delete the tool's entry from `tools.yaml` and run `python3 scripts/render-tools-site.py`.
2. Delete its line from `scripts/external-routes.allowlist`.
3. Remove `./<tool>/ks.yaml` from `kubernetes/apps/tools/kustomization.yaml`.
4. Delete `kubernetes/apps/tools/<tool>/`. The tool's Kustomization has prune on, so Flux removes its route, Service
   and pod. The wildcard keeps resolving the name; it then gets the gateway's no-route response.

## Takedown (abuse, a leaked secret, a broken or harmful tool)

Act first, tidy later. Tools are static nginx pages with no data, so taking one offline loses nothing and bringing it
back is safe. This is a manual runbook: there is no script (see #1428). Each tool has its own Kustomization
(`tools-<tool>`, in `flux-system`), HelmRelease, Deployment and HTTPRoute, all named after the tool, in the `tools`
namespace. Keep `tools-platform` as it is: it holds the NetworkPolicies and admission rules.

### Take one tool offline

```sh
flux suspend kustomization tools-<tool> -n flux-system
flux suspend helmrelease <tool> -n tools
kubectl -n tools delete httproute <tool>
kubectl -n tools scale deployment <tool> --replicas=0
```

Suspend first, so Flux does not put back what you delete or scale.

### Take the whole zone offline

Do the same for every tool, and for the landing page (`tools-site`, `site`). Suspending `tools-site` alone leaves
every tool subdomain serving.

```sh
flux get kustomization -n flux-system | grep '^tools-'     # the list of tools
for t in site <tool> <tool>; do                             # every name from that list, without the tools- prefix
  flux suspend kustomization "tools-$t" -n flux-system
  flux suspend helmrelease "$t" -n tools
done
kubectl -n tools delete httproute --all
kubectl -n tools scale deployment --all --replicas=0
```

A tool merged while the zone is dark would start serving: hold merges to `kubernetes/apps/tools/` until you bring the
zone back.

### Verify it is unreachable

Set `domain` to the real tools domain (`example.com` is a placeholder) and `tool` to one of your tools.

```sh
kubectl -n tools get httproute                              # No resources found
kubectl -n tools get pods                                   # none Running
flux get kustomization -n flux-system | grep '^tools-'      # SUSPENDED True
flux get helmrelease -n tools                               # SUSPENDED True
domain=example.com; tool=mytool
curl -sS -o /dev/null -w '%{http_code}\n' "https://$domain/"
curl -sS -o /dev/null -w '%{http_code}\n' "https://$tool.$domain/"
```

A 404 or a connection error is right; a 200 is not.

### Bring it back

After the incident is closed, resume in this order, so the route and the replica count come from git again:

```sh
flux resume kustomization tools-<tool> -n flux-system
flux resume helmrelease <tool> -n tools
flux reconcile kustomization tools-<tool> -n flux-system --with-source
flux reconcile helmrelease <tool> -n tools
kubectl -n tools get httproute,pods                         # the route is back, the pod Running
```

For the whole zone, repeat for every tool and for `site`. Then run the verify checks again and expect 200.

### Make it permanent, and after an exposure

To remove a tool for good, follow "Remove a tool" in a PR; resume the others you suspended. If a credential or
personal data was exposed, treat it as an incident: rotate the credential, and note the outcome in the PR.
