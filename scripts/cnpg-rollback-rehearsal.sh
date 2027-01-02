#!/usr/bin/env bash
# Rehearse docs/runbooks/turvis-cnpg-rollback.md end to end in a throwaway kind cluster. It never reads or changes the
# live cluster: it makes its own kubeconfig and points every command at the kind cluster.
#
# What runs: CNPG and the Barman Cloud plugin at the repo's versions, Flux 2.10.2 reading a Bucket (a scratch Garage)
# instead of Git, the real postgres-turvis Kustomization (from turvis/ks.yaml) and db/ folder, and two app-template
# stand-ins for the turvis and turvis-keycloak HelmReleases. The runbook's `rehearse=<name>` blocks run as written,
# after its `vars` block (the suspend block pasted into an interactive bash); the Git steps (PR 1 to 4) are edits of
# the local tree, uploaded to the bucket. A stale public route checks that resume-keycloak keeps Keycloak at 0.
#
# The run: prove the target with the scratch restore (restore-cnpg.md), stop the apps, PR 1, PR 2 with an injected
# wrong target, fresh backup, WAL check, delete, a recovery that fails, section 7 back to the fresh backup and the
# original timeline, a second rollback with the right target, PR 3, resume, PR 4. Each step checks its result.
#
# Needs docker, kind, kubectl, helm, flux, jq, yq (v4), aws (CLI) and openssl. KEEP=1 keeps the kind cluster.
# CI: .github/workflows/cnpg-rollback-rehearsal.yaml.
set -Eeuo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
runbook="$repo/docs/runbooks/turvis-cnpg-rollback.md"
scratch_runbook="$repo/docs/runbooks/restore-cnpg.md"
kind_name="${KIND_NAME:-cnpg-rehearsal}"
tmp="$(mktemp -d)"
src="$tmp/src"       # the "main checkout" Flux reads, through the bucket
home="$tmp/home"     # HOME of the operator shell: the runbook keeps its state in $HOME/turvis-rollback
logs="${REHEARSAL_LOGS:-$tmp/logs}"
mkdir -p "$src" "$home" "$logs"
export KUBECONFIG="$tmp/kubeconfig"
exec > >(tee -a "$logs/all.log") 2>&1

# Versions from the repo, so the rehearsal follows Renovate.
cnpg_chart="$(yq '.spec.ref.tag' "$repo/kubernetes/apps/database/cnpg/app/ocirepository.yaml")"
barman_tag="$(yq '.spec.values.controllers["barman-cloud"].containers["barman-cloud"].image.tag | sub("@.*$"; "")' \
  "$repo/kubernetes/apps/database/cnpg/barman-cloud/helmrelease.yaml")"
cert_manager="$(yq '.spec.ref.tag' "$repo/kubernetes/apps/cert-manager/cert-manager/app/ocirepository.yaml")"
eso="$(yq '.spec.ref.tag' "$repo/kubernetes/apps/external-secrets/external-secrets/app/ocirepository.yaml")"
garage_image="$(yq '.spec.values.controllers.[].containers.[].image | select(.repository == "*garage") | .repository + ":" + .tag' \
  "$repo/kubernetes/apps/self-hosted/turvis/garage/helmrelease.yaml" | head -n 1)"
gateway_api=v1.3.0
one_way_image=registry.k8s.io/pause:3.10 # stands in for the one-way release
previous_image=registry.k8s.io/pause:3.9 # stands in for the last good release

s3_key="GK$(openssl rand -hex 12)"
s3_secret="$(openssl rand -hex 32)"
s3_host=http://localhost:30900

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
  kubectl get clusters.postgresql.cnpg.io,backups.postgresql.cnpg.io,jobs,pods -A 2>/dev/null | grep -v kube-system || true
  kubectl get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io -A 2>/dev/null || true
  kubectl -n self-hosted get events --sort-by=.lastTimestamp 2>/dev/null | tail -n 30 || true
  sleep 1
  tail -n 150 "$logs/all.log" > "$logs/failure.txt"
  annotate error "Rehearsal failed: $*" "$logs/failure.txt"
  exit 1
}
trap 'die "line $LINENO: $BASH_COMMAND"' ERR
cleanup() {
  if [ "${KEEP:-}" = 1 ]; then
    echo "kept kind cluster $kind_name (KUBECONFIG=$KUBECONFIG)"
  else
    kind delete cluster --name "$kind_name" >/dev/null 2>&1 || true
    rm -rf "$tmp"
  fi
}
trap cleanup EXIT

