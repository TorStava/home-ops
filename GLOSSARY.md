# Home-ops

The services running on this home k3s cluster and how people sign in to them.

## Sign-in and access

**Access group**:
An Authentik group whose only purpose is to open a set of applications to its members.
_Avoid_: Role, permission group

**Guests**:
The access group for occasional users; it opens a small fixed set of applications.

**Household**:
The access group for the household's adults; a child of Guests, so it opens everyday applications plus everything Guests opens.

**Operators**:
The access group for whoever runs the cluster; a child of Household, so it opens infrastructure applications plus everything Household opens.
_Avoid_: Admins (that means Authentik superuser)

**Penpot Agents**:
A standalone access group for agent accounts, not nested under the other groups; it opens Penpot and nothing else.

**Authentik Role**:
Authentik's own permission set for administering Authentik objects; it never decides who may open an application.
_Avoid_: using "role" to mean an access group

**Stack manager**:
The namespace-scoped ServiceAccount in `wp-test` that creates and deletes the ephemeral WordPress test stacks; it has no access outside that namespace (`docs/wp-test.md`).

**Stack** (wp-test):
One ephemeral WordPress test environment (WordPress, database, route) created by `scripts/wp-test-stack`; every object carries `wp-test/name`, and the anchor ConfigMap `<name>-stack` claims the name, records its expiry and owns every other object. The reaper CronJob deletes expired stacks (by anchor UID) (`docs/wp-test.md`).

**Tools zone**:
The public zone `${SECRET_DOMAIN_TOOLS}`: a landing page at the apex and one subdomain per one-page tool, served from the `tools` namespace (`docs/tools-hosting.md`).

**Edge rules** (wp-public):
The Cloudflare block on `/xmlrpc.php` and the per-IP limit on `/wp-login.php` and `/wp-admin/*` in front of the public WordPress test sites. Applied and verified by the operator with `scripts/wp-public-edge` before any route is published (`docs/wp-public.md`).

**Zone fence** (wp-public):
The set of limits that keep the shared BackupRidge test zone reachable only through `wptest-a` and `wptest-b`: exact-host external-dns filters on a dedicated `upsert-only` instance with its own owner id, host-guarded edge rules, and `scripts/check-wp-public-zone-safety.py` (`docs/adr/0004-wp-public-zone-fence.md`).

**etcd snapshot**:
A point-in-time backup of Kubernetes API state. The Talos backup job encrypts it before uploading it to object storage. Persistent volume and database contents use their own backups.

## Downloads

**Allowed Hosts**

The list of HTTP hostnames an app accepts. The downloads apps allow their internal
gateway hostname and Kubernetes Service DNS names. See the
[downloads operator notes](docs/downloads-hosts.md).

## Monitoring

**Gateway certificate probe**:
A blackbox-exporter `Probe` that reads the certificate one gateway (internal, external or direct) serves for a representative host; it feeds the `GatewayCert*` alerts (`docs/cert-expiry.md`).

**Radarr import guard**:
A Radarr Custom Script connection that checks each imported movie's duration with ffprobe and, when it is far shorter than the movie's runtime, deletes the file and blocklists the release. It starts in dry run (`docs/runbooks/radarr-import-guard.md`).

**Sonarr queue guard**:
An hourly CronJob per instance (Sonarr and Sonarr 4K) that reads its queue and removes downloads Sonarr blocked at import: fake releases (executables, archive-only, sample-only, with nothing imported) are blocklisted and searched again when Sonarr's redownload settings and the retry cap allow, and blocked torrents that need no import are swept after 72 h once seeded. It starts in dry run (`docs/runbooks/sonarr-queue-guard.md`).

## Container images

**Pull-through cache** — A registry mirror that downloads image manifests and blobs on demand and stores them for later pulls. See the [node cache](docs/registry-cache.md) and [runner cache](docs/runbooks/runner-cache.md) guides.

## Media

**Music video mirror** — Hardlinks of single music videos under `_plex/` on the data dataset: one TV Shows view (artist = show, release year = season, unknown year = season 9999) and one flat global music videos folder (`Artist - Title.ext`, named after the performer: the album artist when that is the performer, else the performer’s own artist page, else no link; Plex shows it under the artist’s Extras). Originals are never touched. See [Music videos for Plex](docs/plex-music-videos.md).

## Cluster maintenance

**Tuppr**
A Kubernetes controller that reconciles Talos and Kubernetes version requests. See the
[cluster upgrade decision](docs/adr/0008-manual-talos-kubernetes-upgrades.md).

**Memory limit**
The `limits.memory` of a container: past it the kernel OOM-kills that container, not its neighbours. Target is 1.5x the 30-day peak, with no CPU limit; current values are provisional until peaks are read (#1327). See [container memory limits](docs/memory-limits.md).

**VolSync sources-only backup** — Scheduled restic snapshots and repository credentials for an
existing persistent volume claim. See [Backups](docs/backups.md).

## Networking

**Host networking** — A pod shares the node's network namespace and
address. Music Assistant uses it for LAN player discovery. See the
[Music Assistant gateway decision](docs/adr/0010-music-assistant-gateway.md).

**Fleet hooks** — The GitHub webhook receiver for the agent fleet: it takes signed deliveries on one public path,
stores them in its own Postgres and exposes health and metrics on a cluster-only port. See [Fleet hooks](docs/fleet-hooks.md).
