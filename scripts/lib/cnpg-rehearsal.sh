# shellcheck shell=bash
# shellcheck disable=SC2154 # logs, src, home and runbook are the caller's
# Helpers for scripts/cnpg-rollback-rehearsal.sh, sourced by it and by scripts/tests/test_cnpg_rehearsal.py.
# The caller sets: logs (log folder), src (the operator's working folder), home (the operator's HOME), runbook.

log() { printf '\n=== %s\n' "$*"; }

# annotate LEVEL TITLE FILE: a GitHub Actions annotation with the file's text (readable through the API), on CI only.
annotate() {
  [ -n "${GITHUB_ACTIONS:-}" ] || return 0
  local text
  text="$(sed 's/\x1b\[[0-9;]*m//g' "$3" | tail -c 3900 | sed -e 's/%/%25/g' -e 's/\r/%0D/g' | awk '{ printf "%s%%0A", $0 }')"
  printf '::%s title=%s::%s\n' "$1" "$2" "$text"
}

die() {
  trap - ERR
  printf '\nREHEARSAL FAILED: %s\n' "$*" >&2
  if [ -n "${kind_pinned:-}" ]; then # only once the clients are pinned to the kind cluster
    kubectl get clusters.postgresql.cnpg.io,backups.postgresql.cnpg.io,jobs,pods -A 2>/dev/null | grep -v kube-system || true
    kubectl get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io -A 2>/dev/null || true
    kubectl -n self-hosted get events --sort-by=.lastTimestamp 2>/dev/null | tail -n 30 || true
  fi
  sleep 1
  if [ -f "$logs/all.log" ]; then
    tail -n 150 "$logs/all.log" > "$logs/failure.txt"
    annotate error "Rehearsal failed: $*" "$logs/failure.txt"
  fi
  exit 1
}

# pin_clients DIR KUBECONFIG: wrappers for kubectl, flux and helm in DIR, first on PATH, that always pass
# --kubeconfig KUBECONFIG to the real binary. A mise shim sets KUBECONFIG to the repo's live kubeconfig for every
# command it runs, over the exported one; an explicit --kubeconfig wins over that. The real binary is the first on
# PATH outside DIR and mise's shims; a shim is used only when there is nothing else (still with the flag).
pin_clients() {
  local dir=$1 cfg=$2 tool real p
  local -a parts
  mkdir -p "$dir"
  IFS=: read -ra parts <<< "$PATH"
  for tool in kubectl flux helm; do
    real=''
    for p in "${parts[@]}"; do
      case "$p" in "$dir" | */mise/shims | */mise/shims/) continue ;; esac
      if [ -x "$p/$tool" ]; then real="$p/$tool"; break; fi
    done
    if [ -z "$real" ]; then
      for p in "${parts[@]}"; do
        [ "$p" != "$dir" ] && [ -x "$p/$tool" ] && { real="$p/$tool"; break; }
      done
    fi
    [ -n "$real" ] || die "no $tool on PATH"
    printf '#!/usr/bin/env bash\nexport KUBECONFIG=%q\nexec %q --kubeconfig %q "$@"\n' "$cfg" "$real" "$cfg" > "$dir/$tool"
    chmod +x "$dir/$tool"
  done
  export KUBECONFIG="$cfg"
  case ":$PATH:" in *":$dir:"*) ;; *) export PATH="$dir:$PATH" ;; esac
  hash -r
}

# assert_kind_context NAME DIR: before any change, the pinned clients must reach the kind cluster NAME and nothing
# else: the wrappers in DIR are what runs, the kubeconfig's current context is kind-NAME on a local API, and that
# API has the kind node. Anything else ends the run before the first apply.
assert_kind_context() {
  local name=$1 dir=$2 tool ctx server
  for tool in kubectl flux helm; do
    [ "$(command -v "$tool")" = "$dir/$tool" ] || die "$tool resolves to $(command -v "$tool"), not the pinned wrapper"
  done
  ctx="$(kubectl config current-context)" || die "the kind kubeconfig has no current context"
  [ "$ctx" = "kind-$name" ] || die "the current context is '$ctx', not kind-$name: refusing to change anything"
  server="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')" \
    || die "could not read the server of context $ctx"
  case "$server" in
    https://127.0.0.1:* | https://localhost:* | 'https://[::1]:'*) ;;
    *) die "context $ctx points at '$server', not a local kind API: refusing to change anything" ;;
  esac
  kubectl get node "$name-control-plane" -o name >/dev/null \
    || die "the API of context $ctx has no node $name-control-plane: not the kind cluster"
  kind_pinned=1
  echo "pinned kubectl, flux and helm to context $ctx ($server)"
}

# block FILE NAME: the body of the fenced block "```sh rehearse=NAME" (indented fences too).
block() {
  awk -v want="rehearse=$2" '
    !on && $1 == "```sh" && $2 == want { on = 1; match($0, /^ */); pad = RLENGTH; next }
    on && $1 == "```" { found = 1; exit }
    on { print substr($0, pad + 1) }
    END { exit found ? 0 : 1 }' "$1"
}

# run NAME [EXPECT] [FILE]: the runbook's vars block, $overrides (set it for one call only: overrides=… run NAME),
# then block NAME, in a fresh bash in $src (the operator's shell). Every "!!" line fails the rehearsal, except when
# it matches EXPECT, which must then appear. INTERACTIVE=1 run NAME ...: the same, pasted into an interactive bash
# (history expansion on, as in a terminal).
run() {
  local name=$1 expect=${2:-} file=${3:-$runbook} body
  body="$(block "$file" "$name")" || die "no block rehearse=$name in $file"
  run_script "$name" "$expect" "$(block "$runbook" vars)
${overrides:-}
$body"
}