# block FILE NAME: the body of the fenced block "```sh rehearse=NAME" (indented fences too).
block() {
  awk -v want="rehearse=$2" '
    !on && $1 == "```sh" && $2 == want { on = 1; match($0, /^ */); pad = RLENGTH; next }
    on && $1 == "```" { found = 1; exit }
    on { print substr($0, pad + 1) }
    END { exit found ? 0 : 1 }' "$1"
}

# run NAME [EXPECT] [FILE]: the runbook's vars block, the overrides, then block NAME, in a fresh bash in $src (the
# operator's shell). Every "!!" line fails the rehearsal, except when it matches EXPECT, which must then appear.
# INTERACTIVE=1 run NAME ...: the same, pasted into an interactive bash (history expansion on, as in a terminal).
overrides="first_bad='0004_one_way.sql'"
run() {
  local name=$1 expect=${2:-} file=${3:-$runbook} body
  body="$(block "$file" "$name")" || die "no block rehearse=$name in $file"
  run_script "$name" "$expect" "$(block "$runbook" vars)
$overrides
$body"
}
steps=0
run_script() {
  local name=$1 expect=$2 script=$3 out
  steps=$((steps + 1))
  out="$logs/$(printf '%02d' "$steps")-$name.log"
  log "runbook block: $name${INTERACTIVE:+ (interactive bash)}"
  if [ -n "${INTERACTIVE:-}" ]; then
    # A block on stdin must not read stdin itself (kubectl exec -i, read): that would eat the lines after it.
    (cd "$src" && HOME="$home" PS1='$ ' PS2='> ' timeout "${BLOCK_TIMEOUT:-1500}" bash --norc -i <<< "$script") 2>&1 \
      | grep -v -e 'cannot set terminal process group' -e 'no job control in this shell' | tee "$out" || true
  else
    (cd "$src" && HOME="$home" timeout "${BLOCK_TIMEOUT:-1500}" bash -c "$script") 2>&1 | tee "$out" || true
  fi
  { printf '\n### %s\n' "$(basename "$out" .log)"; cat "$out"; } >> "$logs/proof.txt"
  if [ -n "$expect" ]; then
    grep -qE "$expect" "$out" || die "block $name: expected a line matching '$expect'"
    if grep '^!!' "$out" | grep -vqE "$expect"; then die "block $name stopped"; fi
  elif grep -q '^!!' "$out"; then
    die "block $name stopped"
  fi
  command cp -f "$out" "$logs/$name.log"
}
expect_in() { grep -qE "$2" "$logs/$1.log" || die "block $1: expected '$2'"; }

state() { (set +u; . "$home/turvis-rollback/state.env"; eval "printf '%s' \"\$$1\""); }
primary() { kubectl -n self-hosted get clusters.postgresql.cnpg.io postgres-turvis -o jsonpath='{.status.currentPrimary}'; }
sql() { kubectl -n self-hosted exec -i "$(primary)" -c postgres -- psql -qAtX -v ON_ERROR_STOP=1 "$@"; }
wait_for() { # wait_for SECONDS DESCRIPTION COMMAND...
  local n=$1 what=$2; shift 2
  for _ in $(seq 1 $((n / 5))); do "$@" >/dev/null 2>&1 && return 0; sleep 5; done
  die "timed out waiting for $what"
}

# --- The kind cluster ------------------------------------------------------------------------------------------------

log "kind cluster $kind_name; CNPG chart $cnpg_chart, Barman Cloud plugin $barman_tag, cert-manager $cert_manager, ESO CRDs $eso"
cat > "$tmp/kind.yaml" <<'EOF'
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
    extraPortMappings:
      - containerPort: 30900
        hostPort: 30900
EOF
kind create cluster --name "$kind_name" --config "$tmp/kind.yaml" --kubeconfig "$KUBECONFIG" --wait 3m

