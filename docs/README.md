# Operator docs

One line per document. A new file under `docs/` or `docs/adr/` gets its line here in the same PR:
`scripts/check-markdown-links.py` fails when a doc is missing from this index or a relative Markdown
link points at a file that does not exist.

Terms and access groups are in [GLOSSARY.md](../GLOSSARY.md). Per-area lessons for agents are in
[`.claude/rules/`](../.claude/rules/).

## Runbooks and operator notes

- [App inventory](apps.md): generated app, route, backup, monitoring and dependency overview.

- [Self-hosted Actions runners](actions-runners.md): ARC controller, runner scale sets, limits, egress and how to add a repository.
- [Runner image cache](runbooks/runner-cache.md) covers NFS setup, prefixed public pulls, isolation, the MCR mirror and the [manual daemon probe](runbooks/runner-cache-probe.sh).
- [Builder namespace](builders.md): quota, access, scheduling and egress for cluster Jobs.
- [Container memory limits](memory-limits.md): the rule for `limits.memory`, every limit, the post-merge checklist and the OOM check.
- [Music videos for Plex](plex-music-videos.md): the mirror, the Plex clicks, the run-now command, the report and the override file.
- [Backups](backups.md): which volumes are backed up, and why the others are not.
- [Talos etcd recovery](runbooks/restore-etcd.md): provision, verify, and restore encrypted control-plane backups.
- [Talos and Kubernetes upgrade](runbooks/upgrade-talos-kubernetes.md): pause, preflight, Talos then Kubernetes, checks after each step, resume and rollback.
- [Radarr import guard](runbooks/radarr-import-guard.md): delete and blocklist fake releases on import, how to flip dry run and undo, plus the daily and weekly runtime sweep CronJobs.
- [Sonarr queue guard](runbooks/sonarr-queue-guard.md): the hourly Jobs (Sonarr and Sonarr 4K) that remove and blocklist fake releases Sonarr blocked at import and sweep seeded blocked torrents; dry run, going live, undo.
- [CNPG scratch restore](runbooks/restore-cnpg.md): restore one Postgres cluster from its Barman Cloud backup into a throwaway namespace, compare row counts, delete it.
- [Turvis CNPG rollback](runbooks/turvis-cnpg-rollback.md): roll Turvis back after a one-way migration: prove the target, hold the apps at zero with public sign-in closed, fresh backup, WAL check and Keycloak access export, restore through Git with the target in a ConfigMap, the way back from a failed recovery, then resume with the access check; rehearsed in kind by CI.
- [VolSync app restore](runbooks/restore-volsync.md): restore one app's volume from its local or remote restic backup, with `task volsync:restore` or by hand.
- [Certificate expiry alerts](cert-expiry.md): blackbox-exporter probes of the certificate each gateway serves.
- [changedetection.io](changedetection.md): Playwright proxy, credential handling and first-run checks.
- [Cluster upgrades](cluster-upgrades.md) covers planning and the dry run for Talos and Kubernetes upgrades.
- [Whisparr library](runbooks/whisparr-library.md): where the protected library lives, who can open it, copy instead of hard-link, and the `whisparr-setup` Job that sets up root folder, download clients and the Prowlarr entry.
- [Downloads host allow-lists](downloads-hosts.md) covers route verification and Prowlarr indexer cleanup.
- [Cluster secret keys check](cluster-secret-keys.md): the CI check that a `${SECRET_*}` variable exists in the store, and how to add a key.
- [App pin cleanup](app-pin-cleanup.md): eligibility, rollout, and dry-run instructions for superseded image pins.
- [CI check script tests](ci-check-tests.md): `task check` runs every CI check locally; the tests for the check scripts.
- [ADR numbers check](ci-check-tests.md#adr-numbers): the CI check that fails a PR adding a duplicate or skipped ADR number.
- [CI lint checks](ci-lint.md): YAML and shell checks and their limits.
- [Scripts index](../scripts/README.md): every script in `scripts/`, the workflow that runs it and the command to run it locally.
- [Image version pins](image-pins.md) covers digest verification and the `latest@sha256` audit.
- [Kubeconform schema check](kubeconform.md): CRD-aware schema validation of the rendered cluster, its fixture types and allow-list.
- [Alert rule tests](alert-rule-tests.md): promtool unit tests for the custom PrometheusRules, and how to add one.
- [Scrutiny disk health](scrutiny.md): SMART coverage, alerts and first-reconcile checks.
- [Flux Kustomization audit](flux-reconcile-audit.md): timeouts, health checks and dependsOn per Kustomization, and what was left.
- [Fleet status page](fleet-status-page.md): the self-contained HTML page about the agents' work.
- [Flux reconciliation alerts](flux-alerts.md): the alert for a Ready condition that stays False.
- [Gatus coverage](gatus.md): which routes have a Gatus check, and the reason for those that have none.
- [Grocy](grocy.md) covers first-run access, pantry stock and VolSync checks.
- [Healthchecks](healthchecks.md) covers first-run setup, ntfy delivery and the VolSync heartbeat.
- [Wallos](wallos.md) covers private first-run setup, optional browser push reminders and backup checks.
- [Headlamp](headlamp.md) covers Authentik sign-in and first-run Kubernetes API setup.
- [Immich metrics](immich-metrics.md): what the Immich metrics endpoints expose and how they are scraped.
- [Karakeep AI tagging](runbooks/karakeep-ai.md): tagging through in-cluster Ollama, schema fallback, import settings to lower, regenerating tags.
- [Immich direct upload](immich-direct.md): a second address for large phone uploads that bypasses Cloudflare.
- [Immich metrics targets](immich-metrics.md): the two metrics ports the ServiceMonitor scrapes.
- [Logs: backup of Loki's volume](logs-backup.md): VolSync schedules and restic repositories for Loki.
- [Logs](logs.md): labels, retention and alerts for Alloy and Loki.
- [Maintainerr upgrades](maintainerr.md): where its state lives and what to check before an upgrade.
- [Music Assistant namespace migration](music-assistant.md): the staged move to its own namespace.
- [Cluster node exporter](node-exporter.md): the standalone HelmRelease and the access it needs.
- [qBittorrent VPN](qbittorrent-vpn.md) covers DNS, the VPN health target and rollout checks.
- [Registry pull-through cache](registry-cache.md) covers the node mirrors and the Docker runner Hub mirror, with rollout, verification and rollback steps.
- [Seerr migration and rollback](seerr.md): the one-way Jellyseerr migration and how to roll back.
- [securityContext audit](security-context-audit.md): per-app pod and container context, what blocks hardening, and the apps hardened so far.
- [Workload probes](workload-probes.md): which app-template containers have readiness, liveness and startup probes, which were skipped and why.
- [Storage inventory](storage-inventory.md): every PVC with class, requested and used size, backup coverage, orphans and shrink candidates.
- [Tools zone takedown](tools-takedown.md): take tools dark and restore them with `scripts/tools-takedown`; snapshots, held merges, exit codes.
- [Tools zone takedown: state table](tools-takedown-state-table.md): design of the scripted takedown (#1428): states, snapshot format, resume rules.
- [Tools zone hosting](tools-hosting.md): add or remove a tool, take one tool or the whole zone offline by hand, bring it back.
- [Public design](design.md): how the public screens look and what they must meet.
- [Talos reboot investigation](talos-reboot-investigation.md): runbook for an unexplained node reboot.
- [Observability coverage](observability-coverage.md): which apps have metrics and dashboards, and the gaps.
- [Trivy Operator](trivy-operator.md) covers image vulnerability reports, configuration audits and the production alert, plus scan limits, RBAC and resume checks.
- [Public WordPress test platform](wp-public.md): the `wp-public` namespace, its stacks and reset job.
- [wp-test](wp-test.md): ephemeral WordPress test stacks for plugin development.

## Decisions

- [ADR 0001](adr/0001-authentik-config-as-blueprints.md): Authentik configuration as blueprints, not Terraform.
- [ADR 0002](adr/0002-pod-security-and-network-policy.md): Pod Security exemptions and NetworkPolicy rollout order.
- [ADR 0003](adr/0003-tools-zone-wildcard.md): the tools zone on a wildcard listener, with an admission-checked namespace.
- [ADR 0004](adr/0004-wp-public-zone-fence.md): the shared BackupRidge test zone is reached through two names only: a second upsert-only external-dns and a CI check.
- [ADR 0005](adr/0005-registry-pull-through-cache.md) records the choice of a node-local registry cache.
- [ADR 0006](adr/0006-talos-etcd-backup.md): schedule off-node Talos etcd snapshots in Kubernetes.
- [ADR 0007](adr/0007-self-hosted-utilities.md): Wallos for subscription renewals and Grocy for pantry stock.
- [ADR 0008](adr/0008-manual-talos-kubernetes-upgrades.md) keeps Talos and Kubernetes upgrades operator-triggered.
- [ADR 0009](adr/0009-gateway-client-address.md) records the trusted-hop decision for Cloudflare, LAN and direct ingress.
- [ADR 0010](adr/0010-music-assistant-gateway.md) records the proxy path for the Music Assistant internal route.
- [ADR 0011](adr/0011-downloads-host-allow-lists.md) records how the downloads apps receive their host allow-lists.
- [ADR 0012](adr/0012-back-up-existing-app-claims.md) covers attaching VolSync backups to bound application claims.
- [ADR 0013](adr/0013-runner-dockerhub-mirror.md): Docker runners pull unprefixed Hub images through a mirror without the runner cache's per-read check.
- [ADR 0014](adr/0014-sonarr-queue-guard.md): a queue-polling Job, not an import hook, clears downloads Sonarr blocked at import.
