#!/usr/bin/env bash
# Rehearse docs/runbooks/turvis-cnpg-rollback.md end to end in a throwaway kind cluster. It never reads or changes the
# live cluster: it makes its own kubeconfig and pins every cluster client to it.
#
# What runs: CNPG and the Barman Cloud plugin at the repo's versions, Flux 2.10.2 reading a Bucket (a scratch Garage)
# instead of Git, the real postgres-turvis Kustomization (from turvis/ks.yaml) and db/ folder, and two app-template
# stand-ins for the turvis and turvis-keycloak HelmReleases. The runbook's `rehearse=<name>` blocks run as written,
# after its `vars` block (the suspend block pasted into an interactive bash); the Git steps (PR 1 to 4) are edits of
# the local tree, uploaded to the bucket. The start is always backup + initdb, even when the PR under test carries
# PR 2's recovery patch. A hand-made public route (no Helm label) checks that resume-keycloak keeps Keycloak at 0;
# Keycloak access changed after the target checks that access-check finds what the restore brought back.
#
# The run: prove the target with the scratch restore (restore-cnpg.md), stop the apps, PR 1, PR 2 with an injected
# wrong target, fresh backup, WAL check, access export, delete, a recovery that fails, section 7 back to the fresh
# backup and the original timeline, a second rollback with the right target, PR 3, resume with the access check,
# PR 4. Each step checks its result, and every block must exit 0 within BLOCK_TIMEOUT.
#
# Needs docker, kind, kubectl, helm, flux, jq, yq (v4), aws (CLI) and openssl. KEEP=1 keeps the kind cluster.
# kubectl, flux and helm run through wrappers pinned to the kind kubeconfig (--kubeconfig, past any mise shim), and
# the run stops before its first change unless the context is the kind cluster it created. A kind cluster of the
# same name that already exists is never used or deleted. Helpers: scripts/lib/cnpg-rehearsal.sh; stub tests:
# scripts/tests/test_cnpg_rehearsal.py.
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
kubeconfig="$tmp/kubeconfig" # made by kind create; kubectl, flux and helm are pinned to it (pin_clients)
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

# shellcheck source=lib/cnpg-rehearsal.sh
. "$repo/scripts/lib/cnpg-rehearsal.sh"
trap 'die "line $LINENO: $BASH_COMMAND"' ERR
kind_owned='' # set once this run creates the kind cluster: cleanup deletes only a cluster it made
cleanup() {
  if [ -z "$kind_owned" ]; then
    rm -rf "$tmp"
  elif [ "${KEEP:-}" = 1 ]; then
    echo "kept kind cluster $kind_name (KUBECONFIG=$kubeconfig)"
  else
    kind delete cluster --name "$kind_name" --kubeconfig "$kubeconfig" >/dev/null 2>&1 || true
    rm -rf "$tmp"
  fi
}
trap cleanup EXIT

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
# Every cluster client goes through a wrapper with --kubeconfig: a mise shim would otherwise point it at the live
# cluster, whatever KUBECONFIG says here.
pin_clients "$tmp/bin" "$kubeconfig"
existing="$(kind get clusters 2>/dev/null)" || die "kind get clusters failed (is Docker running?)"
if printf '%s\n' "$existing" | grep -qxF "$kind_name"; then
  die "a kind cluster named $kind_name already exists: it is not this run's, so it stays; delete it or set KIND_NAME"
fi
kind_owned=1 # from here on the cluster (or what a failed create left) is this run's
kind create cluster --name "$kind_name" --config "$tmp/kind.yaml" --kubeconfig "$kubeconfig" --wait 3m
assert_kind_context "$kind_name" "$tmp/bin"
[ -z "${PREFLIGHT_ONLY:-}" ] || { echo "preflight ok"; exit 0; } # the stub tests stop here (test_cnpg_rehearsal.py)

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

