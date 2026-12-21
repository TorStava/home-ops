# Music Assistant namespace migration

PR #1053 stages the privileged namespace and a suspended Flux Kustomization.
The new HelmRelease, LoadBalancer, HTTPRoute and backup sources stay dormant.
The old claim, VolSync objects and their ExternalSecrets carry
`kustomize.toolkit.fluxcd.io/prune: disabled` for rollback.

The Home Ops lead owns the window. Prepare a separate PR that removes the
old Music Assistant directory and its entry in the `self-hosted`
kustomization, and removes `spec.suspend: true` from the new child
Kustomization. The replacement also requires the `music-assistant-cutover`
ConfigMap, which the operator creates only after shutdown, restore and IP
release. Leave baseline enforcement of `self-hosted` for a later change.

## Rehearsal evidence

On Thu 3 Dec 2026 the latest listed local snapshot restored and bound to a
new 5 GiB claim in 18 seconds. Read-only verification finished at 25 seconds
and passed on two SQLite databases and two JSON files. The verification ran
as UID/GID 1000. The database owner was UID 1000, group 568, with mode 0664.
The default unprivileged mover failed to preserve ownership. The successful
rehearsal used the standard `volsync.backube/privileged-movers: "true"`
namespace annotation, inherited from the common component in the target.

The throwaway namespace contained a local ExternalSecret and generated
Secret, a snapshot-list Pod, a ReplicationDestination and its mover Job,
temporary/cache claims and VolumeSnapshot, the restored claim, and a
read-only SQLite verification Pod. Namespace deletion removed the resources.
The final check found zero associated PVs and VolumeSnapshotContents.

A separate teardown exercise used a zero-replica Helm test release and a
ClusterIP Service in a disposable namespace. With the activation ConfigMap
absent, Helm uninstalled the release after the suspended Kustomization was
deleted. The claim, paused VolSync sources, restore destination and
ExternalSecrets survived the uninstall. Namespace deletion cleaned up the
test resources.

## Before the window

Run the command blocks in one Bash session from the cluster checkout with
its kubeconfig. Stop at any failed check. Target ten minutes total, with a
five-minute go/no-go from stopping the old workload for backup, restore and
verification. The rehearsal measured only restore and verification, so the
full outage budget is an estimate. Keep the original claim until the lead
explicitly approves its retirement.

```bash
set -euo pipefail
export KUBECONFIG="$PWD/kubeconfig"
app=music-assistant
old=self-hosted
new=music-assistant
dest=replicationdestination/$app-dst
source=replicationsource/$app-local
selector=app.kubernetes.io/instance=$app
active_phases=status.phase!=Succeeded,status.phase!=Failed
flux reconcile kustomization cluster-apps -n flux-system --with-source
flux reconcile kustomization "$app" -n "$old"

kubectl get ns "$new" -o json | jq -e '
  .metadata as $m
  | all(["enforce", "warn", "audit"][]; $m.labels["pod-security.kubernetes.io/" + .] == "privileged")
    and $m.annotations["volsync.backube/privileged-movers"] == "true"
'
test "$(kubectl -n "$new" get kustomization "$app" -o jsonpath='{.spec.suspend}')" = true
gate=$(kubectl -n "$new" get cm music-assistant-cutover --ignore-not-found -o name)
test -z "$gate"
staged=$(kubectl -n "$new" get hr,svc,httproute,replicationsource,pvc -o name)
test -z "$staged"
# Flux's IfNotPresent policy preserves the existing destination spec.
kubectl -n "$old" annotate "$dest" kustomize.toolkit.fluxcd.io/prune=disabled --overwrite
kubectl -n "$old" get pvc,replicationsource,replicationdestination,externalsecret -o json |
  jq -e --arg app "$app" '
    [.items[] | select(.metadata.name == $app or (.metadata.name | startswith($app + "-")))
     | select(.kind != "PersistentVolumeClaim" or .metadata.name == $app)]
    | length == 6 and all(.[]; .metadata.annotations["kustomize.toolkit.fluxcd.io/prune"] == "disabled")
  '
lb=$(kubectl -n "$old" get svc "$app" -o json |
  jq -er '.metadata.annotations["lbipam.cilium.io/ips"] | select(length > 0)')
test "$lb" = "$(kubectl -n "$old" get svc "$app" -o jsonpath='{.status.loadBalancer.ingress[0].ip}')"

for repo in local remote; do
  eso=$app-volsync-$repo
  kubectl -n "$old" get externalsecret "$eso" -o json |
    jq --arg ns "$new" '{apiVersion,kind,metadata:{name:.metadata.name,namespace:$ns},spec}' |
    kubectl apply -f -
  kubectl -n "$new" wait "externalsecret/$eso" --for=condition=Ready --timeout=120s
done
```

