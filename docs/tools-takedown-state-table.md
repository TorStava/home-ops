# Tools zone takedown: state table

Design for the scripted takedown of #1428, written before any code. It replaces the script that #1387 dropped
after six review rounds. Each row below names the test that proves it, and the verdicts from those rounds map to
rows in "Verdicts". The manual runbook in `docs/tools-hosting.md` ("Takedown") stays as the fallback.

Status: phase B (script and tests) is done, with the #1473 round 1 findings fixed (rows 32 to 36): `scripts/tools-takedown`, tested by `scripts/tests/test_tools_takedown.py`
against a fake cluster. Nothing live has been touched yet; that is phase C. Operator usage: [tools-takedown.md](tools-takedown.md).

## Commands

```
scripts/tools-takedown down <tool>... | down --zone   [--dry-run]
scripts/tools-takedown up <tool>...   | up --all      [--dry-run]
scripts/tools-takedown status
```

- `down` takes the named tools dark, or every tool and the landing page with `--zone`.
- `up` restores the named tools, or every recorded tool with `--all`, to the state their snapshot recorded.
- `status` reads only. It prints each recorded tool's state, compares it with the cluster, and lists tools that
  are live while a `--zone` takedown is recorded.
- A tool is named by its Kustomization (`tools-foo`) or its HelmRelease (`foo`).
- `--hold` from the #1387 script is gone: a tool under investigation stays dark by not being named in `up` (row 31).

Exit codes: `0` done and verified; `2` refused before any change (usage, unknown name, unmatched resource, invalid
snapshot); `1` failed or not verified after changes began, with the snapshot kept so a re-run resumes; `3` another
run holds the lock. A cluster read that fails before any change (no API server, no permission) is also `1`, with
nothing changed and no snapshot written (`test_cluster_read_failure_exits_1_before_any_change`).

Python 3, standard library only. kubectl and flux are run as subprocesses with JSON output and no jq. The snapshot
is JSON that must be validated in full, and the #1387 bash and jq version is where the reviewers kept finding gaps.

## Names

The script derives every name from the cluster and does not compose names from a convention.

| What | A tool `foo` | The landing page | The platform | The edge |
| --- | --- | --- | --- | --- |
| Kustomization (`flux-system`) | `tools-foo` | `tools-site` | `tools-platform` | `tools-edge` |
| `spec.targetNamespace` | `tools` | `tools` | `tools` | none |
| HelmRelease (`tools`) | `foo` | `tools-site` | none | none |
| Deployment, Service, HTTPRoute | `foo` | `tools-site` | none | none |
| In scope of `down --zone` | yes | yes | never | never |

- **Tool:** a Kustomization in `flux-system` with `spec.targetNamespace: tools`, other than `tools-platform`.
- **Not a tool:** `tools-edge` holds the zone's DNS record and certificate and sets no `targetNamespace` (the
  certificate lives next to the gateway). The script never reads it, so DNS and the certificate stay up through
  `down --zone` (row 36). Its other objects are kinds the script does not read.
- **HelmRelease of a tool:** its labels `kustomize.toolkit.fluxcd.io/name` and `kustomize.toolkit.fluxcd.io/namespace`
  name the tool's Kustomization. A tool may have zero or more HelmReleases.
- **Workload or route of a tool:** `helm.toolkit.fluxcd.io/name` and `helm.toolkit.fluxcd.io/namespace` name one of
  its HelmReleases, or the kustomize labels name the tool directly.
  - Workloads are Deployments and StatefulSets.
  - Routes are HTTPRoutes and GRPCRoutes.

## What the script changes

| Object | Field | down | up |
| --- | --- | --- | --- |
| Kustomization of a tool in scope | `spec.suspend` | `true` | the recorded value |
| HelmRelease of a tool in scope | `spec.suspend` | `true` | the recorded value |
| Deployment, StatefulSet of a tool in scope | `spec.replicas` | `0` | the recorded value |
| HTTPRoute, GRPCRoute of a tool in scope | the object | deleted | recreated from the snapshot if recorded, deleted if not |

Nothing else changes:

- not Services, ConfigMaps or the chart source;
- not `tools-platform` or the parent Kustomization;
- not the gateway, DNS or the tunnel;
- no `flux reconcile --force`.

## Snapshot