kubectl apply --server-side -f "https://github.com/kubernetes-sigs/gateway-api/releases/download/$gateway_api/standard-install.yaml" >/dev/null
# Only the CRDs: the ExternalSecrets in db/ apply, and the rehearsal makes their Secrets by hand.
kubectl apply --server-side -f "https://raw.githubusercontent.com/external-secrets/external-secrets/v$eso/deploy/crds/bundle.yaml" >/dev/null
kubectl apply -f "https://github.com/cert-manager/cert-manager/releases/download/$cert_manager/cert-manager.yaml" >/dev/null
for d in cert-manager cert-manager-webhook cert-manager-cainjector; do kubectl -n cert-manager rollout status "deploy/$d" --timeout=5m; done
helm install cnpg oci://ghcr.io/cloudnative-pg/charts/cloudnative-pg --version "$cnpg_chart" \
  -n cnpg-system --create-namespace --wait --timeout 5m >/dev/null
wait_for 180 "the Barman Cloud plugin manifest" kubectl apply \
  -f "https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/$barman_tag/manifest.yaml"
kubectl -n cnpg-system rollout status deploy/barman-cloud --timeout=5m
flux install --components=source-controller,kustomize-controller,helm-controller --network-policy=false
flux version

# --- Scratch S3: Garage, one bucket for backups, one for the Flux source ---------------------------------------------

log "Garage ($garage_image)"
kubectl create namespace garage
kubectl -n garage create configmap garage --from-file=garage.toml=/dev/stdin <<EOF
metadata_dir = "/var/lib/garage/meta"
data_dir = "/var/lib/garage/data"
db_engine = "sqlite"
replication_factor = 1
rpc_bind_addr = "127.0.0.1:3901"
rpc_public_addr = "127.0.0.1:3901"
rpc_secret = "$(openssl rand -hex 32)"
[s3_api]
s3_region = "us-east-1"
api_bind_addr = "0.0.0.0:3900"
EOF
kubectl -n garage apply -f - <<EOF
apiVersion: apps/v1
kind: Deployment
metadata: {name: garage}
spec:
  selector: {matchLabels: {app: garage}}
  template:
    metadata: {labels: {app: garage}}
    spec:
      containers:
        - name: garage
          image: $garage_image
          volumeMounts:
            - {name: config, mountPath: /etc/garage.toml, subPath: garage.toml}
            - {name: data, mountPath: /var/lib/garage}
      volumes:
        - {name: config, configMap: {name: garage}}
        - {name: data, emptyDir: {}}
---
apiVersion: v1
kind: Service
metadata: {name: garage}
spec:
  type: NodePort
  selector: {app: garage}
  ports: [{name: s3, port: 3900, targetPort: 3900, nodePort: 30900}]
EOF
kubectl -n garage rollout status deploy/garage --timeout=5m
garage() { kubectl -n garage exec deploy/garage -- /garage "$@"; }
wait_for 120 "Garage" garage status
node="$(garage node id -q | cut -d@ -f1)"
garage layout assign -z dc1 -c 1G "$node" >/dev/null
garage layout apply --version 1 >/dev/null
garage key import --yes -n rehearsal "$s3_key" "$s3_secret" >/dev/null
for b in turvis-postgres flux-source; do
  garage bucket create "$b" >/dev/null
  garage bucket allow --read --write --owner "$b" --key rehearsal >/dev/null
done
export AWS_ACCESS_KEY_ID="$s3_key" AWS_SECRET_ACCESS_KEY="$s3_secret" AWS_DEFAULT_REGION=us-east-1

# --- The repo tree Flux reads ----------------------------------------------------------------------------------------

log "source tree"
mkdir -p "$src/kubernetes/components" "$src/kubernetes/apps/self-hosted/turvis" "$src/kubernetes/flux/cluster"
cp -r "$repo/kubernetes/components/cnpg" "$src/kubernetes/components/"
cp -r "$repo/kubernetes/apps/self-hosted/turvis/db" "$src/kubernetes/apps/self-hosted/turvis/"
cp "$repo/kubernetes/components/common/repos/app-template/ocirepository.yaml" "$src/kubernetes/apps/self-hosted/app-template.yaml"
printf 'resources:\n  - ./self-hosted\n' > "$src/kubernetes/apps/kustomization.yaml"
printf 'namespace: self-hosted\nresources:\n  - ./app-template.yaml\n  - ./turvis/ks.yaml\n' \
  > "$src/kubernetes/apps/self-hosted/kustomization.yaml"