## Stop the app and take the final backup

```bash
flux suspend kustomization "$app" -n "$old"
flux suspend helmrelease "$app" -n "$old"
kubectl -n "$old" scale deployment "$app" --replicas=0
start=$SECONDS
kubectl -n "$old" wait --for=delete pod -l "$selector" --field-selector="$active_phases" --timeout=60s
old_pods=$(kubectl -n "$old" get pod -l "$selector" --field-selector="$active_phases" -o name)
test -z "$old_pods"
stamp=$(date -u +%Y-%m-%dT%H:%M:%SZ)
trigger=namespace-move-$(date -u +%s)
kubectl -n "$old" patch "$source" --type=merge -p "{\"spec\":{\"trigger\":{\"manual\":\"$trigger\"}}}"
kubectl -n "$old" wait "$source" --for=jsonpath='{.status.lastManualSync}'="$trigger" --timeout=120s

for repo in local remote; do
  writer=replicationsource/$app-$repo
  kubectl -n "$old" patch "$writer" --type=merge -p '{"spec":{"paused":true}}'
  kubectl -n "$old" wait "$writer" --for=condition=Synchronizing=false --timeout=60s
  test "$(kubectl -n "$old" get "$writer" -o jsonpath='{.spec.paused}')" = true
done
```

## Restore and verify

List the local repository through the destination ExternalSecret. Keep its
output local. The timestamp check rejects snapshots taken before shutdown
and the restore output must identify the same snapshot.

```bash
kubectl -n "$new" run snapshot-list --restart=Never \
  --image=quay.io/backube/volsync:0.17.0 \
  --overrides='{"spec":{"containers":[{"name":"snapshot-list","image":"quay.io/backube/volsync:0.17.0","command":["restic","--no-lock","snapshots","--json"],"envFrom":[{"secretRef":{"name":"music-assistant-volsync-local-secret"}}]}]}}'
kubectl -n "$new" wait pod/snapshot-list --for=jsonpath='{.status.phase}'=Succeeded --timeout=45s
snapshot=$(kubectl -n "$new" logs snapshot-list | jq -ce --arg stamp "$stamp" '
  max_by(.time) | select((.time[:19] >= $stamp[:19]) and (.id != null))
')
snapshot_id=$(jq -r .id <<< "$snapshot")
cutoff=$(jq -r .time <<< "$snapshot")

kubectl -n "$old" get "$dest" -o json |
  jq --arg ns "$new" --arg cutoff "$cutoff" --arg trigger "$trigger" '
    {apiVersion,kind,metadata:{name:.metadata.name,namespace:$ns},spec}
    | .spec.trigger.manual=$trigger | .spec.restic.restoreAsOf=$cutoff
  ' | kubectl apply -f -
kubectl -n "$old" get pvc "$app" -o json |
  jq --arg ns "$new" --arg app "$app" '
    {apiVersion,kind,metadata:{name:.metadata.name,namespace:$ns},
     spec:{accessModes:.spec.accessModes,storageClassName:.spec.storageClassName,
           dataSourceRef:{apiGroup:"volsync.backube",kind:"ReplicationDestination",name:($app+"-dst")},
           resources:{requests:{storage:"5Gi"}}}}
  ' | kubectl apply -f -
mover=job/volsync-dst-music-assistant-dst
kubectl -n "$new" wait "$mover" --for=create --timeout=30s
log=$(mktemp)
kubectl -n "$new" logs -f "$mover" --pod-running-timeout=30s > "$log"
rg -q "Selected restic snapshot with id: ${snapshot_id:0:8}" "$log"
rm -f "$log"
kubectl -n "$new" wait "$dest" --for=jsonpath='{.status.lastManualSync}'="$trigger" --timeout=60s
kubectl -n "$new" wait pvc/"$app" --for=jsonpath='{.status.phase}'=Bound --timeout=45s
image=$(kubectl -n "$new" get "$dest" -o jsonpath='{.status.latestImage.name}')
kubectl -n "$new" wait "volumesnapshot/$image" --for=jsonpath='{.status.readyToUse}'=true --timeout=20s

kubectl -n "$new" apply -f - <<'YAML'
apiVersion: v1
kind: Pod
metadata:
  name: verify-restore
spec:
  restartPolicy: Never
  securityContext:
    runAsUser: 1000
    runAsGroup: 1000
  containers:
    - name: sqlite
      image: python:3.13-alpine
      command:
        - python
        - -c
        - |
          import json, pathlib, shutil, sqlite3, tempfile
          root = pathlib.Path("/data")
          dbs = sorted(path for pattern in ("*.db", "*.sqlite", "*.sqlite3") for path in root.glob(pattern))
          configs = sorted(root.glob("*.json"))
          assert dbs and configs
          for db in dbs:
              assert db.stat().st_size > 0 and db.stat().st_uid == 1000
              with tempfile.TemporaryDirectory() as directory:
                  clone = pathlib.Path(directory) / db.name
                  shutil.copyfile(db, clone)
                  for suffix in ("-wal", "-shm"):
                      sidecar = db.with_name(db.name + suffix)
                      if sidecar.exists():
                          shutil.copyfile(sidecar, clone.with_name(clone.name + suffix))
                  with sqlite3.connect(clone) as conn:
                      assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
          for config in configs:
              assert config.stat().st_size > 0
              json.loads(config.read_bytes())
          print(f"Verified {len(dbs)} SQLite databases and {len(configs)} JSON files")
      volumeMounts:
        - name: restored
          mountPath: /data
          readOnly: true
  volumes:
    - name: restored
      persistentVolumeClaim:
        claimName: music-assistant
        readOnly: true
YAML
kubectl -n "$new" wait pod/verify-restore --for=jsonpath='{.status.phase}'=Succeeded --timeout=45s
kubectl -n "$new" logs verify-restore
kubectl -n "$new" delete pod snapshot-list verify-restore
test "$((SECONDS - start))" -lt 300
```