One file per tool: `$STATE/<kustomization>.json`. `$STATE` is `$TOOLS_TAKEDOWN_STATE`, or
`${XDG_STATE_HOME:-~/.local/state}/tools-takedown` when that is unset. A snapshot holds real hostnames, so it never
goes in git (row 28). Files are written to a temporary file and renamed into place, so a reader never sees half a
file. A file is written:

- once at the snapshot;
- again when a workload or route found after suspension is added (row 9);
- again when the phase or `complete` changes.

```json
{
  "version": 1,
  "tool": "tools-foo",
  "taken_at": "2026-12-10T12:00:00Z",
  "scope": "zone",
  "phase": "dark",
  "complete": true,
  "kustomization": {"name": "tools-foo", "suspended": false},
  "helmreleases": [{"name": "foo", "suspended": false}],
  "workloads": [{"kind": "Deployment", "name": "foo", "replicas": 1, "found": "snapshot"}],
  "routes": [{"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
              "metadata": {"name": "foo", "namespace": "tools", "labels": {"...": "..."}, "annotations": {"...": "..."}},
              "spec": {"hostnames": ["foo.example.com"], "...": "..."}}]
}
```

- `scope` is `zone` or `tools` and is information for `status`.
- `complete` is `false` when the snapshot is written, and `true` once the tool has been verified dark once, or an
  `up` has started on it. From then on the snapshot holds every route of the prior state, and no route is added to
  it: a route a later `down` finds is deleted but not recorded (row 33). HelmReleases and workloads are still added,
  with their live values (rows 9 and 33). `phase` cannot carry this, because a `down` after an interrupted `up` sets
  it back to `recorded`.
- `found` is `snapshot`, or `after-suspend` for a workload or route added to an existing snapshot (row 9).
  On a route it is a top-level key, and `up` removes it before `kubectl create`, which rejects unknown fields.
- A saved route keeps its labels and its `meta.helm.sh/*` annotations, so Helm still owns a recreated route. The
  following are removed: `status`, `uid`, `resourceVersion`, `generation`, `creationTimestamp`, `managedFields`,
  `ownerReferences` and the `kubectl.kubernetes.io/last-applied-configuration` annotation.
- An entry is never changed once written: an entry is added only for a name the file does not have yet.
- A snapshot is never overwritten or deleted. A verified `up` moves it to `$STATE/restored/<tool>-<UTC time>.json`.

The snapshot is valid only if all of these hold, and a file that fails any check stops the run with exit 2 before
any change:

- the file parses as JSON, and `version` is 1;
- `tool` equals the file name and `kustomization.name`;
- `phase` is one of the three in "States";
- every `suspended` is a boolean, and so is `complete`;
- every `replicas` is an integer of 0 or more;
- every `kind` is in the supported lists;
- every route's `metadata.namespace` is `tools`;
- names are unique within each list.

## States

The state of a tool is its snapshot file, and the cluster is only compared against it.

| State | Meaning |
| --- | --- |
| LIVE | No snapshot file. The script does not own the tool, whatever the cluster shows. |
| RECORDED | The snapshot is written, and the tool is not yet verified dark. |
| DARK | `down` verified it dark. |
| RESTORING | `up` began and has not yet verified it restored. |

```
LIVE --down--> RECORDED --(verified dark)--> DARK --up--> RESTORING --(verified restored)--> LIVE (file archived)
RECORDED, DARK, RESTORING --down--> resume the takedown with the same snapshot --> DARK
RECORDED, DARK, RESTORING --up-->   resume the restore with the same snapshot  --> LIVE
```

`phase` is used only for messages and `status`. Every step is idempotent and runs in the same order whatever the
phase, so correctness does not depend on it.

Two predicates are checked against the live cluster:

- **dark(t):** all of these hold:
  - the Kustomization and every HelmRelease of t are suspended;
  - every workload of t has `spec.replicas == 0` and `status.replicas == 0`, waited for up to the timeout;
  - no route of t exists.
- **restored(t):** all of these hold:
  - each `suspend` equals its recorded value;
  - each recorded workload that still exists has `spec.replicas` equal to its recorded value;
  - the route names of t are exactly the recorded route names.

## Transition table

"Nothing changed" means no command that writes to the cluster ran and no snapshot file was written. Tests in
`scripts/tests/test_tools_takedown.py` check it from the fake cluster's write log.