# cluster-apps as in kubernetes/flux/cluster/ks.yaml, with its substituteFrom patch only and the bucket as source.
yq 'select(.metadata.name == "cluster-apps") | .spec.sourceRef.kind = "Bucket" | .spec.patches = [.spec.patches[0]]' \
  "$repo/kubernetes/flux/cluster/ks.yaml" > "$src/kubernetes/flux/cluster/ks.yaml"

# The three Turvis Kustomizations from turvis/ks.yaml: the bucket as source, dependsOn only what exists here, and for
# the Cluster one kind-only patch (storage class, no hugepages, no PodMonitor). The initdb patch is untouched.
# shellcheck disable=SC2016 # yq expressions, not shell
yq '
  select(.metadata.name == "postgres-turvis" or .metadata.name == "turvis-keycloak" or .metadata.name == "turvis")
  | .spec.sourceRef.kind = "Bucket"
  | .spec.dependsOn |= ((. // []) | map(select(.name == "postgres-turvis" or .name == "turvis-keycloak")))
  | with(select(.metadata.name == "postgres-turvis"); del(.spec.dependsOn) | .spec.patches += [{
      "target": {"kind": "Cluster"},
      "patch": "- op: replace\n  path: /spec/storage/storageClass\n  value: standard\n- op: remove\n  path: /spec/resources/limits/hugepages-2Mi\n- op: replace\n  path: /spec/monitoring/enablePodMonitor\n  value: false\n"}])
' "$repo/kubernetes/apps/self-hosted/turvis/ks.yaml" > "$src/kubernetes/apps/self-hosted/turvis/ks.yaml"
[ "$(yq ea '[select(.kind == "Kustomization")] | length' "$src/kubernetes/apps/self-hosted/turvis/ks.yaml")" = 3 ] \
  || die "expected three Kustomizations from turvis/ks.yaml"
command cp -f "$src/kubernetes/apps/self-hosted/turvis/ks.yaml" "$tmp/ks.main.yaml"
command cp -f "$src/kubernetes/flux/cluster/ks.yaml" "$tmp/cluster-ks.main.yaml"

# Stand-ins for the two HelmReleases: same names, controllers, routes and remediation as the real ones.
write_apps() { # rewrites app/ and keycloak/ from turvis_image, turvis_retries, turvis_replicas, keycloak_route
  # and keycloak_replicas (PR 1's replicas: 0 on the Keycloak controller, or empty)
  mkdir -p "$src/kubernetes/apps/self-hosted/turvis/app" "$src/kubernetes/apps/self-hosted/turvis/keycloak"
  printf 'resources:\n  - ./helmrelease.yaml\n' | tee "$src/kubernetes/apps/self-hosted/turvis/app/kustomization.yaml" \
    > "$src/kubernetes/apps/self-hosted/turvis/keycloak/kustomization.yaml"
  cat > "$src/kubernetes/apps/self-hosted/turvis/app/helmrelease.yaml" <<EOF
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: turvis
spec:
  interval: 1h
  timeout: 5m
  chartRef: {kind: OCIRepository, name: app-template}
  install: {remediation: {retries: -1}}
  upgrade: {cleanupOnFail: true, remediation: {retries: $turvis_retries}}
  values:
    controllers:
      web:
        strategy: Recreate$turvis_replicas
        containers:
          app: {image: {repository: ${turvis_image%:*}, tag: "${turvis_image##*:}"}}
      scheduler:$turvis_replicas
        containers:
          app: {image: {repository: ${turvis_image%:*}, tag: "${turvis_image##*:}"}}
EOF
  cat > "$src/kubernetes/apps/self-hosted/turvis/keycloak/helmrelease.yaml" <<EOF
apiVersion: helm.toolkit.fluxcd.io/v2
kind: HelmRelease
metadata:
  name: turvis-keycloak
spec:
  interval: 1h
  timeout: 15m
  chartRef: {kind: OCIRepository, name: app-template}
  install: {remediation: {retries: -1}}
  upgrade: {cleanupOnFail: true, remediation: {retries: 0}}
  values:
    controllers:
      turvis-keycloak:
        strategy: Recreate$keycloak_replicas
        containers:
          app: {image: {repository: registry.k8s.io/pause, tag: "3.10"}}
    service:
      app: {controller: turvis-keycloak, ports: {http: {port: 8080}}}
    route:
      app:$keycloak_route
        hostnames: ["auth.\${SECRET_DOMAIN_TURVIS}"]
        parentRefs: [{name: external, namespace: kube-system, sectionName: https-turvis}]
        rules:
          - matches: [{path: {type: PathPrefix, value: /realms/turvis/}}]
            backendRefs: [{identifier: app, port: 8080}]
      admin:
        hostnames: ["{{ .Release.Name }}.\${SECRET_DOMAIN}"]
        parentRefs: [{name: internal, namespace: kube-system, sectionName: https}]
        rules:
          - backendRefs: [{identifier: app, port: 8080}]
EOF
}
turvis_image="$one_way_image" turvis_retries=3 turvis_replicas='' keycloak_route='' keycloak_replicas=''
write_apps

publish() { # "merge": the tree becomes the bucket's content, as a merge to main becomes the GitRepository's
  aws --endpoint-url "$s3_host" s3 sync --delete --only-show-errors "$src/" s3://flux-source/
  flux -n flux-system reconcile source bucket flux-system >/dev/null
}

log "namespace, hand-made Secrets (ESO is not installed), the Flux bucket source"
kubectl create namespace self-hosted
for n in flux-system self-hosted; do
  kubectl -n "$n" create secret generic cluster-secrets \
    --from-literal=CLOUDFLARE_S3_ENDPOINT=http://garage.garage.svc.cluster.local:3900 \
    --from-literal=CLOUDFLARE_S3_ENDPOINT_EU=http://garage.garage.svc.cluster.local:3900 \
    --from-literal=SECRET_DOMAIN=example.com --from-literal=SECRET_DOMAIN_TURVIS=turvis.example.com
done
kubectl -n self-hosted create secret generic turvis-cnpg-secret --from-literal=username=postgres \
  --from-literal=password="$(openssl rand -hex 16)" \
  --from-literal=CLOUDFLARE_R2_ACCESS_KEY_ID="$s3_key" --from-literal=CLOUDFLARE_R2_SECRET_ACCESS_KEY="$s3_secret"
kubectl -n self-hosted label secret turvis-cnpg-secret cnpg.io/reload=true
kubectl -n self-hosted create secret generic turvis-keycloak-db --from-literal=username=keycloak \
  --from-literal=password="$(openssl rand -hex 16)"
kubectl -n flux-system create secret generic flux-source-s3 --from-literal=accesskey="$s3_key" \
  --from-literal=secretkey="$s3_secret"
aws --endpoint-url "$s3_host" s3 sync --only-show-errors "$src/" s3://flux-source/
kubectl apply -f - <<'EOF'
apiVersion: source.toolkit.fluxcd.io/v1
kind: Bucket
metadata: {name: flux-system, namespace: flux-system}
spec:
  interval: 1h
  provider: generic
  bucketName: flux-source
  endpoint: garage.garage.svc.cluster.local:3900
  insecure: true
  region: us-east-1
  secretRef: {name: flux-source-s3}
---
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata: {name: flux-system, namespace: flux-system}
spec:
  interval: 1h
  path: ./kubernetes/flux/cluster
  prune: true
  sourceRef: {kind: Bucket, name: flux-system}
EOF

log "first sync: postgres-turvis from initdb, then the stand-in apps"
wait_for 600 "the postgres-turvis Kustomization" kubectl -n self-hosted wait kustomizations.kustomize.toolkit.fluxcd.io/postgres-turvis \
  --for=condition=Ready --timeout=5s
wait_for 600 "the stand-in apps" kubectl -n self-hosted wait helmreleases.helm.toolkit.fluxcd.io/turvis \
  helmreleases.helm.toolkit.fluxcd.io/turvis-keycloak --for=condition=Ready --timeout=5s
kubectl -n self-hosted get clusters.postgresql.cnpg.io,deploy,httproutes.gateway.networking.k8s.io

# --- Flux CLI exit codes (the runbook's claim) -----------------------------------------------------------------------

log "flux CLI exit codes for an object that does not exist (wrong namespace)"
trap - ERR
set +e
flux -n flux-system suspend kustomization turvis; rc_suspend=$?
flux -n flux-system resume kustomization turvis; rc_resume=$?
flux -n flux-system reconcile kustomization turvis; rc_reconcile=$?
set -e
trap 'die "line $LINENO: $BASH_COMMAND"' ERR
echo "wrong -n: suspend exit $rc_suspend, resume exit $rc_resume, reconcile exit $rc_reconcile" | tee -a "$logs/proof.txt"
[ "$rc_suspend" = 0 ] && [ "$rc_resume" = 0 ] && [ "$rc_reconcile" != 0 ] \
  || die "flux exit codes differ from the runbook (suspend/resume 0, reconcile non-zero)"

# --- Data: a Turvis history with a one-way migration -----------------------------------------------------------------

log "data: base backup first, then rows, then the one-way migration"
wait_for 600 "the first base backup" sh -c "kubectl -n self-hosted get backups.postgresql.cnpg.io -o json \
  | jq -e '[.items[] | select(.status.phase == \"completed\")] | length > 0'"
sql -d turvis <<'SQL'
CREATE TABLE schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now(), checksum text);
CREATE TABLE sessions (id text PRIMARY KEY, expires_at timestamptz NOT NULL);
CREATE TABLE notes (id serial PRIMARY KEY, body text NOT NULL);
INSERT INTO schema_migrations (name) VALUES ('0001_init.sql'), ('0002_sessions.sql'), ('0003_notes.sql');
INSERT INTO notes (body) SELECT 'before ' || g FROM generate_series(1, 100) g;
INSERT INTO sessions VALUES ('signed-out-later', now() + interval '8 hours');
SQL
sql -d keycloak -c "CREATE TABLE user_entity (id text PRIMARY KEY); INSERT INTO user_entity VALUES ('a'), ('b'), ('c')"
sleep 3
sql -d turvis <<'SQL'
BEGIN;
INSERT INTO schema_migrations (name) VALUES ('0004_one_way.sql');
CREATE TABLE access_ways (id int PRIMARY KEY);
INSERT INTO notes (body) VALUES ('written by the one-way release');
COMMIT;
DELETE FROM sessions;
SQL
sql -d keycloak -c "INSERT INTO user_entity VALUES ('signed-up-after-target')"
# Close the segment with the migration and wait until it is archived, as five minutes of normal traffic would.
sql -c "SELECT pg_switch_wal()" >/dev/null
wait_for 300 "the migration's WAL in the archive" sh -c "! kubectl -n self-hosted exec $(primary) -c postgres -- \
  ls /var/lib/postgresql/data/pgdata/pg_wal/archive_status/ | grep -q '[.]ready$'"
wait_for 600 "a recovery window on the ObjectStore" sh -c "kubectl -n self-hosted get objectstores.barmancloud.cnpg.io postgres-turvis \
  -o json | jq -e '.status.serverRecoveryWindow[\"postgres-turvis\"].firstRecoverabilityPoint'"

# --- Steps 1 to 3 -----------------------------------------------------------------------------------------------------

run target
target="$(state target)"
run window
# The scratch proof as the runbook says: restore-cnpg.md steps 2 to 5, the prove block, its step 7, in a subshell.
scratch_script="$(block "$runbook" vars)
$overrides
src_ns=\"\$ns\" src=\"\$cluster\" scratch=cnpg-restore-check work=\"\$(mktemp -d)\""
for b in settings namespace keys objectstore cluster follow; do
  scratch_script="$scratch_script
$(block "$scratch_runbook" "$b")" || die "no block $b in restore-cnpg.md"
done
scratch_script="$scratch_script
$(block "$runbook" prove)
$(block "$scratch_runbook" delete)"
run_script scratch-proof '' "$scratch_script"
expect_in scratch-proof 'recovery stopping before commit'
expect_in scratch-proof 'newest migration: 0003_notes.sql, keycloak databases: 1'

# Pasted into an interactive bash, as an operator does: without the vars block's `set +H`, history expansion replaces
# the `!!` of the first stop line with the previous command and the checks after it never run.
INTERACTIVE=1 run suspend
expect_in suspend 'turvis-keycloak: deployed$'
expect_in suspend '[^-]turvis: deployed$|^turvis: deployed$'
run scale-down
expect_in scale-down 'no client connections'

# --- Step 4: PR 1 -----------------------------------------------------------------------------------------------------

log "PR 1: previous image, replicas 0, retries 0, public Keycloak route off (merged, not applied: suspended)"
turvis_image="$previous_image" turvis_retries=0 turvis_replicas='
        replicas: 0' keycloak_route='
        enabled: false' keycloak_replicas='
        replicas: 0'
write_apps
publish

# --- Step 5: PR 2, with a wrong target ------------------------------------------------------------------------------

recovery_patch() { # recovery_patch RECOVERYTARGET_YAML (indented 14): the runbook's recovery patch
  cat <<EOF
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: not-used
spec:
  bootstrap:
    recovery:
      database: turvis
      owner: turvis
      recoveryTarget:
$1
EOF
}
set_recovery() { # set_recovery RECOVERYTARGET_YAML: PR 2 (component restore, recovery patch, cluster-apps patch)
  RECOVERY="$(recovery_patch "$1")" yq -i '
    (select(.metadata.name == "postgres-turvis") | .spec.components) = ["../../../../components/cnpg/restore"]
    | (select(.metadata.name == "postgres-turvis") | .spec.patches[] | select(.patch | test("initdb:|recovery:")) | .patch)
      = strenv(RECOVERY)' "$src/kubernetes/apps/self-hosted/turvis/ks.yaml"
  command cp -f "$tmp/cluster-ks.main.yaml" "$src/kubernetes/flux/cluster/ks.yaml"
  yq -i '.spec.patches += [{"target": {"group": "kustomize.toolkit.fluxcd.io", "kind": "Kustomization",
      "name": "postgres-turvis", "namespace": "self-hosted"},
    "patch": "- op: add\n  path: /spec/postBuild/substituteFrom/-\n  value:\n    kind: ConfigMap\n    name: postgres-turvis-recovery\n"}]' \
    "$src/kubernetes/flux/cluster/ks.yaml"
}

