---
paths:
  - "Taskfile.yaml"
  - ".taskfiles/**"
  - "scripts/**"
  - ".mise.toml"
---

# Taskfile and script lessons

- Task's shell is not bash. `test "x" -ge 0` is true for a non-number: use a `case` pattern. One failed `x="$(cmd)"` ends the whole block.
- Run a whole task with stub `kubectl` and `flux` first on `PATH` to reach the failure paths.
- `.mise.toml` sets `KUBECONFIG` to the repo's `kubeconfig` (an absolute path from `config_root`) for every command run through mise. To use another cluster, pass `--kubeconfig <file>` or export `KUBECONFIG` after mise has loaded its environment.
- Validate every option right after parsing, before any side effect.
- Pause a KEDA-scaled workload with the annotation, not `scale 0`; check VolSync's snapshot count before you trust "Successful".
- `kubectl delete` has no UID precondition: a lock that must not be released by name is released with `kubectl replace` of the object as read (UID and resourceVersion are checked); an awk SQL guard must parse strings and comments, and collapse strings only when no quote sits in a comment or quoted name (busybox awk is ~6x slower than mawk).
- A test stub's shebang passes all its flags as one argument on Linux: `#!python -IS`, not `-I -S`. A fake API must reject what the real one rejects (unknown fields on `kubectl create`), or a test passes over a real failure; break the script on purpose to see the tests fail.
- A script that resumes from its own snapshot records what the snapshot lacks from its first read, before its own first change (a suspend it then reads back is not the prior state). In the takedown fake, an object a "reconcile in flight" creates must also be in that Kustomization's git, or the next reconcile prunes it.
- `task check` (`scripts/check-all.py`) mirrors the CI check workflows: a new check script or workflow gets its entry in `CHECKS` there, with the tools it needs so a missing tool is a SKIP, not a FAIL.
- Pass whole API rulesets through stdin (`jq -s`, `curl --data-binary @-`): Linux caps individual command arguments at 128 KiB on systems with 4 KiB pages.
- A one-off Job or pod a task creates in an app namespace must pass Pod Security baseline (no `privileged`, host paths or extra capabilities): the Job is admitted, its pods are refused (`FailedCreate`) and the task only fails at its timeout. Pod Security enforces on Pods only, so a Job dry-run passes either way: dry-run the pod template as a Pod (`yq '{"apiVersion":"v1","kind":"Pod","metadata":{"name":"check","namespace":.metadata.namespace},"spec":.spec.template.spec}' | kubectl create --dry-run=server -f -`).
- A runbook block is pasted into an interactive shell, where history expansion applies inside double quotes: `echo "!! stop"` runs the previous command instead. Turn it off in the vars block (`set +H`) and rehearse at least one block through `bash --norc -i`. A "stop" check must fail closed: a failed `x="$(cmd | jq …)"` is an empty string, not "nothing found".
- A script that must never reach the live cluster pins every client itself: a wrapper per tool (`kubectl`, `flux`, `helm`) first on `PATH` that passes `--kubeconfig <its file>` (a mise shim resets `KUBECONFIG`, the flag wins), then checks the current context and a node only that cluster has before its first change. It deletes only a kind cluster it created (check `kind get clusters` first). Test it with a fake shim that forces the live kubeconfig (`scripts/tests/test_cnpg_rehearsal.py`).
- Evidence a destructive block relies on (a backup, a WAL check, an export) is voided at the start of each new attempt and recorded against that attempt's id (`wal_ok=<backup>`), never as `yes`; an append-only state file keeps the history and the last line wins. Delete dependants (PVCs) only after `kubectl get … --ignore-not-found -o name` succeeded and printed nothing: that separates "gone" from a failed read. A harness that runs blocks must fail on their exit status and timeout, not only on printed stop lines.
