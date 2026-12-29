# Fleet hooks

The GitHub webhook receiver for the agent fleet. GitHub posts signed deliveries to one public path; the app checks the HMAC signature, stores the delivery in its own Postgres and answers. Manifests: `kubernetes/apps/self-hosted/fleet-hooks/`.

## Shape

- **Public:** `POST /hooks/github` on `fleet-hooks.${SECRET_DOMAIN}` (port 8080, external gateway). One `Exact` path; the app answers 404 for everything else. The route is listed in `scripts/external-routes.allowlist`.
- **Cluster-only:** port 9090 (`/healthz`, `/readyz`, `/metrics`) has no route. Prometheus scrapes it through a ServiceMonitor; the network policy admits only the gateway on 8080 and Prometheus on 9090. It does not cover node traffic (kubelet probes arrive that way), hostNetwork pods, or a person with services/proxy or pods/portforward rights.
- **Database:** its own CNPG cluster `postgres-fleet-hooks` (one instance), backed up by barman-cloud like the other apps. The app reads `DATABASE_URL` from the CNPG app secret (`uri` key). Migrations run at app start under an advisory lock; `/readyz` stays false until they finish, so there is no init container.
- **Secrets:** the webhook secret has its own ExternalSecret (not a cluster-secrets key, so unrelated cluster-secrets changes do not restart the receiver); the image path is `FLEET_HOOKS_IMAGE_REPO` (the package is private, pulled with a read token). Neither value is in Git.
- **Load:** 2-5k deliveries a day, peaks near 5 per second; bodies over 5 MiB get a 413.

## Checks

- Gatus posts an unsigned empty body to the public path every minute; the check expects exactly 401 (missing signature); a missing pod answers 5xx and a missing route 404.
- Alerts `FleetHooksDown` and `FleetHooksNotReady` (PrometheusRule).

## Known gap: edge rate limit

This repo has no gateway-level rate limiting for public routes; the only edge limit is the Cloudflare ruleset for the WordPress zone (`scripts/wp-public-edge`). A rate-limiting rule for this path is tracked in #1940. Until then the HMAC check and the body limit are the only guards.

## Operating

- A rollout (Recreate) or a scale to zero drops deliveries during startup (while migrations run the startup probe uses `/healthz`, which is served during migrations; the pod takes traffic only once `/readyz` is true): check GitHub "Recent deliveries" and redeliver. A planned scale to zero fires `FleetHooksDown` after 5 min: silence it first.
- Scale to zero and back through the HelmRelease like any app; deliveries sent while it is down are lost unless GitHub redelivers (use the App's "Recent deliveries" page).
- Restore of the database follows [restore-cnpg](runbooks/restore-cnpg.md).