## Release the old address and enable the replacement

Within the window, delete the old route and Service while their reconcilers
are suspended. The lead merges the separate window PR at this point. Wait
for the old Kustomization to be removed. A suspended Kustomization skips
pruning and a suspended HelmRelease skips uninstall, so explicitly uninstall
the Helm release before deleting the HelmRelease object. The PVC and VolSync
objects belong to the old Kustomization inventory, outside the Helm release.
Verify that they remain before publishing the address to the new Kustomization. Keep the address in the
cluster and out of Git and PR text.

```bash
kubectl -n "$old" delete httproute/"$app" svc/"$app" --timeout=45s
# Lead merges the second PR here.
flux reconcile kustomization cluster-apps -n flux-system --with-source --timeout=90s
kubectl -n "$old" wait --for=delete kustomization/"$app" --timeout=90s
gate=$(kubectl -n "$new" get cm music-assistant-cutover --ignore-not-found -o name)
test -z "$gate"
old_release=$(kubectl -n "$old" get helmrelease "$app" -o json)
test "$(jq -er '.spec.suspend' <<< "$old_release")" = true
release=$(jq -er '.status.history[] | select(.status == "deployed") | .name' <<< "$old_release")
storage=$(jq -er '.status.storageNamespace | select(length > 0)' <<< "$old_release")
helm uninstall "$release" -n "$storage" --wait --timeout=60s
kubectl -n "$old" delete helmrelease/"$app" ciliumnetworkpolicy/"$app-allow" --timeout=45s
old_pods=$(kubectl -n "$old" get pod -l "$selector" --field-selector="$active_phases" -o name)
test -z "$old_pods"
old_objects=$(kubectl -n "$old" get deployment/"$app" svc/"$app" httproute/"$app" --ignore-not-found -o name)
test -z "$old_objects"
claim_phase=$(kubectl -n "$old" get pvc "$app" -o jsonpath='{.status.phase}')
test "$claim_phase" = Bound
kubectl -n "$old" get "$dest" "replicationsource/$app-local" "replicationsource/$app-remote" \
  "externalsecret/$app-volsync-local" "externalsecret/$app-volsync-remote" -o name
for repo in local remote; do
  paused=$(kubectl -n "$old" get replicationsource/"$app-$repo" -o jsonpath='{.spec.paused}')
  test "$paused" = true
done
kubectl get svc -A -o json | jq -e --arg ip "$lb" '
  all(.items[]; all(.status.loadBalancer.ingress[]?; .ip != $ip))
'
test "$((SECONDS - start))" -lt 300
kubectl -n "$new" create configmap music-assistant-cutover --from-literal=MUSIC_ASSISTANT_LB_IP="$lb"
flux reconcile kustomization "$app" -n "$new" --timeout=90s
flux reconcile helmrelease "$app" -n "$new" --timeout=90s
kubectl -n "$new" rollout status deployment/"$app" --timeout=60s
test "$lb" = "$(kubectl -n "$new" get svc "$app" -o jsonpath='{.status.loadBalancer.ingress[0].ip}')"
kubectl -n "$new" get httproute "$app" -o json | jq -e '
  any(.status.parents[]; .parentRef.name == "internal"
    and any(.conditions[]; .type == "Accepted" and .status == "True")
    and any(.conditions[]; .type == "ResolvedRefs" and .status == "True"))
'
```

