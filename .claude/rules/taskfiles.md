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
- mise shims force `KUBECONFIG=./kubeconfig` inside the repo: kubectl needs the repo as its working directory, and the real binaries must come ahead on `PATH` when you want another kubeconfig.
- Validate every option right after parsing, before any side effect.
- Pause a KEDA-scaled workload with the annotation, not `scale 0`; check VolSync's snapshot count before you trust "Successful".
