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
   scripts/tools-takedown down                      # add --hold <tool> for each tool under investigation
   ```

   `down` first records one line per tool in `~/tools-takedown-state/tools.tsv` (override with `TOOLS_STATE`):
   Kustomization, HelmRelease, Deployment, Kustomization suspended, HelmRelease suspended, replicas, and an action.
   The three names are read from the cluster, never assumed equal (the template names the Kustomization
   `tools-<tool>` but the HelmRelease and Deployment `<tool>`): a HelmRelease belongs to the Kustomization in its
   `kustomize.toolkit.fluxcd.io/name` label, a Deployment to the HelmRelease in its `helm.toolkit.fluxcd.io/name`
   label. A tool with more than one of either makes the script stop before it changes anything. `--hold` takes any
   of a tool's three names and rejects a name that matches no tool. It then stops **every** tool,
   held or not: it suspends each Kustomization and HelmRelease that is still active, deletes every HTTPRoute, and
   scales every Deployment to 0 (after the suspensions, whatever replicas the snapshot recorded: a tool recorded
   at 0 with an active HelmRelease may have been reconciled back up in between). A tool left with an active reconciler could have its route
   recreated, and one left with pods would keep serving, so the zone is dark whatever each tool's prior state.
   It refuses to run if a state file already exists, so a second run cannot overwrite the record with the
   already-dark state. Add `--dry-run` to print the commands only.

   The prior state is kept per component. `up` restores only what was active before:

   | Before the takedown | `down` does | After `up` |
   | --- | --- | --- |
   | live | suspends both, scales to 0 | both resumed, recorded replicas |
   | scaled to 0, HelmRelease active | suspends both, scales to 0 | Kustomization resumed, HelmRelease **still suspended**, stays at 0 |
   | HelmRelease suspended only | suspends the Kustomization, scales to 0 | Kustomization resumed, HelmRelease still suspended, recorded replicas |
   | Kustomization suspended only | suspends the HelmRelease, scales to 0 | HelmRelease resumed, Kustomization still suspended, recorded replicas |
   | suspended and scaled to 0 | nothing | unchanged |
   | named with `--hold` (under investigation) | stopped like the rest | nothing: stays down |

   `--hold` only decides what `up` does. A held tool is still suspended, unrouted and scaled to 0 during the
   takedown.

   The tool list comes from `spec.targetNamespace`, so a tool added later is covered without edits. A tool
   added by a PR merged while the zone is dark would start serving: hold merges to `kubernetes/apps/tools/`
   until step 3 is done.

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

   **Bring it back** (after the incident is closed). To keep a tool down, edit its line in
   `~/tools-takedown-state/tools.tsv` and change `down` to `held`; delete the line of a tool you removed in
   step 3. Only lines with `down` come back:

   ```sh
   scripts/tools-takedown up                        # --dry-run first to read the commands
   ```

   It resumes each Kustomization, and each HelmRelease of a tool that had replicas, then scales those tools to
   their recorded count last, because a resumed HelmRelease reapplies the chart's default. A tool recorded at 0
   keeps its HelmRelease suspended, since resuming would start it serving again; `up` lists it, and you run
   `flux resume helmrelease <tool> -n tools` (then scale it to 0 again if you want it stopped) when you want it
   managed again. It prints the held tools it left down and moves
   the state file to `tools.tsv.restored`.

   Resuming re-applies each HelmRelease and the chart recreates its HTTPRoute. If a route is still missing after
   a few minutes, `flux reconcile helmrelease <tool> -n tools --force` for a restored tool only (never a held
   one), then scale it to its recorded count again with `kubectl -n tools scale deployment <tool> --replicas=<n>`.
   Then run the verify checks again,
   expecting 200.
3. **Make it permanent in git:** follow "Remove a tool" in a PR. Then `flux resume` is not needed (the Kustomization
   is gone); resume the others you suspended.
4. If a credential or personal data was exposed, treat it as an incident: rotate the credential, and note the
   outcome in the PR.

A manual step after merge, if you suspended something: run `scripts/tools-takedown up` (it skips the tools you
removed from the state file or marked `held`). Tests: `python3 -m pytest scripts/tests/test_tools_takedown.py`
(fixtures rendered from `kubernetes/apps/tools/_template`, including the mixed cases; they check the end state:
routes gone, replicas 0, and only what was active before restored).