Confirm the unchanged DNS name, Homepage link, playback and device discovery.
Check that the new backup sources are scheduled and the original ones remain
paused.

## Rollback

The simple rollback deadline is five minutes after scaling down, or
immediately before publishing the ConfigMap, whichever comes first. If a
pre-activation check fails, keep the gate absent. If the second PR has
merged, revert it and reconcile `cluster-apps` before resuming the old app.

```bash
flux resume kustomization "$app" -n "$old"
flux reconcile kustomization "$app" -n "$old"
flux resume helmrelease "$app" -n "$old"
flux reconcile helmrelease "$app" -n "$old" --force
# Scaling changed live state without changing Helm values.
kubectl -n "$old" scale deployment "$app" --replicas=1
kubectl -n "$old" rollout status deployment/"$app" --timeout=90s
for repo in local remote; do
  kubectl -n "$old" patch replicationsource/"$app-$repo" --type=merge \
    -p '{"spec":{"paused":false,"trigger":{"manual":null}}}'
done
```

After publishing the gate, assume the new instance may write immediately.
Quiesce the new instance and preserve its newer data with a verified backup
and reverse restore if needed. Before restarting the old app, remove the
destination Service and route, confirm its Pods have exited and its IP is
free, pause its backup writers, and revert the second PR. Keep both claims
until the lead verifies recovery.

## Internal gateway

The internal HTTPS route sends UI and WebSocket traffic to the
`music-assistant-proxy` ClusterIP Service. The proxy runs on the pod network
and forwards to the `music-assistant` Service on TCP 8095. Cilium allows
gateway ingress to the proxy on TCP 8080. The server still runs on the host
network for LAN discovery, and players use its existing LoadBalancer address
and stream port. See [ADR 0010](adr/0010-music-assistant-gateway.md).

The proxy runs one nginx worker within its 64 MiB memory limit. Access
logging is disabled and error logging is restricted to critical errors to
keep request URLs containing preview tokens or OAuth callback parameters
out of the usual request and upstream error logs forwarded to Loki.

After Flux reconciles both HelmReleases, check that the HTTPRoute reports
`Accepted=True` and `ResolvedRefs=True` for the internal gateway:

```bash
kubectl -n music-assistant get httproute music-assistant -o json | jq -e '
  any(.status.parents[]?; .parentRef.name == "internal"
    and any(.conditions[]; .type == "Accepted" and .status == "True")
    and any(.conditions[]; .type == "ResolvedRefs" and .status == "True"))
'
```

The HelmReleases reconcile independently, so Cilium may evaluate the route
before the proxy Service exists. If `ResolvedRefs` stays `False` after the
Service exists, refresh the route by changing an annotation, then repeat
the status check:

```bash
kubectl -n music-assistant annotate httproute music-assistant \
  "reconcile-at=$(date -u +%Y-%m-%dT%H:%M:%SZ)" --overwrite
```

Request the route from the LAN through the internal gateway and verify
HTTP 200. Confirm the `music-assistant` endpoint in Gatus's `internal`
group is green after its next five-minute check. Open the UI and confirm
that its WebSocket connects. Verify the LoadBalancer still has its assigned
address, an existing player appears, and playback starts.
