# Gatus coverage

Every HTTPRoute has a Gatus check, or a reason below for why it has none.
Audited Wed 9 Dec 2026; app-level gaps rechecked Thu 17 Dec 2026.

## Finding gaps

`python3 scripts/gen-app-inventory.py --gaps` (needs PyYAML) prints every app with a route on
the internal, external or direct gateway and no check, with its reason. An app counts as checked when its
`ks.yaml` uses a gatus component or its folder has a ConfigMap labelled `gatus.io/enabled: "true"`
(written out, or from a `configMapGenerator` with the label in the generator's `options.labels` or in `generatorOptions.labels`). The command exits `1` when an app has no reason.

The reasons live in `scripts/gatus-coverage.exceptions`, one `<namespace>/<app> <reason>` line
each, and are rendered into the [Gatus coverage section of the app inventory](apps.md#gatus-coverage).
The inventory check in CI fails on a line for an app that has gained a check or lost its route,
so remove the line in the PR that adds the check.

The report works per app, not per route: a second route of a checked app is not listed there.
Second routes left out on purpose are in the table below.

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
| `github-webhook` | No component check: the route matches only the `/hook/` prefix, and only a signed POST to the token path is a real request. The Gatus app's own `flux-webhook` check requests `/`, which the route does not match, so the gateway answers `404`: it proves the gateway and host are up, not the receiver. |
| `gatus` (status page) | Gatus cannot report its own outage. |
| `kube-prometheus-stack-alertmanager` | Same release as the Prometheus check, which is the one we alert on. |
| `afterword-old-host`, `turvis-apex` | Redirect hosts to `afterword` and `turvis`, which have checks. |
| `bambu-studio-storage`, `freshrss-fivefilters`, `freshrss-mkfd`, `immich-pet-tagger`, `turvis-keycloak-admin` | Second route of a workload whose main route has a check. |
| `music-assistant` | The pod answers `200` in-cluster, but the internal gateway returns `503` for its host-network backend. A check would be red on merge. Add `gatus/internal` with the route fix (#1639). |