# run_script NAME EXPECT SCRIPT: as run, with the whole script given. The script's exit status must be
# ${EXPECT_RC:-0}; a timeout (BLOCK_TIMEOUT, default 1500 s) or any other status fails the rehearsal.
steps=0
run_script() {
  local name=$1 expect=$2 script=$3 out rc want=${EXPECT_RC:-0}
  steps=$((steps + 1))
  out="$logs/$(printf '%02d' "$steps")-$name.log"
  log "runbook block: $name${INTERACTIVE:+ (interactive bash)}"
  if [ -n "${INTERACTIVE:-}" ]; then
    # A block on stdin must not read stdin itself (kubectl exec -i, read): that would eat the lines after it.
    if (cd "$src" && HOME="$home" PS1='$ ' PS2='> ' timeout "${BLOCK_TIMEOUT:-1500}" bash --norc -i <<< "$script") 2>&1 \
      | { grep -v -e 'cannot set terminal process group' -e 'no job control in this shell' || true; } | tee "$out"; then
      rc=0
    else
      rc=${PIPESTATUS[0]}
    fi
  else
    if (cd "$src" && HOME="$home" timeout "${BLOCK_TIMEOUT:-1500}" bash -c "$script") 2>&1 | tee "$out"; then
      rc=0
    else
      rc=${PIPESTATUS[0]}
    fi
  fi
  { printf '\n### %s (exit %s)\n' "$(basename "$out" .log)" "$rc"; cat "$out"; } >> "$logs/proof.txt"
  [ "$rc" != 124 ] || die "block $name timed out after ${BLOCK_TIMEOUT:-1500} s"
  [ "$rc" = "$want" ] || die "block $name exited $rc, expected $want"
  if [ -n "$expect" ]; then
    grep -qE "$expect" "$out" || die "block $name: expected a line matching '$expect'"
    if grep '^!!' "$out" | grep -vqE "$expect"; then die "block $name stopped"; fi
  elif grep -q '^!!' "$out"; then
    die "block $name stopped"
  fi
  command cp -f "$out" "$logs/$name.log"
}
expect_in() { grep -qE "$2" "$logs/$1.log" || die "block $1: expected '$2'"; }

# The initdb patch the rehearsal starts from when the incoming ks.yaml has none (a PR 2 or a section 7 PR is open):
# the one on main at the time of writing. The rehearsal always starts from initdb, as the live cluster did.
known_initdb='apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: not-used
spec:
  bootstrap:
    initdb:
      database: turvis
      owner: turvis
      dataChecksums: true
      localeCollate: en_US.utf8
      localeCType: en_US.utf8
      postInitApplicationSQL:
        - ALTER ROLE turvis CREATEROLE'

# initial_ks IN OUT: the three Turvis Kustomizations of IN (turvis/ks.yaml) as the rehearsal's starting point: the
# bucket as source, dependsOn only what exists here, and for postgres-turvis the backup component and an initdb
# bootstrap whatever IN has (cnpg/restore back to cnpg/backup, a recovery patch out, the initdb patch from IN or
# known_initdb), plus one kind-only patch (storage class, no hugepages, no PodMonitor).
initial_ks() {
  # shellcheck disable=SC2016 # yq expressions, not shell
  INITDB="$known_initdb" yq '
    select(.metadata.name == "postgres-turvis" or .metadata.name == "turvis-keycloak" or .metadata.name == "turvis")
    | .spec.sourceRef.kind = "Bucket"
    | .spec.dependsOn |= ((. // []) | map(select(.name == "postgres-turvis" or .name == "turvis-keycloak")))
    | with(select(.metadata.name == "postgres-turvis");
        del(.spec.dependsOn)
        | .spec.components |= map(sub("components/cnpg/restore$"; "components/cnpg/backup"))
        | .spec.patches |= map(select(.patch | test("recovery:") | not))
        | .spec.patches |= (
            (map(select(.patch | test("initdb:"))) | length) as $n
            | if $n == 0 then [{"target": {"kind": "Cluster"}, "patch": strenv(INITDB)}] + . else . end)
        | .spec.patches += [{
            "target": {"kind": "Cluster"},
            "patch": "- op: replace\n  path: /spec/storage/storageClass\n  value: standard\n- op: remove\n  path: /spec/resources/limits/hugepages-2Mi\n- op: replace\n  path: /spec/monitoring/enablePodMonitor\n  value: false\n"}])
  ' "$1" > "$2"
  [ "$(yq ea '[select(.kind == "Kustomization")] | length' "$2")" = 3 ] || die "expected three Kustomizations in $1"
  # shellcheck disable=SC2016
  yq ea -e '[select(.metadata.name == "postgres-turvis")
      | ((.spec.components | join(",")) == "../../../../components/cnpg/backup")
        and ([.spec.patches[].patch | select(test("initdb:"))] | length == 1)
        and ([.spec.patches[].patch | select(test("recovery:"))] | length == 0)] | .[0]' "$2" >/dev/null \
    || die "the initial postgres-turvis Kustomization is not backup + initdb"
}

# initial_cluster_ks IN OUT: cluster-apps from IN (flux/cluster/ks.yaml) with only its cluster-secrets substituteFrom
# patch (so a PR 2 patch for the recovery ConfigMap is not there at the start) and the bucket as source.
initial_cluster_ks() {
  yq 'select(.metadata.name == "cluster-apps") | .spec.sourceRef.kind = "Bucket"
    | .spec.patches |= map(select((.patch | type) == "!!str"
        and (.patch | test("name: cluster-secrets")) and (.patch | test("postgres-turvis-recovery") | not)))' \
    "$1" > "$2"
  [ "$(yq '.spec.patches | length' "$2")" = 1 ] || die "expected one substituteFrom patch on cluster-apps in $1"
}