run configmap
# Injected fault: the operator writes a local time as UTC. One hour later is after the deletion, past the WAL.
wrong="$(date -u -d "$target + 1 hour" +%Y-%m-%dT%H:%M:%SZ)"
log "injected fault: the ConfigMap gets $wrong instead of the proven $target"
kubectl -n self-hosted create configmap postgres-turvis-recovery --from-literal=ROLLBACK_TARGET_TIME="\"$wrong\"" \
  --dry-run=client -o yaml | kubectl apply -f -
set_recovery "        targetTime: \$\${ROLLBACK_TARGET_TIME:=missing}"
publish
# verify-pr2 catches it; the rehearsal goes on on purpose, to exercise section 7.
run verify-pr2 '^!! the rendered targetTime is not'

# --- Step 6: fresh backup, WAL, delete, a recovery that fails --------------------------------------------------------

run fresh-backup
first_backup="$(state backup)"
run wal
expect_in wal 'is in the archive'
run counts-before
run delete
run recover '^!! the recovery Job failed'
expect_in recover 'recovery ended before configured recovery target was reached'

# --- Section 7: back to the fresh backup and the original timeline --------------------------------------------------

run suspend-db
run failed-delete
run failed-configmap
set_recovery "        backupID: \$\${ROLLBACK_BACKUP_ID:=missing}
        targetTLI: \$\${ROLLBACK_TARGET_TLI:=missing}"