| # | Row | From | Steps and guard | To | Test |
| --- | --- | --- | --- | --- | --- |
| 1 | Snapshot | LIVE | Read the Kustomizations, HelmReleases, workloads, routes, Pods, HPAs and ScaledObjects. Build the model, run rows 3 to 5, then write every snapshot in scope. Only then make the first change. | RECORDED | `test_snapshot_written_before_first_change` |
| 2 | Snapshot validated before any change | any | down (resuming) and up load and validate every snapshot in scope before the first change. One invalid file stops the run with exit 2. | unchanged | `test_invalid_snapshot_refused_before_any_change[missing,corrupt,wrong-version,bad-replicas,route-outside-tools,name-mismatch]` |
| 3 | Fail loud on an unmatched name | any | A named tool that matches no Kustomization or HelmRelease, or that is ambiguous: exit 2. | unchanged | `test_unknown_tool_name_refused`, `test_ambiguous_name_refused` |
| 4 | Fail loud on an unmatched resource | LIVE | Any of these anywhere in `tools`: exit 2 with the list and a pointer to the manual runbook.<ul><li>a HelmRelease whose owner is not a tool</li><li>a workload or route whose owner is not a tool or one of its HelmReleases</li><li>a Kustomization targeting `tools` whose name does not start with `tools-`</li><li>a DaemonSet, CronJob or Job</li><li>a Pod without an owner</li><li>an HPA or ScaledObject (these undo a plain scale to 0)</li></ul>Tools recorded by an earlier, partial run still resume: row 35. | unchanged | `test_unmatched_resource_refused[hr-no-owner,workload-no-owner,route-no-owner,ks-not-tools-prefix,daemonset,cronjob,bare-pod,hpa,scaledobject]` |
| 5 | `tools-platform` stays up | any | Never in scope, and never suspended, scaled or changed. `down tools-platform` or `up tools-platform`: exit 2. | unchanged | `test_zone_down_never_touches_platform`, `test_platform_name_refused` |
| 6 | Real release names | any | `tools-site` (Kustomization and HelmRelease of the same name) and `tools-foo`/`foo` take each command with their own name. The fixture's names are checked against the repo's manifests in `kubernetes/apps/tools/`, and the script's own reading of those Kustomizations leaves `tools-edge` (no `targetNamespace`) and `tools-platform` out. A missing manifest fails the test. | n/a | `test_names_follow_owner_labels`, `test_fixture_names_match_repo_manifests` |
| 7 | Suspend Flux first | RECORDED | Suspend every Kustomization in scope, then every HelmRelease in scope, already suspended ones included (idempotent). No scale or delete runs before the last suspend. | RECORDED | `test_suspend_precedes_every_scale_and_delete` |
| 8 | No race with a reconcile in flight | RECORDED | After the suspends, wait (with the timeout) until no Kustomization or HelmRelease in scope has `Reconciling=True` with reason `Progressing`. A suspended object starts no new reconcile, so this waits out the one already running. Other reasons are not a reconcile in flight (row 32). At the timeout, warn and go on: rows 9 to 12 still run. | RECORDED | `test_waits_out_inflight_reconcile` |
| 9 | Record before any change, and after suspension | RECORDED | On the first read, before the first suspend, and again on each read after the suspends: add each HelmRelease, workload and route the snapshot lacks (`found: after-suspend`, with its live suspend or replicas) and write the file before suspending, scaling or deleting it. So a HelmRelease is never recorded with the script's own suspend. A recorded entry keeps its recorded value. Once the snapshot is `complete`, routes are no longer added: row 33. | RECORDED | `test_workload_created_before_suspend_is_stopped_and_restored`, `test_new_workload_recorded_before_any_scale`, `test_unrecorded_helmrelease_at_the_start_is_recorded_before_its_suspend` |
| 10 | Scale to 0 | RECORDED | Scale every workload of every tool in scope to 0, whatever its recorded replica count. A workload that is unmatched after suspension is scaled to 0 in `--zone` mode only, and listed. The run then ends with exit 1. | RECORDED | `test_scales_every_workload_including_recorded_zero`, `test_unmatched_after_suspend_darkened_then_fails` |
| 11 | Delete routes | RECORDED | Delete every route of every tool in scope by name (`--ignore-not-found`). Never `--all` in single-tool mode. | RECORDED | `test_single_tool_down_leaves_others_serving` |
| 12 | Verify dark | RECORDED | Re-read and check dark(t) for each tool. If every tool passes: phase `dark`, exit 0. Otherwise exit 1 with what is still serving. | DARK, else RECORDED | `test_down_end_state_is_dark` |
| 13 | Retry after a partial down | RECORDED, DARK, RESTORING | `down` on a tool with a snapshot validates it (row 2), keeps it (no new snapshot) and runs rows 7 to 12. An interrupted `up` is taken dark again from the same snapshot; a route the restore created is not recorded, and a HelmRelease or workload it created is recorded with its live values (row 33). | DARK | `test_partial_down_retried_to_dark[fail-at-suspend-hr,fail-at-scale,fail-at-delete]`, `test_retry_keeps_snapshot_bytes`, `test_down_after_interrupted_up` |
| 14 | Tool merged while the zone is dark | LIVE (new tool) | `down --zone` again: recorded tools resume (row 13), and the new tool is snapshotted (row 1) and taken dark. `status` lists it as live under a zone takedown. | DARK | `test_zone_down_rerun_darkens_new_tool`, `test_status_flags_live_tool_under_zone_takedown` |
| 15 | up validates everything first | RECORDED, DARK, RESTORING | Load and validate every snapshot in scope (row 2) and read the cluster before any change. A tool named in `up` without a snapshot: exit 2. | unchanged | `test_up_without_snapshot_refused`, row 2 tests |
| 16 | Converge before resume | RESTORING | With the reconcilers still suspended, for each tool:<ul><li>create each recorded route that is missing (create, never apply, so an existing route is left alone)</li><li>delete each route of the tool that is not recorded</li><li>scale each recorded workload that exists to its recorded replicas</li></ul>`down` records every workload it scales (rows 9 and 33), so each one it stopped is scaled back. | RESTORING | `test_up_converges_before_resume` |
| 17 | Resume Flux last | RESTORING | Resume only what was active before, each Kustomization before its HelmReleases:<ul><li>`flux resume kustomization` then `flux reconcile kustomization`</li><li>`flux resume helmrelease` then `flux reconcile helmrelease`</li></ul>The reconcile calls wait until the controller has handled the new request. The resume command alone is not trusted to wait. Never `--force`. A reconcile that fails or times out: that tool keeps its snapshot and stops there, the others go on (row 34), exit 1 at the end. | RESTORING | `test_resumes_only_what_was_active`, `test_failed_reconcile_keeps_state` |
| 18 | Converge after the reconcile | RESTORING | Run row 16 again. This undoes what a Helm upgrade during the reconcile may have done: chart replicas on a tool recorded at 0, or a route recreated on a tool that had none. | RESTORING | `test_recorded_zero_stays_zero_through_reconcile`, `test_routeless_tool_stays_routeless_through_reconcile`, `test_delayed_reconcile_cannot_undo_restore` |
| 19 | Verify restored | RESTORING | Re-read and check restored(t) per tool. Each tool that passes: archive its snapshot. Exit 0 if all passed; otherwise exit 1 with the difference, the failed tools' snapshots kept. | LIVE, else RESTORING | `test_up_end_state_matches_snapshot` |
| 20 | Retry after a partial up | RESTORING | `up` again runs rows 15 to 19 with the same snapshot. | LIVE | `test_partial_up_retried[fail-at-create,fail-at-resume,fail-at-reconcile]` |
| 21 | up with nothing recorded | LIVE | Exit 2, and `up --all` with no snapshots also exits 2. | unchanged | `test_up_without_snapshot_refused` |
| 22 | Tool removed from git while dark | RESTORING | The Kustomization is gone, so there is nothing to restore it into. Archive the snapshot with a notice, and restore no routes. | LIVE | `test_tool_removed_while_dark_is_archived_not_restored` |
| 23 | Recorded workload gone | RESTORING | Print a notice, not an error, because a Deployment cannot be rebuilt from replicas alone. The rest of the tool is restored and verified. | LIVE | `test_missing_workload_is_a_notice` |
| 24 | Restore does not rely on Helm drift detection | RESTORING | Routes come back from the snapshot (row 16) and replicas from `kubectl scale`. No Helm upgrade is needed, and none is forced. | LIVE | `test_restore_without_any_helm_upgrade` (the fake's reconcile changes nothing) |
| 25 | Mixed prior states | any | See "Mixed states" below. | n/a | `test_mixed_states_down_then_up` |
| 26 | One run at a time | any | `flock` on `$STATE/.lock`, non-blocking. Busy: exit 3, and nothing is read or written. | unchanged | `test_second_run_refused_while_locked` |
| 27 | Dry run | any | Reads only. Prints the planned commands, takes no lock and writes no state. Refusals (rows 2 to 5) still apply. | unchanged | `test_dry_run_writes_nothing`, `test_dry_run_prints_planned_commands` |
| 28 | State outside the repo | any | `$STATE` inside a git work tree: exit 2. The snapshot holds real hostnames, and this repo is public. | unchanged | `test_state_inside_git_worktree_refused` |
| 29 | Suspension survives a parent reconcile | n/a | No manifest under `kubernetes/apps/tools/` sets `spec.suspend`. If one did, the parent Kustomization would undo `flux suspend` on its next apply. This is a static test over the repo. | n/a | `test_no_tools_manifest_sets_suspend` |
| 30 | Single tool leaves the rest alone | LIVE | `down foo` changes only foo's objects. Every other tool, `tools-site` and `tools-platform` keep their suspend flags, replicas and routes. | DARK (foo) | `test_single_tool_down_leaves_others_serving` |
| 31 | Up some, keep others dark | DARK | `up foo` while the zone is dark restores foo only. The other tools stay DARK, which is how a tool under investigation stays down. | LIVE (foo) | `test_up_one_keeps_rest_dark` |
| 32 | A failing tool goes dark | LIVE, RECORDED | A failed reconcile leaves `Reconciling=True` with reason `ProgressingWithRetry`, and a suspended object keeps it (both controllers return early on a suspended object). That is not a reconcile in flight (row 8), so `down` does not wait for it. If a real reconcile (`Progressing`) is still running at the timeout, `down` warns and still scales and deletes; the dark check (row 12) decides the exit code. | DARK | `test_failing_tool_goes_dark[helmrelease,kustomization-zone]`, `test_inflight_reconcile_past_the_timeout_still_goes_dark` |
| 33 | Routes are closed once complete | DARK, RESTORING | `complete` is set when the tool is first verified dark, or when `up` starts on it. A later `down` deletes a route the snapshot lacks and prints it, but does not record it: `up` creates recorded routes, so a route an interrupted `up` created would otherwise be restored as if it had been there before. HelmReleases and workloads the snapshot lacks are still recorded with their live values (row 9), then suspended or scaled to 0: `up` only resumes and scales what is recorded, and Flux created them, so a reconcile with no new chart would not bring them back. | DARK | `test_down_after_interrupted_up_records_nothing_the_restore_created`, `test_workload_created_after_verified_dark_is_recorded_and_restored`, `test_helmrelease_created_by_an_interrupted_up_is_recorded_and_resumed`, `test_helmrelease_appearing_after_the_snapshot_is_complete_is_recorded_and_suspended`, `test_snapshot_complete_only_once_dark_or_up_started`, `test_up_started_completes_a_snapshot_never_verified_dark` |
| 34 | One failed tool does not block the rest | RESTORING | `up` runs each step (converge, resume and reconcile, converge, verify) per tool. A tool whose step fails drops out of the later steps and keeps its snapshot in phase `restoring`; the other tools are restored, verified and archived. Exit 1 at the end, naming the failed tools. A re-run of `up --all` then only has the failed ones. | LIVE (others) | `test_up_all_restores_the_others_when_one_reconcile_fails`, `test_partial_up_retried` |
| 35 | Partial down, then a new tool and an unmatched resource | RECORDED (old), LIVE (new) | `down` again: the recorded tools resume (row 13), and the new tools are refused (row 4): not recorded, not changed. Exit 1 naming both. Under `--zone` the unmatched workloads are scaled to 0 and not recorded (row 10), and the message says so. With no recorded tool in scope, row 4 applies as it is: exit 2, nothing changed. | DARK (old), LIVE (new) | `test_zone_down_rerun_resumes_recorded_and_refuses_only_new_tool`, `test_down_new_tool_with_unmatched_still_refused_before_any_change` |
| 36 | `tools-edge` stays up | any | No `targetNamespace`, so not a tool: never in scope, never suspended, never named in `status`. `down tools-edge`: exit 2 (unknown name). The fixture test accepts it as the one Kustomization without `targetNamespace`. | unchanged | `test_zone_down_leaves_tools_edge_alone`, `test_fixture_names_match_repo_manifests` |

### Mixed states

The prior state of each tool is recorded per component, and every tool is taken fully dark whatever it was before.
`up` restores each component to its recorded value. `investigated` was taken down in an earlier run and is not named
in `up`.

| Tool | Kustomization suspended | HelmRelease suspended | Replicas | Route | After down | After `up` (others) |
| --- | --- | --- | --- | --- | --- | --- |
| live | no | no | 1 | yes | dark | no, no, 1, route |
| zero | no | no | 0 | yes | dark | no, no, 0, route (stays 0 through the reconcile) |
| hrsusp | no | yes | 1 | yes | dark | no, yes, 1, route (route back, HelmRelease still suspended) |
| kssusp | yes | no | 1 | yes | dark | yes, no, 1, route |
| allsusp | yes | yes | 0 | no | dark | yes, yes, 0, no route |
| routeless | no | no | 1 | no | dark | no, no, 1, no route (a route Helm recreates is deleted) |
| investigated | (recorded earlier) |  |  |  | dark | dark |

## Fake cluster for the tests

flux and kubectl are stubs that read and write one JSON cluster file, so the script's own re-reads and checks see
the effect of its commands. Unlike the #1387 tests, the stubs are not only a log of commands. The stub models the
worst case:

- **Resume:** `flux resume` clears `suspend` and leaves the reconcile pending. Only `flux reconcile` runs it.
- **Delayed reconcile:** a reconcile that is still pending when the script exits runs afterwards (row 18).
- **Reconcile as upgrade:** a reconcile can be set to act as a Helm upgrade. The upgrade resets replicas to the chart
  value and recreates the chart's routes.
- **Reconcile in flight:** a trigger runs a reconcile between the snapshot read and the first suspend (rows 8
  and 9). It sets `Reconciling=True` with reason `Progressing` until it fires. A test can set any other conditions
  by hand; the fake's suspend leaves them alone, as the controllers do (row 32).
- **Fail once:** the first command that matches a pattern fails (rows 13 and 20).

Each test asserts the cluster's end state, and the order of commands where order is the rule (rows 7 and 17).

## Verdicts from the #1387 rounds

| Verdict | Finding | Rows |
| --- | --- | --- |
| 528c (round 1) | Kustomization `tools-foo` but HelmRelease and Deployment `foo`: the script looked up the wrong name | 6 |
| 867dbd34 (round 2) | Unmatched resources silently skipped; a Deployment created before suspension missed; an `hrsusp` route never restored | 4, 9, 10, 25 (hrsusp) |
| e0d9 (round 3) | Recorded-zero Deployment not scaled after a reconcile; `up` let a recorded-zero tool come back | 10, 18, 25 (zero) |
| review4 (round 4) | Independent lists, not per-tool state; a stopped tool comes back through reconcile | Snapshot, 18, 25 |
| review5 (round 5) | Held or partly suspended tools left serving during down | 7, 10, 25, 31 |
| ff434093 (round 6) | Partial down not retryable; new workloads not persisted before scaling; restore races the reconcile; route files checked after reopening | 2, 9, 13, 15 to 18 |
| 7c1104 (runbook) | `tools-site` release name, `tools-platform` excluded, no reliance on drift detection | 5, 6, 24 |
| #1473 round 1 | A failing tool never went dark; a `down` after an interrupted `up` recorded what the restore created; one failed reconcile blocked `up --all`; the fixture test failed on `tools-edge`; a read failure is exit 1; a partial zone down plus a new tool refused everything | 32, 33, 34, 36, exit codes, 35 |
| #1473 round 2 | A complete snapshot stopped recording HelmReleases and workloads, so `up` left what a later `down` stopped at 0 or suspended; a HelmRelease present at the start but not in the snapshot was recorded with the script's own suspend; the row 35 message under `--zone` did not say the unmatched workloads were scaled to 0 | 9, 16, 33, 35 |

## Decisions for the lead

1. **Language:** Python (stdlib) in place of bash and jq. The reason is in "Commands".
2. **Strict refusal:** an unmatched resource anywhere in `tools` refuses even a single-tool `down` (row 4). The
   manual runbook is the fallback. The alternative is to darken anyway and fail afterwards, which is less
   predictable.
3. **The snapshot wins over git:** `up` restores the snapshot's replicas and route set even when a merge changed
   them while the tool was dark (rows 16 and 18). Merges to `kubernetes/apps/tools/` stay held while a tool is dark,
   as the runbook already says.
4. **"Resume last":** read here as the order in `up`: converge while suspended, then resume and wait, then converge
   again and verify.
5. **`--hold` is dropped** in favor of naming tools on `up` (row 31).