# cluster-apps as in kubernetes/flux/cluster/ks.yaml, with its substituteFrom patch only and the bucket as source; the
# three Turvis Kustomizations from turvis/ks.yaml, with postgres-turvis on backup + initdb even when this runs on PR 2
# or a section 7 PR (initial_cluster_ks and initial_ks in the lib).
initial_cluster_ks "$repo/kubernetes/flux/cluster/ks.yaml" "$src/kubernetes/flux/cluster/ks.yaml"
initial_ks "$repo/kubernetes/apps/self-hosted/turvis/ks.yaml" "$src/kubernetes/apps/self-hosted/turvis/ks.yaml"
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
if [ "$rc_suspend" != 0 ] || [ "$rc_resume" != 0 ] || [ "$rc_reconcile" = 0 ]; then
  die "flux exit codes differ from the runbook (suspend/resume 0, reconcile non-zero)"
fi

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
# The Keycloak tables (and columns) the runbook's access export reads, a small subset of Keycloak's schema.
sql -d keycloak <<'SQL'
CREATE TABLE user_entity (id text PRIMARY KEY, username text, enabled boolean NOT NULL DEFAULT true, realm_id text DEFAULT 'turvis');
CREATE TABLE credential (id text PRIMARY KEY, user_id text NOT NULL, type text, created_date bigint, secret_data text);
CREATE TABLE user_role_mapping (role_id text, user_id text, PRIMARY KEY (role_id, user_id));
CREATE TABLE user_group_membership (group_id text, user_id text, PRIMARY KEY (group_id, user_id));
CREATE TABLE client (id text PRIMARY KEY, client_id text, enabled boolean, secret text);
INSERT INTO user_entity (id, username) VALUES ('a', 'user-a'), ('b', 'user-b'), ('c', 'user-c');
INSERT INTO credential VALUES ('cred-a1', 'a', 'password', (extract(epoch FROM now()) * 1000)::bigint, 'old-hash');
INSERT INTO user_role_mapping VALUES ('role-admin', 'b');
INSERT INTO client VALUES ('client-web', 'turvis-web', true, 'secret-1');
SQL
sleep 3
sql -d turvis <<'SQL'
BEGIN;
INSERT INTO schema_migrations (name) VALUES ('0004_one_way.sql');
CREATE TABLE access_ways (id int PRIMARY KEY);
INSERT INTO notes (body) VALUES ('written by the one-way release');
COMMIT;
DELETE FROM sessions;
SQL
# Access changes after the target, which the rollback undoes and step 9 must find: a sign-up, a disabled account, a
# password change, a removed admin role, a rotated client secret.
sql -d keycloak <<'SQL'
INSERT INTO user_entity (id, username) VALUES ('signed-up-after-target', 'user-new');
UPDATE user_entity SET enabled = false WHERE id = 'b';
DELETE FROM credential WHERE id = 'cred-a1';
INSERT INTO credential VALUES ('cred-a2', 'a', 'password', (extract(epoch FROM now()) * 1000)::bigint, 'new-hash');
DELETE FROM user_role_mapping WHERE role_id = 'role-admin' AND user_id = 'b';
UPDATE client SET secret = 'secret-2' WHERE id = 'client-web';
SQL
# Close the segment with the migration and wait until it is archived, as five minutes of normal traffic would.
sql -c "SELECT pg_switch_wal()" >/dev/null
# shellcheck disable=SC2016 # expanded by the inner bash
wait_for 300 "the migration's WAL in the archive" bash -c 'out="$(kubectl -n self-hosted exec "$1" -c postgres -- \
  ls /var/lib/postgresql/data/pgdata/pg_wal/archive_status/)" && ! grep -q "[.]ready$" <<< "$out"' _ "$(primary)"
wait_for 600 "a recovery window on the ObjectStore" sh -c "kubectl -n self-hosted get objectstores.barmancloud.cnpg.io postgres-turvis \
  -o json | jq -e '.status.serverRecoveryWindow[\"postgres-turvis\"].firstRecoverabilityPoint'"

# --- Steps 1 to 3 -----------------------------------------------------------------------------------------------------