publish
run verify-pr2
run recover
expect_in recover 'archive recovery complete'
grep -q 'recovery ended before' "$logs/recover.log" && die "section 7 recovery did not reach the end of the timeline"
run compare-counts
expect_in compare-counts 'turvis: counts match'
expect_in compare-counts 'keycloak: counts match'
[ "$(sql -d turvis -c 'SELECT max(name) FROM schema_migrations')" = 0004_one_way.sql ] || die "section 7 did not bring back 0004"

# --- The rollback again, with the proven target -----------------------------------------------------------------------

log "retry: the proven target, a new fresh backup"
run suspend-db
run configmap
set_recovery "        targetTime: \$\${ROLLBACK_TARGET_TIME:=missing}"
publish
run verify-pr2
run fresh-backup
[ "$(state backup)" != "$first_backup" ] || die "the second fresh backup has the first one's name"
run wal
expect_in wal 'is in the archive'
run counts-before
run delete
run recover
expect_in recover 'recovery stopping before commit'
run check-recovery
expect_in check-recovery 'newest migration: 0003_notes.sql, keycloak databases: 1'

# --- Step 8: PR 3 ------------------------------------------------------------------------------------------------------

log "PR 3: cnpg/backup and initdb back, cluster-apps patch gone"
command cp -f "$tmp/ks.main.yaml" "$src/kubernetes/apps/self-hosted/turvis/ks.yaml"
command cp -f "$tmp/cluster-ks.main.yaml" "$src/kubernetes/flux/cluster/ks.yaml"
publish
run verify-pr3
kubectl -n self-hosted get configmap postgres-turvis-recovery >/dev/null 2>&1 && die "the ConfigMap is still there"

