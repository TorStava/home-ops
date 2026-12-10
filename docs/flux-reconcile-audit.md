# Flux Kustomization audit: timeouts, health checks and dependsOn

Audit of every `kubernetes/apps/**/ks.yaml` (107 files, 120 Kustomizations) for issue #1373, Thu 10 Dec 2026.
The cluster-wide patch in `kubernetes/flux/cluster/ks.yaml` also forces `interval: 10m` and `retryInterval: 1m`
onto every child Kustomization, so a missing `retryInterval` in a child file has no effect.

## Findings

### Timeout

Every Kustomization sets `timeout` (5m by default, 10m for alloy, loki, forgejo, turvis and turvis-keycloak, 15m for
cilium-gateway and redfish-exporter). No change needed.

### `wait` and `healthChecks`

- `wait: false` is set explicitly on most apps; an unset `wait` means the same (Flux default `false`). The difference
  is style, not behaviour, so it is left alone.
- `wait: true` is set only on `cilium-gateway` and `cloudflare-dns`.
- `healthChecks` / `healthCheckExprs` exist only on the CRD and database providers: `cert-manager`, `cnpg-crds`,
  `cnpg-barman-cloud-crds`, `dragonfly-crds`, `postgres-*` clusters, `bitwarden`, `keda`, `volsync`, `loki`, `flux-operator`,
  `immich-init`.

**Not changed (needs a decision).** Turning on `wait` or adding `healthChecks` to app Kustomizations would make
Flux report a failed rollout on the Kustomization, but it also makes every dependent wait for that rollout and
holds up the whole `cluster-apps` tree behind a slow image pull. That is a behaviour change, so it is out of scope
here. Candidates if wanted: `external-secrets` (`wait: false` today, yet nearly every app needs its CRDs and the
`bitwarden` store), `snapshot-controller`, `gateway-api-crds` and `openebs`, which other Kustomizations
depend on while reporting Ready as soon as their manifests apply. (`volsync` is handled below.)

### `dependsOn`

**Fixed in this PR.** A Kustomization that includes a component whose resources are custom resources of another
app now depends on that app, so a fresh install fails on ordering at most once instead of on a missing CRD:

| Component | Dependency added | Kustomizations |
| --- | --- | --- |
| `volsync` (ReplicationSource, ReplicationDestination) | `volsync-system/volsync` | pgadmin, jellyseerr, lidarr, maintainerr, prowlarr, radarr, radarr-4k, recyclarr, sabnzbd, sonarr, sonarr-4k, tautulli, tubearchivist-web, firefly-iii, frigate |
| `keda/*` (ScaledObject) | `observability/keda` | kavita, komga |

**Readiness of the providers.** A dependency edge only helps if "Ready" on the provider means its CRDs exist.

- `keda` already has a `healthChecks` entry for its HelmRelease, so it is Ready only after the chart is installed.
- `volsync` had `wait: false` and no health check, so its Kustomization was Ready as soon as the HelmRelease manifest
  was applied, before the chart or its CRDs were installed. **Fixed in this PR:** `volsync` now has a `healthChecks`
  entry for its HelmRelease (`wait` stays `false`; the health check is what gates Ready). The edges above therefore
  give a real guarantee.

No cycle appears: `volsync` depends only on `snapshot-controller` and `openebs`, and `keda` on nothing.

**Behaviour change.**

- *Cold start:* `volsync` becomes Ready only after the chart installs (up to its `timeout` of 5m). The 15 dependents wait for it instead of failing once on a missing `ReplicationSource` CRD and retrying.
- *Provider unhealthy* (failed install or upgrade, for example an unreachable chart registry): `volsync` reports Ready=False after the timeout and retries every `retryInterval`. The provider Kustomization observes the HelmRelease's health during its own reconciliation, so it turns False at its next run (not instantly). From then on Flux does not reconcile the dependents while it is False, so their manifest changes (image bumps, config) are held until `volsync` recovers. Running workloads and existing backups are untouched; only new reconciles are blocked. The Flux reconciliation alert (`flux-alerts.md`) fires on the provider, which is where the cause is.
- *Steady state:* unchanged while the HelmRelease is Ready. A `volsync` chart upgrade that fails and is rolled back restores the previous release, but a successful rollback does not make the desired release reconcile: once retries are exhausted the HelmRelease can stay Ready=False, so the `volsync` Kustomization and its dependents stay blocked until a later upgrade succeeds (a fixed chart version or a manual `flux reconcile hr --force`).
- `keda` has the same effect for `kavita` and `komga`, and has had it since its health check was added.

**Not changed.**

- Almost every app that uses an ExternalSecret has no `dependsOn` for `external-secrets/bitwarden` (and
  `external-secrets` itself). ExternalSecrets retry until the store exists, so the app recovers by itself; adding
  about 60 edges is a larger change than a clear case. Raising it is an option if cold-start time matters.
- Apps that use `ServiceMonitor` / `PrometheusRule` (for example alloy, gatus, cloudflare-dns, truenas) do not
  depend on `observability/kube-prometheus-stack`, which provides those CRDs. Only blackbox-exporter, redfish-exporter
  and vm-monitoring do. The same cold-start argument applies.
- `postgres-immich`, `postgres-slektly` and `postgres-turvis` list `cnpg-crds`; `postgres-cluster` does too. Apps using
  the `cnpg/*` components are covered. `cnpg`, `cnpg-barman-cloud` and `pgadmin` have no `healthChecks`: the
  operator's HelmRelease readiness is not reported on its Kustomization.
- `immich-pet-tagger` depends on `immich`, which is enough for its secrets.
- `tdarr-node` depends on `-/tdarr` (same namespace, written without a namespace); correct as is.
- `openebs`, `kube-prometheus-stack` and `loki` mention `openebs`/`volsync` in their manifests (storage classes
  and chart values), not as consumers of a Kustomization: not a real gap.

## How to re-run the check

Parse each `ks.yaml` with PyYAML and list `timeout`, `wait`, `healthChecks`, `healthCheckExprs`, `dependsOn` and
`components`; compare `components` with the table above. Validate with `flux-local test --enable-helm
--all-namespaces --path kubernetes/flux/cluster` as in `.github/workflows/flux-local.yaml`.
