# Back up and restore Talos etcd

## Provision the backup

1. Create a dedicated private bucket on the existing Cloudflare R2 account and a bucket-scoped Object Read & Write credential. In the bucket's lifecycle settings, add an enabled rule to expire objects under the exact prefix `etcd/` 14 days after upload. Check the prefix and duration in the bucket settings. [Cloudflare R2 lifecycle documentation](https://developers.cloudflare.com/r2/buckets/object-lifecycles/)
2. On the operator host, use the admin Talos configuration to issue a backup-only certificate. Replace the example address with the control-plane address reachable from the pod. Keep the generated file in a private directory outside the checkout.

   ```sh
   umask 077
   node=192.0.2.10
   talosctl --nodes "$node" config new ./backup.talosconfig \
     --roles os:etcd:backup --crt-ttl 8760h
   talosctl --talosconfig ./backup.talosconfig config endpoint "$node"
   talosctl --talosconfig ./backup.talosconfig config node "$node"
   talosctl --talosconfig ./backup.talosconfig config info
   ```

   Check the role, node, endpoint, and expiry. Renew before expiry and whenever the Talos CA or address changes.
3. Create a Bitwarden Secrets Manager secret in the cluster's project. Its value must be a JSON object with the keys below. Use rclone's interactive `rclone config` to generate independent random crypt passwords for `password` and `password2`. Copy the resulting obscured values from the local private config. Keep the same values for future uploads, and store a recovery copy of the crypt config and access to R2 outside Kubernetes. Treat obscured values as secrets. [rclone crypt documentation](https://rclone.org/crypt/)

   | Field | Value |
   | --- | --- |
   | `TALOSCONFIG` | Full contents of the backup-only `backup.talosconfig` |
   | `S3_ENDPOINT` | R2 S3 HTTPS endpoint for the bucket's jurisdiction |
   | `S3_BUCKET` | Dedicated bucket name |
   | `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY` | Bucket-scoped R2 credential |
   | `CRYPT_PASSWORD` and `CRYPT_SALT` | Obscured rclone `password` and `password2` values |

   In the private directory containing `backup.talosconfig`, generate the JSON with `jq` so the multiline Talos config is escaped correctly.

   ```sh
   umask 077
   jq -n --rawfile talosconfig ./backup.talosconfig '{
     TALOSCONFIG: $talosconfig,
     S3_ENDPOINT: "",
     S3_BUCKET: "",
     S3_ACCESS_KEY_ID: "",
     S3_SECRET_ACCESS_KEY: "",
     CRYPT_PASSWORD: "",
     CRYPT_SALT: ""
   }' > ./backup-secret.json
   ```

   Open `backup-secret.json` in a local editor, fill the empty strings, and paste the entire JSON object into the secret's Value field. Remove the temporary JSON file after saving the secret. This keeps credential values out of shell history.

   Set `SECRET_ETCD_BACKUP_ITEM` in the cluster substitution store to the new secret's lookup key before merge. Confirm that the key reaches the live `cluster-secrets` Secret without displaying its value.
4. After Flux reconciles the CronJob, check ExternalSecret readiness and run a one-off backup.

   ```sh
   kubectl -n kube-system wait --for=condition=Ready externalsecret/etcd-backup --timeout=2m
   job="etcd-backup-check-$(date -u +%s)"
   kubectl -n kube-system create job --from=cronjob/etcd-backup "$job"
   kubectl -n kube-system wait --for=condition=Complete --timeout=21m "job/$job"
   kubectl -n kube-system logs "job/$job" -c upload
   rclone --config ./recovery-rclone.conf lsf --files-only snapshots:
   ```

   Match the uploaded filename from the log to the decrypted listing. Confirm that an encrypted object appeared under `etcd/` in R2 and check again after the first object crosses the lifecycle threshold. R2 applies expiration asynchronously. For a failed run, check `KubeJobFailed` in Alertmanager and use `kubectl -n kube-system describe job "$job"` plus the `snapshot` and `upload` container logs to locate the failure. An alert drill can use a one-off Job cloned from the CronJob with a deliberately failing upload command, leaving the scheduled backup active.

## Recover the control plane

1. On the operator host, assemble a private `recovery-rclone.conf` with the `r2` and `snapshots` sections from the [ExternalSecret template](../../kubernetes/apps/kube-system/etcd-backup/app/externalsecret.yaml), using the off-cluster recovery material and a credential with read access. List backups and select a known-good snapshot from before the incident.

   ```sh
   umask 077
   rclone --config ./recovery-rclone.conf lsf --files-only snapshots:
   rclone --config ./recovery-rclone.conf copyto \
     snapshots:REPLACE_WITH_SNAPSHOT_NAME ./etcd.snapshot
   etcdutl snapshot status ./etcd.snapshot --write-out=table
   ```

   Check the decrypted snapshot's revision and key count. Keep the snapshot in a private directory on the operator host.
2. Install the replacement node and apply the original control-plane machine configuration with the original cluster secrets. Retain an admin talosconfig and the machine configuration independently of Kubernetes. For recovery on an existing node with member data, follow Sidero's recovery procedure to prepare the node first. Check that etcd is preparing on the target node before bootstrapping. [Talos disaster recovery](https://docs.siderolabs.com/talos/v1.13/build-and-extend-talos/cluster-operations-and-maintenance/disaster-recovery)

   ```sh
   node=192.0.2.10
   talosctl --talosconfig ./admin.talosconfig --endpoints "$node" --nodes "$node" service etcd
   talosctl --talosconfig ./admin.talosconfig --endpoints "$node" --nodes "$node" \
     bootstrap --recover-from=./etcd.snapshot
   ```
3. With the recovered cluster's kubeconfig, check `kubectl get --raw='/readyz'`, `kubectl get nodes`, and `kubectl get kustomizations -A`. Verify representative recovered objects and inspect PVCs before bringing dependent workloads back into service. Restore volume and database contents as needed using the [backup inventory](../backups.md). Verify the next scheduled snapshot against the recovered cluster.
