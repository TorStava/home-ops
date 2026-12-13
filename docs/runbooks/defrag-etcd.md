# Defragment Talos etcd

The scheduled job runs Sundays at 04:00 UTC. The single member can briefly block reads and writes during defragmentation. Run a manual check during a maintenance window and confirm a recent encrypted [etcd snapshot](restore-etcd.md) is available.

## Provision the credential before merge

1. On the operator host, use an admin Talos configuration to issue a dedicated client certificate. Work in a private directory outside the checkout. Substitute the control-plane address reachable from the pod.

   ```sh
   umask 077
   node=192.0.2.10
   talosctl --nodes "$node" config new ./defrag.talosconfig \
     --roles os:operator --crt-ttl 2160h
   talosctl --talosconfig ./defrag.talosconfig config endpoint "$node"
   talosctl --talosconfig ./defrag.talosconfig config node "$node"
   talosctl --talosconfig ./defrag.talosconfig config info
   jq -n --rawfile config ./defrag.talosconfig '{TALOSCONFIG: $config}' > defrag-secret.json
   ```

2. Store the JSON in a dedicated Bitwarden Secrets Manager secret in the cluster project. Set `SECRET_ETCD_DEFRAG_ITEM` in the cluster substitution store to its lookup key and confirm the key reaches the live `cluster-secrets` Secret without displaying its value. Renew the credential before expiry and update it when the Talos CA or control-plane address changes.

3. Before merge, confirm the dedicated defrag credential is listed in the private credentials register. At provisioning and on each renewal, record the actual expiry reported by `talosctl config info` and update the verification date in that register.

## Verify after merge

Wait for the ExternalSecret to be ready. Check that neither the defrag nor backup CronJob has an active job, and pick a window outside both schedules. `Forbid` applies only to jobs started by the defrag CronJob controller.

```sh
kubectl -n kube-system wait --for=condition=Ready externalsecret/etcd-defrag --timeout=2m
kubectl -n kube-system get cronjob etcd-backup etcd-defrag
job="etcd-defrag-check-$(date -u +%s)"
kubectl -n kube-system create job --from=cronjob/etcd-defrag "$job"
kubectl -n kube-system wait --for=condition=Complete "job/$job" --timeout=11m
```

Check that `etcd_mvcc_db_total_size_in_use_in_bytes / etcd_mvcc_db_total_size_in_bytes` reaches at least 0.5 for the member and that `etcdDatabaseHighFragmentationRatio` resolves after fresh Prometheus samples. If the job fails, check for `KubeJobFailed` in Alertmanager after the rule has been pending for 15 minutes, then inspect the job with `kubectl -n kube-system describe job "$job"` and `kubectl -n kube-system logs "job/$job"`. If the container never starts, inspect the pod events and ExternalSecret status. Investigate a timeout before rerunning maintenance.
