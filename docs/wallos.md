# Wallos subscription renewals

Wallos tracks upcoming subscription renewals. Actual and Firefly III continue to cover
budgeting and transactions. See [ADR 0007](adr/0007-self-hosted-utilities.md).

## First reconcile and account setup

1. Wait for the Wallos HelmRelease to become ready. The internal HTTPS route initially
   serves only `/health.php`, which Gatus polls. Confirm it returns 200 and the route
   root returns 404. Wallos makes the first registered user the administrator.
2. From an authorized workstation, run
   `kubectl -n self-hosted port-forward svc/wallos 8080:80` and open
   `http://localhost:8080`. Create the administrator with a unique password and verify
   that **Registrations open** is off in Admin. Stop the port-forward when finished.
3. In Git, change the Wallos HelmRelease route match from `Exact /health.php` to
   `PathPrefix /`. After Flux reconciles, sign in through the internal Wallos hostname
   and confirm `/registration.php` redirects to sign-in in a private browser window.
   The route carries the Homepage tile annotations (group Documents). The tile opens the
   root of the Wallos hostname, so it shows a 404 until this step is merged.
4. Add a sample monthly subscription with a future payment date and an uploaded logo.
   Check the next renewal on the dashboard or calendar.

Cilium allows TCP 80 from the gateway Envoy ingress identity, which is shared by the
gateways. Only the internal gateway attaches a Wallos route. Gatus uses that route.
Kubelet probes use host traffic. From an unrelated ordinary pod with DNS and egress
access, resolve `wallos.self-hosted.svc.cluster.local` and run
`curl --max-time 5 http://wallos.self-hosted.svc.cluster.local/health.php`. Expect a
connection timeout and a healthy Gatus result through the gateway. The node,
host-networked pods and Kubernetes port-forward or proxy access are outside this pod
ingress restriction. See [ADR 0002](adr/0002-pod-security-and-network-policy.md).

## Optional browser push reminders

1. For desktop Firefox, add a Cilium `toFQDNs` rule with `matchName` set to
   `updates.push.services.mozilla.com` and TCP port 443. Add a DNS proxy rule for
   that exact name to the existing CoreDNS allowance so Cilium can learn its
   addresses. Apply the change through Git before testing delivery. The default
   policy only allows cluster DNS, so upstream update checks and remote integrations
   cannot connect. See [Mozilla Autopush](https://mozilla-services.github.io/autopush-rs/).
2. Open the internal HTTPS site in Firefox. In Settings → Notifications → Push
   Notifications, select **Enable on this device** and grant notification permission.
   Check **Enabled** and save. Wallos generates and stores its Web Push keys in
   SQLite. This channel needs no configured credential.
3. Select **Test** and confirm a browser notification arrives. Set the sample
   subscription's next payment inside the configured reminder window and verify
   delivery at the next scheduled Wallos notification run.

For future channels that require a configured credential, store it in Bitwarden
and inject it through a Wallos ExternalSecret using the `bitwarden` ClusterSecretStore
and the channel's supported environment variable or secret file.

## Persistence and backup checks

The upstream image starts as root to set ownership, initialize SQLite and install its
crontab. It runs PHP and Nginx workers as `www-data` (UID/GID 82). Both
`/var/www/html/db` and `/var/www/html/images/uploads/logos` are writable subdirectories
of the same VolSync PVC. The backup movers use UID/GID 82. A single replica with a
Recreate strategy prevents concurrent writers during upgrades. The image uses the
namespace's existing baseline Pod Security enforcement.

After creating the sample data, run `kubectl -n self-hosted rollout restart deployment/wallos`.
Once the replacement pod is ready, verify the renewal and uploaded logo still appear.
Check the first local and remote sync with
`kubectl -n self-hosted get replicationsource wallos-local wallos-remote`.
Confirm each source has a successful `status.lastSyncTime` after the sample was saved.
In an isolated restore, check that the same snapshot includes both `db/wallos.db` and
the uploaded file under `logos/`. See [Backups](backups.md).