# --- Step 9: resume ----------------------------------------------------------------------------------------------------

# A public route left on the external gateway (here a stale one, not Helm's): Keycloak must stay at 0.
kubectl -n self-hosted apply -f - <<'EOF'
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: turvis-keycloak-stale
  labels: {helm.toolkit.fluxcd.io/name: turvis-keycloak}
spec:
  parentRefs: [{name: external, namespace: kube-system, sectionName: https-turvis}]
  hostnames: ["auth.turvis.example.com"]
  rules: [{backendRefs: [{name: turvis-keycloak, port: 8080}]}]
EOF
run resume-keycloak '^!! (public route still there: turvis-keycloak-stale|turvis-keycloak stays at 0)'
expect_in resume-keycloak 'turvis-keycloak stays at 0'
expect_in resume-keycloak '^turvis-keycloak replicas=0$'
[ "$(kubectl -n self-hosted get deploy turvis-keycloak -o jsonpath='{.spec.replicas}')" = 0 ] \
  || die "Keycloak started with a public route left"
kubectl -n self-hosted delete httproute turvis-keycloak-stale
run resume-keycloak
expect_in resume-keycloak '^turvis-keycloak replicas=1$'
[ -n "$(kubectl -n self-hosted get httproutes.gateway.networking.k8s.io -l helm.toolkit.fluxcd.io/name=turvis-keycloak -o name)" ] \
  || die "no Keycloak route at all: the label selector in resume-keycloak finds nothing"
