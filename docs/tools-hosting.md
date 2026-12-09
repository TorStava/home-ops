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

Act first, tidy later. Fastest first:

1. **Stop serving now, without waiting for a PR:** suspend and scale down by hand, which Flux will not undo while
   suspended:
   `flux suspend kustomization tools-<tool> -n flux-system` then
   `flux suspend helmrelease <tool> -n tools` then
   `kubectl -n tools scale deployment <tool> --replicas=0`. The name then returns the gateway's error, not the tool.
   Suspend the HelmRelease too: a tool left with a live HelmRelease could be revived by a later restore.
2. **If the whole zone must go dark** (every tool, not only one), run this loop. Each tool has its own
   Kustomization, HelmRelease, Deployment and HTTPRoute, so suspending `tools-site` alone leaves every tool
   subdomain serving. Keep `tools-platform` as it is: it holds the NetworkPolicies and admission rules.

   ```sh
   # 0. Record what is running now, so the restore touches only what this procedure brings down.
   #    Keep the files: they are the restore list.
   state=~/tools-takedown-state; mkdir -p "$state"
   kubectl -n flux-system get kustomization -o json \
     | jq -r '.items[] | select(.spec.targetNamespace=="tools" and .metadata.name!="tools-platform" and (.spec.suspend//false)==false) | .metadata.name' \
     > "$state/ks.txt"
   kubectl -n tools get helmrelease -o json \
     | jq -r '.items[] | select((.spec.suspend//false)==false) | .metadata.name' > "$state/hr.txt"
   kubectl -n tools get deployment -o json \
     | jq -r '.items[] | select(.spec.replicas>0) | "\(.metadata.name) \(.spec.replicas)"' > "$state/deploy.txt"
   # 1. Stop the reconcilers first, so nothing recreates what the next steps remove.
   while read -r ks; do flux suspend kustomization "$ks" -n flux-system; done < "$state/ks.txt"
   while read -r hr; do flux suspend helmrelease "$hr" -n tools; done < "$state/hr.txt"
   # 2. Remove the routes (the gateway then answers its no-route response) and stop the pods.
   kubectl -n tools delete httproute --all
   while read -r d _; do kubectl -n tools scale deployment "$d" --replicas=0; done < "$state/deploy.txt"
   ```

   The Kustomization list comes from `spec.targetNamespace`, so a tool added later is covered without edits here.
   A tool that was already suspended or scaled to 0 (for example one stopped in step 1 of this runbook, or under
   investigation) is not in the state files, so the restore leaves it down. Suspending a Kustomization or
   HelmRelease sets `spec.suspend`, which git does not own, so the parent `cluster-apps` Kustomization does not
   undo it. A tool added by a PR merged while the zone is dark would start serving: hold merges to
   `kubernetes/apps/tools/` until step 3 is done.

   **Verify nothing serves** (set `domain` to the real tools domain; `example.com` is a placeholder, and the
   tool name is one of your tools):

   ```sh
   kubectl -n tools get httproute                                  # No resources found
   kubectl -n tools get pods                                       # none Running
   flux get kustomization -n flux-system | grep '^tools-'          # SUSPENDED True for every tool you brought down
   flux get helmrelease -n tools                                   # SUSPENDED True for every tool you brought down
   domain=example.com; tool=mytool
   curl -sS -o /dev/null -w '%{http_code}\n' "https://$domain/"          # landing page: the gateway error (404)
   curl -sS -o /dev/null -w '%{http_code}\n' "https://$tool.$domain/"    # a tool: the gateway error (404)
   ```

   A 404 or a connection error is right; a 200 is not.

   **Bring it back** (after the incident is closed). Edit the state files first: delete the line of every tool you
   removed in step 3 or that is still under investigation. Only what is listed comes back:

   ```sh
   state=~/tools-takedown-state
   while read -r ks; do flux resume kustomization "$ks" -n flux-system; done < "$state/ks.txt"
   while read -r hr; do flux resume helmrelease "$hr" -n tools; done < "$state/hr.txt"
   while read -r d n; do kubectl -n tools scale deployment "$d" --replicas="$n"; done < "$state/deploy.txt"
   ```

   Resuming re-applies each HelmRelease and the chart recreates its HTTPRoute. If a route is still missing after
   a few minutes, `flux reconcile helmrelease <tool> -n tools --force`. Then run the verify checks again,
   expecting 200.
3. **Make it permanent in git:** follow "Remove a tool" in a PR. Then `flux resume` is not needed (the Kustomization
   is gone); resume the others you suspended.
4. If a credential or personal data was exposed, treat it as an incident: rotate the credential, and note the
   outcome in the PR.

A manual step after merge, if you suspended something: resume what the state files list, minus the tools you deleted.
