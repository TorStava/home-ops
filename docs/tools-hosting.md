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

   `down` works in four steps:

   1. **Snapshot** (saved in `~/tools-takedown-state/`, override with `TOOLS_STATE`): per tool, whether its
      Kustomization and HelmRelease were suspended, the replicas of each Deployment and StatefulSet, and a copy of
      its HTTPRoutes.
   2. **Suspend** every Kustomization and HelmRelease that is not already suspended.
   3. **Scale to 0 every Deployment and StatefulSet in the namespace**, listed again after the suspensions, so one
      created after the snapshot is stopped too (and recorded, so `up` can restore it).
   4. **Delete every HTTPRoute.**

   If `down` fails part-way, run it again: it finishes from the saved snapshot and never overwrites it (a workload
   it finds that the snapshot lacks is recorded before it is scaled). `up` checks the whole state and every saved
   route file before it changes anything, resumes the reconcilers and waits for them (`flux reconcile`) before it
   scales and re-applies the routes, so a late reconcile cannot undo the restore.

   A tool is a Kustomization with `targetNamespace: tools` (not `tools-platform`). Everything else belongs to it by
   Flux's owner labels, never by name: a HelmRelease by `kustomize.toolkit.fluxcd.io/name`, a Deployment,
   StatefulSet or HTTPRoute by `helm.toolkit.fluxcd.io/name`. If a HelmRelease, workload or route cannot be matched
   to a tool, or a tool has two HelmReleases, `down` stops with an error **before changing anything** (exit 1). A
   workload that appears unmatched only at step 3 is still scaled to 0, then the script exits 1 and names it: it
   will not come back with `up`. `--hold` takes the tool's Kustomization, HelmRelease or any workload name and
   rejects a name that matches nothing. `down` refuses to run if a state file already exists, so a second run
   cannot overwrite the record with the already-dark state. Add `--dry-run` to print the commands only (nothing is
   saved).

   `up` restores only what the snapshot proves:

   | Snapshot | After `up` |
   | --- | --- |
   | Kustomization / HelmRelease not suspended | resumed |
   | Kustomization / HelmRelease already suspended | still suspended |
   | workload with N replicas | scaled to N (after the resumes: a resumed HelmRelease reapplies the chart's count) |
   | HTTPRoute existed | re-applied from the snapshot, **whatever the HelmRelease state** (also when it stays suspended) |
   | no route before | none |
   | named with `--hold` | nothing: stays suspended, at 0, without a route |

   A workload recorded at 0 is scaled back to 0 and listed; check that its HelmRelease did not scale it up again.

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

   **Bring it back** (after the incident is closed). To keep a tool down, edit its `tool` row in
   `~/tools-takedown-state/tools.tsv` and change `down` to `held`; delete the rows of a tool you removed in
   step 3. Only `down` tools come back:

   ```sh
   scripts/tools-takedown up                        # --dry-run first to read the commands
   ```

   It prints the held tools it left down, then moves the state to `tools.tsv.restored` and `routes.restored/`.
   Then run the verify checks again, expecting 200.
3. **Make it permanent in git:** follow "Remove a tool" in a PR. Then `flux resume` is not needed (the Kustomization
   is gone); resume the others you suspended.
4. If a credential or personal data was exposed, treat it as an incident: rotate the credential, and note the
   outcome in the PR.

A manual step after merge, if you suspended something: run `scripts/tools-takedown up` (it skips the tools you
removed from the state file or marked `held`). Tests: `python3 -m pytest scripts/tests/test_tools_takedown.py`
(fixtures rendered from `kubernetes/apps/tools/_template`: mixed prior states, unlabelled resources, a workload
created after the snapshot, StatefulSets; they check the cluster end state after both `down` and `up`).