run sessions
[ "$(sql -d turvis -c 'SELECT count(*) FROM sessions')" = 0 ] || die "Turvis sessions left"
run resume-turvis
expect_in resume-turvis 'turvis-web replicas=0'
expect_in resume-turvis 'turvis-scheduler replicas=0'
grep -q "$one_way_image" "$logs/resume-turvis.log" && die "a one-way image is left after PR 1"
expect_in resume-turvis "app $previous_image"
run start-turvis

# --- Step 10: PR 4 -------------------------------------------------------------------------------------------------------

log "PR 4: public route back, retries 3, replicas from the chart"
turvis_retries=3 turvis_replicas='' keycloak_route='' keycloak_replicas=''
write_apps
publish
flux -n flux-system reconcile kustomization cluster-apps
flux -n self-hosted reconcile kustomization turvis-keycloak
flux -n self-hosted reconcile kustomization turvis
flux -n self-hosted reconcile helmrelease turvis-keycloak
flux -n self-hosted reconcile helmrelease turvis
kubectl -n self-hosted get httproutes.gateway.networking.k8s.io -l helm.toolkit.fluxcd.io/name=turvis-keycloak -o json \
  | jq -e '[.items[] | select(any(.spec.parentRefs[]; .name == "external"))] | length == 1' >/dev/null \
  || die "the public route did not come back"

log "result"
kubectl -n self-hosted get clusters.postgresql.cnpg.io,deploy
echo "timeline now: $(kubectl -n self-hosted get clusters.postgresql.cnpg.io postgres-turvis -o jsonpath='{.status.timelineID}')"
echo "turvis migrations: $(sql -d turvis -c "SELECT string_agg(name, ' ' ORDER BY name) FROM schema_migrations")"
echo "turvis notes: $(sql -d turvis -c 'SELECT count(*) FROM notes'), access_ways: $(sql -d turvis -c "SELECT count(*) FROM pg_tables WHERE tablename = 'access_ways'")"
echo "keycloak users: $(sql -d keycloak -c "SELECT string_agg(id, ' ' ORDER BY id) FROM user_entity")"
[ "$(sql -d turvis -c 'SELECT count(*) FROM notes')" = 100 ] || die "notes after the rollback are not the 100 from before the target"
[ "$(sql -d keycloak -c 'SELECT count(*) FROM user_entity')" = 3 ] || die "keycloak users are not the three from before the target"
echo "REHEARSAL PASSED"
