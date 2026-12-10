# Tools zone takedown

`scripts/tools-takedown` takes tools in the tools zone dark (abuse, a leaked secret, a broken or harmful tool), and
later brings them back exactly as they were. The design, its rules and the test for each rule are in
[tools-takedown-state-table.md](tools-takedown-state-table.md). If the script refuses or fails and you cannot fix
the cause, use the manual runbook: `docs/tools-hosting.md`, section "Takedown".

## Commands

Run the script from the repo through mise, so `kubectl` and `flux` use the repo's kubeconfig.

```
scripts/tools-takedown down <tool>... [--dry-run]   # take the named tools dark
scripts/tools-takedown down --zone    [--dry-run]   # every tool and the landing page (tools-site)
scripts/tools-takedown up <tool>...   [--dry-run]   # restore the named tools to their snapshot
scripts/tools-takedown up --all       [--dry-run]   # restore every recorded tool
scripts/tools-takedown status                       # read only
```

- A tool is named by its Kustomization (`tools-foo`) or its HelmRelease (`foo`).
- `tools-platform` holds the zone's policies. It is never taken down or restored.
- `--dry-run` reads the cluster and prints the commands it would run, and changes nothing.
- `--timeout <seconds>` (default 300) limits how long the script waits for reconciles and for the result. Use it on
  `down` and `up`.

## What it does

`down`:

1. Writes a snapshot of each tool:
   - whether its Kustomization and HelmReleases are suspended;
   - the replicas of its Deployments and StatefulSets;
   - its HTTPRoutes and GRPCRoutes.
2. Suspends the Kustomizations, then the HelmReleases, and waits for any reconcile in flight to finish.
3. Reads the tools again and adds to the snapshot anything that appeared.
4. Scales the workloads to 0 and deletes the routes.
5. Verifies that the tools are dark.

`up`:

1. While Flux is still suspended, recreates the recorded routes, deletes the routes that were not recorded, and
   scales the workloads back to their recorded replicas.
2. Resumes and reconciles only what was active before the takedown. It never uses `--force`.
3. Corrects anything the reconcile changed, then verifies.
4. Moves the snapshot to `restored/`.

**The snapshot wins over git.** `up` restores the recorded replicas and routes, even if a merge changed them
while the tool was dark. Hold merges to `kubernetes/apps/tools/` while any tool is dark.

To keep one tool dark, for example while you investigate it, leave its name out of `up`. `up --all` restores
every recorded tool.

`down` refuses to start when the `tools` namespace holds something it cannot take dark and restore:

- a resource that belongs to no tool;
- a DaemonSet, CronJob, Job, HPA or KEDA ScaledObject;
- a Pod without an owner.

Remove or fix the resource, or use the manual runbook.

## Snapshots

Snapshots are kept in `$TOOLS_TAKEDOWN_STATE`. If that is unset, they go in
`${XDG_STATE_HOME:-~/.local/state}/tools-takedown`. They hold real hostnames, so the script refuses to run when the
directory is inside a git work tree. `status` lists each snapshot, its phase and what the cluster shows now.

A failed run keeps its snapshot. Run the same command again: it picks up from the same snapshot and never records
over it. A tool whose Kustomization was removed from git while it was dark gets a notice from `up`, and its
snapshot is archived.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Done and verified. |
| 2 | Refused before any change: usage, an unknown or ambiguous name, a resource that belongs to no tool, an invalid snapshot, or a state directory inside git. |
| 1 | Failed or not verified after changes began. The snapshot is kept; run the command again. Also returned when a takedown finished but found resources that belong to no tool: `--zone` scales those workloads to 0 without recording them, and a single-tool `down` leaves them alone. |
| 3 | Another run holds the lock. |

## Tests

`python3 -m pytest -q scripts/tests/test_tools_takedown.py` runs the script against a fake cluster. The fake stands
in for `kubectl` and `flux` (`scripts/tests/fake_flux_cluster.py`). It models:

- a resume that leaves a reconcile pending;
- Helm upgrades;
- a Kustomization apply that prunes routes;
- reconciles already in flight;
- commands that fail once.

CI runs the tests on every PR that changes `scripts/`.