# first_bad is set once, for the target block, as an operator does after the vars block; every later block (a new
# shell each) gets it back from the state file.
overrides="first_bad='0004_one_way.sql'" run target
[ "$(state first_bad)" = 0004_one_way.sql ] || die "the target block did not save first_bad in the state file"
target="$(state target)"
run window
# The scratch proof as the runbook says: restore-cnpg.md steps 2 to 5, the prove block, its step 7, in a subshell.
scratch_script="$(block "$runbook" vars)
src_ns=\"\$ns\" src=\"\$cluster\" scratch=cnpg-restore-check target_backup='' work=\"\$(mktemp -d)\""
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
run access-export
expect_in access-export 'access records of keycloak saved'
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
run access-export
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

# A route to Keycloak on the public gateway that Helm does not manage (no Helm label, another name): Keycloak must stay
# at 0 until it is gone.
kubectl -n self-hosted apply -f - <<'EOF'
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: keycloak-by-hand
spec:
  parentRefs: [{name: external, namespace: kube-system, sectionName: https-turvis}]
  hostnames: ["auth.turvis.example.com"]
  rules: [{backendRefs: [{name: turvis-keycloak, port: 8080}]}]
EOF
run resume-keycloak '^!! (a route to Keycloak on a public gateway: self-hosted/keycloak-by-hand|turvis-keycloak stays at 0)'
expect_in resume-keycloak 'turvis-keycloak stays at 0'
expect_in resume-keycloak '^turvis-keycloak replicas=0$'
[ "$(kubectl -n self-hosted get deploy turvis-keycloak -o jsonpath='{.spec.replicas}')" = 0 ] \
  || die "Keycloak started with a public route left"
kubectl -n self-hosted delete httproute keycloak-by-hand
run resume-keycloak
expect_in resume-keycloak '^turvis-keycloak replicas=1$'
[ "$(kubectl -n self-hosted get deploy turvis-keycloak -o jsonpath='{.status.readyReplicas}')" = 1 ] || die "Keycloak is not ready"
[ -n "$(kubectl -n self-hosted get httproutes.gateway.networking.k8s.io -l helm.toolkit.fluxcd.io/name=turvis-keycloak -o name)" ] \
  || die "no Keycloak route at all: the admin route should be there"

# Access: the restored keycloak database has the five changes after the target undone; access-check must name the
# four that bring back removed access, and the sign-up that is lost.
run access-check '^!! (user user-b .* is enabled again|credential cred-a1 .* is back|role role-admin of user b .* is back|client turvis-web .* changed|[0-9]+ access record)'
for want in 'user user-b' 'credential cred-a1' 'role role-admin of user b' 'client turvis-web' '^lost: user user-new'; do
  expect_in access-check "$want"
done
log "the operator's fixes on the admin console, as SQL: disable b, reset a's password, remove the role, set the secret"
sql -d keycloak <<'SQL'
UPDATE user_entity SET enabled = false WHERE id = 'b';
DELETE FROM credential WHERE id = 'cred-a1';
INSERT INTO credential VALUES ('cred-a3', 'a', 'password', (extract(epoch FROM now()) * 1000)::bigint, 'reset-hash');
DELETE FROM user_role_mapping WHERE role_id = 'role-admin' AND user_id = 'b';
UPDATE client SET secret = 'secret-2' WHERE id = 'client-web';
SQL
run access-check
expect_in access-check 'no access removed after the target is back'
run sessions
[ "$(sql -d turvis -c 'SELECT count(*) FROM sessions')" = 0 ] || die "Turvis sessions left"
run resume-turvis
expect_in resume-turvis 'turvis-web replicas=0'
expect_in resume-turvis 'turvis-scheduler replicas=0'
grep -q "$one_way_image" "$logs/resume-turvis.log" && die "a one-way image is left after PR 1"
expect_in resume-turvis "app $previous_image"
run start-turvis
for d in turvis-web turvis-scheduler; do
  [ "$(kubectl -n self-hosted get deploy "$d" -o jsonpath='{.status.readyReplicas}')" = 1 ] || die "$d is not ready after start-turvis"
done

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
