# Gatus coverage

Every HTTPRoute has a Gatus check, or a reason below for why it has none.
Audited Wed 9 Dec 2026.

## Adding a check

Add a component to the app's `ks.yaml` and set `APP` in `postBuild.substitute`:

| Component | Probes from | Use for |
| --- | --- | --- |
| `gatus/internal` | the LAN resolver (pihole) | apps on the internal gateway |
| `gatus/external` | public DNS (1.1.1.1) | apps on the external gateway |
| `gatus/guarded` | public DNS | proves an internal app is *not* published; says nothing about whether it is up |

Optional variables: `GATUS_SUBDOMAIN` (default `APP`), `GATUS_PATH` (default `/`),
`GATUS_STATUS` (default `200`). Gatus follows redirects, so a login redirect
ends as `200` and needs no override. Set `GATUS_STATUS` only for an app that
answers something else on purpose, such as `403` for the Garage S3 API.

An app with a second route needs its own `ConfigMap` labelled
`gatus.io/enabled: "true"`; the components make one endpoint per Kustomization.

## Left out on purpose

| Route | Reason |
| --- | --- |
| `github-webhook` | The Flux receiver answers `404` on `/`; only a signed POST to its token path is a real request. |
| `gatus` (status page) | Gatus cannot report its own outage. |
| `kube-prometheus-stack-alertmanager` | Same release as the Prometheus check, which is the one we alert on. |
| `afterword-old-host`, `turvis-apex` | Redirect hosts to `afterword` and `turvis`, which have checks. |
| `bambu-studio-storage`, `freshrss-fivefilters`, `freshrss-mkfd`, `immich-pet-tagger`, `turvis-keycloak-admin` | Second route of a workload whose main route has a check. |
| `music-assistant` | The pod answers `200` in-cluster, but the internal gateway returns `503` for its host-network backend. A check would be red on merge. Fix the route first. |
