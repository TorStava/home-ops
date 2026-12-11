# Healthchecks

Healthchecks monitors scheduled jobs that should report a heartbeat. Both the UI and the
token-bearing ping endpoint use the internal gateway. Gatus checks the application's
`/health` endpoint independently.

Healthchecks uses SQLite because it runs as a single replica and needs no dedicated
Postgres database. Its database lives on the VolSync-backed PVC, with local and remote
snapshots. The Deployment uses `Recreate` so upgrades run only one copy of the
notification worker against the database.

## First run

1. Provision the Bitwarden item referenced by the [ExternalSecret](../kubernetes/apps/self-hosted/healthchecks/app/externalsecret.yaml)
   with a strong random `SECRET_KEY`. Keep that key stable and wait for the Deployment
   to become ready.
2. Create an administrator with
   `kubectl -n self-hosted exec -it deploy/healthchecks -- /opt/healthchecks/manage.py createsuperuser`.
   Browse to `https://healthchecks.example.com` using the cluster's internal domain
   and sign in with the password. Public registration is disabled.
3. Add the project's **ntfy** integration. Set its server URL to the in-cluster ntfy
   Service URL over HTTP on port 8080. Select a topic and supply a token for an
   ntfy account with write access to that topic.
   Subscribe using an account with read access and send a test notification.
4. Add a check for the remote Healthchecks backup. Use cron schedule `30 3 * * *` in
   UTC and start with two hours of grace for backup completion and heartbeat delivery.
   Assign the ntfy integration to the check.
5. Copy the UUID from the check's ping URL (the segment after `/ping/`) into the
   `PING_UUID` key of a Kubernetes Secret named `healthchecks-volsync-ping` in
   `self-hosted`. Keep the ping credential out of Git and shell history.
6. After the next scheduled remote backup, verify the check received a ping and is Up.
   To verify alert delivery, use the integration's test notification.

## How the example heartbeat works

A CronJob polls the remote backup's VolSync ReplicationSource every five minutes. Its
service account can read only that source. The job sends a success ping only if the
mover's last successful synchronization was less than ten minutes ago. A single
successful backup can produce two nearby pings. A failed run or a stale timestamp
leaves the check waiting until its grace period expires. The CronJob idles until the
ping Secret is present.
