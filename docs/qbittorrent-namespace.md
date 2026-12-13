# qBittorrent namespace migration investigation

**HOLD.** The Home Ops lead owns the window. The original qBittorrent
configuration and fast-resume state need a final offline backup and a verified
restore before a replacement can write. This investigation changes only
documentation. Follow Music Assistant [#1053] and [#1085] for staging and
activation. Baseline enforcement for `downloads` belongs to a later PR.

[#1053]: https://github.com/TorStava/home-ops/pull/1053
[#1085]: https://github.com/TorStava/home-ops/pull/1085

## Findings

| Area | Evidence |
| --- | --- |
| Workload | One ready Deployment replica. Gluetun runs as a native sidecar with `NET_ADMIN` and `devic.es/tun` for `/dev/net/tun`. Preserve the server-list updater, VPN startup probe, SOCKS5 sidecar, shared Gluetun files, VueTorrent sync and normal app probes. |
| Config | The live `qbittorrent` PVC is bound, 2 GiB requested by Git, ReadWriteOnce, `openebs-zfs-128k`, mounted at `/config`. PVCs and the VolSync destination are namespaced. Keep the mount, ConfigMap subpath, UID 568 and GID 1234. |
| Media | Inline NFS uses `${NAS_PATH}/data` mounted at `/mnt/data`. Sonarr, Sonarr 4K, Radarr, Radarr 4K and Lidarr mount the same export at the same path. Keep the export and path so imports and hardlinks keep working. |
| Backups | The VolSync component owns the claim, local and remote sources, local restore destination and two backup ExternalSecrets. Both sources reported a recent sync. The repository paths key off the app name, so writers from either namespace would share repositories. Pause the old writers before enabling the new ones. |
| Credentials | The app and VPN consume namespace-local generated Secrets. The ready ExternalSecrets cover app environment, VPN credentials and the Gluetun control auth file, plus local and remote backup credentials. Recreate them through ESO. |
| Services and route | Live ClusterIP Services expose Web/API TCP 80 and SOCKS5 TCP 8388. The internal HTTPS route was Accepted with ResolvedRefs. Its listener allows all namespaces. Keep the hostname and a same-namespace backend on port 80. No LoadBalancer address handoff is needed. |
| Network policy | The two live policies in `downloads` select the TubeArchivist Dragonfly pods. No live NetworkPolicy or Cilium policy selects qBittorrent. Preserve Gluetun's firewall and check ingress from Gateway, clients and Homepage plus VPN, DNS and NFS reachability. The SOCKS service has no app-level auth. Retaining access needs an explicit consumer check. |
| Observability | The Homepage annotations live on the route and the widget targets the old Web/API service DNS. Keep those annotations and the widget reachable through the alias. The Gatus guarded endpoint checks the route's DNS behavior and should keep the same endpoint name and hostname. The Loki fast-resume rule selects the app label across namespaces. Keep one active copy of each generated config. |
| Flux and KEDA | Keep dependencies on the generic device plugin, KEDA and VolSync, plus the common component and app-template source. The NFS ScaledObject controls replicas independently of Helm. Pause it before scaling down and wait for KEDA to honor the pause. |

The live download-client APIs showed enabled qBittorrent entries on TCP 80
in Sonarr, Sonarr 4K, Radarr, Radarr 4K, Lidarr and Prowlarr. Radarr uses
`qbittorrent`. The other five use `qbittorrent.downloads`. Homepage uses
`qbittorrent.downloads.svc.cluster.local`. There is no deployed Autobrr
workload in the cluster inventory. Confirm out-of-cluster clients and SOCKS5
consumers with the lead before the window, since those cannot be inventoried
from the checked-in configuration alone.

Use a separately owned `ExternalName` Service named `qbittorrent` in
`downloads` pointing to `qbittorrent.qbittorrent.svc.cluster.local`. This
preserves short-name resolution for Radarr in `downloads` and all currently
configured DNS spellings. Keep a corresponding alias for
`qbittorrent-gluetun` if any consumer needs it. ClusterIP clients need to
switch to DNS. Test the original HTTP Host headers through aliases, especially
qBittorrent host-header validation, and allow time for cached DNS to expire.
The Gateway backend should reference the new real ClusterIP Service directly.

## Proposed staging

1. Add namespace `qbittorrent` with privileged PSA enforce, warn and audit
   and the common privileged-mover annotation. Stage a suspended destination
   Kustomization requiring an operator-created `qbittorrent-cutover` ConfigMap.
   Keep a separate compatibility Kustomization for the aliases, also gated so
   it cannot collide with the old Helm-owned Services.
2. Add `kustomize.toolkit.fluxcd.io/prune: disabled` on the original claim,
   backup sources, restore destination and backup ExternalSecrets. Verify the
   live annotation on each retained object. The destination uses IfNotPresent
   and may require an explicit annotation in the window preflight.
3. In an isolated rehearsal, verify restore permissions, qBittorrent config
   and fast-resume files, measure timings, and test the Helm uninstall and
   alias handoff. Compare app-template renders with the same fixture inputs.
   Prepare a second PR that removes the old app and unsuspends the destination.
   Keep the activation ConfigMap absent until the restore and teardown pass.

## Window checkpoints

These are proposed command blocks for the lead to finalize and rehearse. Run
from the cluster checkout with its kubeconfig. Stop on any failed check.

```bash
set -euo pipefail
export KUBECONFIG="$PWD/kubeconfig"
old=downloads
new=qbittorrent
app=qbittorrent
src=replicationsource/$app-local
dst=replicationdestination/$app-dst
selector=app.kubernetes.io/instance=$app
gate=$app-cutover

test "$(kubectl -n "$new" get kustomization "$app" -o jsonpath='{.spec.suspend}')" = true
gate_object=$(kubectl -n "$new" get cm "$gate" --ignore-not-found -o name)
test -z "$gate_object"
kubectl -n "$old" annotate "$dst" kustomize.toolkit.fluxcd.io/prune=disabled --overwrite
for object in pvc/"$app" "$dst" replicationsource/"$app-local" replicationsource/"$app-remote" \
  externalsecret/"$app-volsync-local" externalsecret/"$app-volsync-remote"; do
  test "$(kubectl -n "$old" get "$object" -o json |
    jq -er '.metadata.annotations["kustomize.toolkit.fluxcd.io/prune"]')" = disabled
done

flux suspend kustomization "$app" -n "$old"
flux suspend helmrelease "$app" -n "$old"
kubectl -n "$old" annotate scaledobject/"silent-$app" autoscaling.keda.sh/paused-replicas=0 --overwrite
kubectl -n "$old" wait scaledobject/"silent-$app" --for=condition=Paused --timeout=60s
kubectl -n "$old" scale deploy/"$app" --replicas=0
kubectl -n "$old" wait --for=delete pod -l "$selector" --timeout=90s
old_pods=$(kubectl -n "$old" get pod -l "$selector" -o name)
test -z "$old_pods"
stamp=$(date -u +%Y-%m-%dT%H:%M:%SZ)
trigger=namespace-move-$(date -u +%s)
kubectl -n "$old" patch "$src" --type=merge -p "{\"spec\":{\"trigger\":{\"manual\":\"$trigger\"}}}"
kubectl -n "$old" wait "$src" --for=jsonpath='{.status.lastManualSync}'="$trigger" --timeout=120s
for repo in local remote; do
  writer=replicationsource/$app-$repo
  kubectl -n "$old" patch "$writer" --type=merge -p '{"spec":{"paused":true}}'
  kubectl -n "$old" wait "$writer" --for=condition=Synchronizing=false --timeout=60s
done
```

Prepare the destination backup ExternalSecrets before shutdown using the
preflight pattern in [the Music Assistant runbook](music-assistant.md).
With both writers paused, use its snapshot-list and restore sequence with
`app=qbittorrent`, the 2 GiB request and the actual final snapshot cutoff.
Require the selected snapshot time to be after `$stamp`, its ID to match
the restore mover output, a ready snapshot and a bound claim. Mount the
restored claim read-only as UID 568/GID 1234. Compare config and fast-resume
file counts and integrity with the quiesced claim. Keep filenames, torrent
metadata and settings local.

After restore verification, the lead can merge the window PR. Reconcile
`cluster-apps`, wait for the suspended old Kustomization to disappear and
explicitly uninstall the suspended old Helm release. Use the release and
storage namespace from its status as in the Music Assistant runbook. Remove
the old HelmRelease and remaining KEDA, Gatus and Loki objects from its
suspended inventory as appropriate. Confirm the old pod, Deployment, both
Services and route are absent and the original claim is still bound with
both backup writers paused. Then publish the gate and reconcile the new
Kustomization and HelmRelease. Reconcile the compatibility Kustomization
once the new Services exist.

```bash
kubectl -n "$new" create configmap "$gate"
flux reconcile kustomization "$app" -n "$new" --timeout=90s
flux reconcile helmrelease "$app" -n "$new" --timeout=90s
kubectl -n "$new" rollout status deploy/"$app" --timeout=120s
```

Check route Accepted and ResolvedRefs, Gluetun's VPN health and tunnel
binding, SOCKS if used, qBittorrent queue and fast-resume state, NFS access,
the six download-client tests, an import, the Homepage widget, Gatus
and successful backups in the new namespace.

Before activation, keep the gate absent. If the window PR merged, revert it
and reconcile the parent. Remove any aliases before restoring the original
Helm objects. Resume the old Kustomization and HelmRelease if they still
exist and are suspended. After the old release and ScaledObject are back,
clear the live pause, restart the Deployment and resume scheduled backups.

```bash
scaler=$(kubectl -n "$old" get scaledobject/"silent-$app" --ignore-not-found -o name)
if [[ -n "$scaler" ]]; then
  kubectl -n "$old" patch "$scaler" --type=merge \
    -p '{"metadata":{"annotations":{"autoscaling.keda.sh/paused-replicas":null}}}'
fi
kubectl -n "$old" scale deploy/"$app" --replicas=1
kubectl -n "$old" rollout status deploy/"$app" --timeout=120s
test "$(kubectl -n "$old" get deploy "$app" -o jsonpath='{.status.readyReplicas}')" = 1
kubectl -n "$old" patch "$src" --type=merge -p '{"spec":{"paused":false,"trigger":{"manual":null}}}'
kubectl -n "$old" patch replicationsource/"$app-remote" --type=merge -p '{"spec":{"paused":false}}'
```

Verify the old route and clients and confirm both sources complete their
next scheduled sync.

After activation, keep the old Deployment stopped. Quiesce the replacement,
take a final backup and pause its writers. Reverse-restore the latest
post-shutdown snapshot into a separate rollback claim in `downloads`.
Require a bound claim and a read-only check of the newer config and
fast-resume state as the application UID/GID. Rehearse this reverse restore
before the window. During rollback, switch the old release and both backup
sources to the verified rollback claim before restarting the old app.
Keep the original claim, replacement claim and rollback claim through
recovery.
