# Monthly VolSync restore test

At 06:00 UTC on the first of each month, the `volsync-restore-test` CronJob checks the latest
snapshot in one local restic repository. Recyclarr runs in odd months and Prowlarr in even months.
Both apps have 1 GiB backups. The job uses the same local restic configuration as the
[shared VolSync component](../../kubernetes/components/volsync/local/externalsecret.yaml).

The job creates a manually triggered `ReplicationDestination` in the `volsync-restore-test`
namespace. VolSync restores the restic backup to a temporary volume and publishes a CSI
`VolumeSnapshot`. The job creates a fresh 1 GiB scratch PVC from that snapshot and mounts
it read-only in a verifier pod. The verifier counts regular files and checks their combined
logical size against a 1 KiB to 1 GiB range. Those checks catch empty or implausibly sized
restores. Application startup and database integrity require separate checks.

The job removes the verifier, scratch PVC and destination before reporting success. VolSync
owns the mover resources and snapshot. If the job is interrupted during cleanup, Kubernetes
garbage-collects the job-owned resources when the finished Job expires after two days or
its CronJob history entry is replaced.

## Verify after deployment

Wait for both repository ExternalSecrets in the scratch namespace to become Ready. Run the
following outside the monthly schedule using a fresh Job name if repeating the test.

```sh
kubectl -n volsync-restore-test get externalsecrets
kubectl -n volsync-restore-test create job --from=cronjob/volsync-restore-test volsync-restore-test-manual
kubectl -n volsync-restore-test wait --for=condition=complete --timeout=46m job/volsync-restore-test-manual
kubectl -n volsync-restore-test logs job/volsync-restore-test-manual
kubectl -n volsync-restore-test get pvc,replicationdestination,volumesnapshot
```

The Job log should show a file count, byte count and cleanup result. The resource listing
should be empty after a run when there are no other tests active. In Prometheus, check that
`kube_cronjob_status_last_successful_time{namespace="volsync-restore-test",cronjob="volsync-restore-test"}`
shows the manual run's completion time after kube-state-metrics scrapes it. This is the durable
success metric and persists after the Job expires. `VolSyncRestoreTestOverdue` fires after
35 days without a success, measured from CronJob creation until the first successful run.
For the first deployment, report the Job log and empty resource listing on issue #1344.

Failed restore Jobs fire both `VolSyncRestoreTestFailed` and `KubeJobFailed`. Each sends a
Pushover notification and repeats every 12 hours while the failed Job is retained.

For an alert delivery check, run a second manual Job with a deliberately missing snapshot
class. This should fail within 45 minutes and fire both failure alerts. Use a new Job name on repeats.

```sh
kubectl -n volsync-restore-test create job --from=cronjob/volsync-restore-test \
  volsync-restore-test-failure --dry-run=client -o yaml |
  kubectl set env --local -f - SNAPSHOT_CLASS=restore-test-missing -o yaml |
  kubectl -n volsync-restore-test create -f -
kubectl -n volsync-restore-test wait --for=condition=failed --timeout=46m job/volsync-restore-test-failure
```

## Diagnose a failure

Read the Job log first. While a test is active, list its ReplicationDestination and the
VolSync mover pods in the scratch namespace. A restore timeout can come from an unavailable
repository or a snapshot provisioning error. For verifier failures, inspect the verifier
pod events while it exists and check that the app has a recent successful local backup.
Use a new Job name to retry after fixing the cause.

If a Job was interrupted and its scratch objects are still present, capture the relevant
events and delete that finished Job with `kubectl delete job --cascade=foreground` in the
scratch namespace. Check that the scratch PVC, ReplicationDestination and VolumeSnapshot
have disappeared before retrying.
