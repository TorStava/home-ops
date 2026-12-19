# Routed application authentication

This is the baseline before the OIDC rollout below. It covers HTTPRoutes
declared directly, rendered by Helm, or created by the WordPress and tools
platforms. Gateway names describe the route attachment. `Local` means the app
or its upstream service owns the login or API credential. A question mark
means the deployed setting lives outside Git and needs operator confirmation.
`Forward-auth` means the route delegates authentication to the Authentik proxy
outpost. `None` means the route has no interactive login. Where an endpoint uses
a signature or token, the table records that separately.

The repo describes the routes and configured identity integrations. It has
no usage or membership records. Audiobookshelf and Kavita are treated
as household media libraries. The other shared or potentially shared
services have their integration prerequisites recorded below. Internal
browser tools and operator consoles stay on their current access paths until
their audience and client requirements are confirmed. Public routes intended
to be anonymous stay outside the Authentik rollout.

| Routed app or endpoint | Gateway | Auth today | Supported authentication and disposition |
| --- | --- | --- | --- |
| Actual Budget | internal | OIDC | Authentik blueprint and app configuration. |
| AFFiNE | internal | Local | App accounts. Verify SSO availability for the installed edition. |
| Afterword | external | Local | Application passphrase for protected content. Separate redirect has no login. |
| Alertmanager | internal | None | Web basic auth or a proxy for the console. Operator service. |
| Audiobookshelf | internal | Local | Native OIDC with browser and mobile callbacks. Household blueprint added. |
| Authentik | external | Local, OIDC | Identity provider with local login and federated sources. |
| Bambu Studio | internal | Local? | Remote desktop credentials depend on its runtime configuration. Operator service. |
| Bambu Studio storage | internal | None | Browser file UI can sit behind a proxy after confirming audience and automation. |
| Bazarr and Bazarr 4K | internal | Local? | App basic or forms auth and API key. Operator services. |
| BentoPDF | internal | None | Static browser tool. Proxy is possible if household use is confirmed. |
| BookOrbit | internal | Local? | App-managed authentication. OIDC support unconfirmed. |
| Calibre | internal | Local? | Remote desktop credentials and browser access. Operator service. |
| Calibre-Web Automated | internal | Local? | App accounts and OAuth options vary by build. Confirm provider and OPDS/client behavior before adding SSO. |
| Cilium Hubble UI | internal | None | Browser proxy possible. Operator console. |
| Collabora | external | None | WOPI token from the document host. Browser SSO would interfere with the embedding flow. |
| Docmost | internal | Local | App accounts. SSO depends on edition and licensing. |
| Draw.io | internal | None | Browser tool. Proxy is possible if household use is confirmed. |
| Echo | external | None | Public diagnostic endpoint. |
| ESPHome | internal | None | Dashboard can use local credentials or browser proxy auth. Operator console. |
| Excalidraw | internal | None | Browser tool. A proxy needs client and collaboration testing. |
| Firefly III | internal | Local | App accounts and trusted-header integration. Confirm household use and preserve token clients before changing it. |
| Fleet Status | external, internal | Forward-auth on external, none on internal | Authentik embedded outpost on the external route. |
| Flux receiver | external | None | Webhook token and signature. Machine endpoint. |
| Forgejo | internal | OIDC | Authentik blueprint and OAuth2 login source. |
| FreshRSS | internal | OIDC | Authentik blueprint. Feed API clients use their own credentials. |
| FreshRSS extractor and filter | internal | None | Supporting endpoints. Confirm machine callers before adding a browser proxy. |
| Frigate | internal | Local | Native accounts on the authenticated listener. Preserve clients when changing this route. |
| Garage | internal | Local | S3 access keys and signed requests. Machine endpoint. |
| Gateway HTTP redirects | internal, external | None | Redirects HTTP requests to HTTPS. Authentication is handled at the destination route. |
| Gatus | external | None | Status page is public. Gatus also supports basic auth or OIDC for private deployments. |
| Gods Eye View | external | Forward-auth | Authentik embedded outpost. |
| Goldilocks | internal | None | Browser proxy possible. Operator console. |
| Grafana | internal | OIDC | Authentik blueprint and generic OAuth. |
| Home Assistant | internal | Local? | Native auth providers and app tokens. Preserve companion and automation clients. |
| Homebox | internal | Local | Native OIDC is available. Confirm shared use and verified-email/account-linking policy before enrollment. |
| Homepage | internal | None | Browser proxy possible if household use is confirmed. |
| Immich | external | OIDC, Local | Authentik blueprint and app-managed accounts. |
| Immich direct upload | direct | OIDC, Local | Discovery is public. Protected API calls use the same Immich accounts and tokens. |
| Immich pet tagger | internal | None? | Supporting UI/API. Confirm interactive users and API callers before proxying. |
| IT Tools | internal | None | Browser proxy possible if household use is confirmed. |
| Jellyfin | internal | Local? | Local and LDAP accounts. OIDC needs a separate plugin and client compatibility checks. |
| Joplin | internal | Local | App accounts and sync tokens. Preserve native sync clients. |
| Karakeep | internal | OIDC | Authentik blueprint and app OAuth. |
| Kavita | internal | Local | Native OIDC. Household blueprint added. |
| Komga | internal | OIDC | Authentik blueprint. Client and OPDS credentials are app-managed. |
| Lidarr | internal | Local? | App basic or forms auth and API key. Operator service. |
| Linkwarden | internal | OIDC | Authentik blueprint and app OAuth. |
| LocalAI | internal | Local? | App API keys or app auth, depending on configuration. Confirm API consumers before changes. |
| Maintainerr | internal | Local? | App or upstream proxy auth depends on version and runtime settings. Operator service. |
| Mermaid Live Editor | internal | None | Static browser tool. Proxy is possible if household use is confirmed. |
| Music Assistant | internal | Local? | App authentication depends on runtime settings. Preserve player and integration access. |
| n8n | internal | Local | App accounts, edition-dependent SSO, and independent webhook/API credentials. |
| Nextcloud | external | Local? | Server-managed accounts are outside this repo. OIDC is available via an app. Confirm live configuration and client migration first. |
| Node-RED | internal | OIDC | Authentik blueprint and editor auth. Flow endpoints have independent access rules. |
| ntfy | internal | Local? | App users, access tokens and topic ACLs. Client access depends on runtime configuration. |
| Ollama | internal | None | API. A browser login would interfere with API callers. |
| Outline | external | OIDC | Authentik blueprint and app OIDC. |
| Paperless-ngx | internal | OIDC | Authentik blueprint and app OIDC. |
| Penpot | internal | OIDC | Authentik blueprint with a separate agent access binding. |
| pgAdmin | internal | OIDC | Authentik blueprint and app OAuth2. |
| Pi-hole | internal | Local | App admin password and API auth. Operator console. |
| Plex | external | Local? | Plex account login and client tokens handled outside this repo. Preserve native clients. |
| Prometheus | internal | None | Web basic auth or proxy auth. Operator UI and query API. |
| Prowlarr | internal | Local? | App basic or forms auth and API key. Operator service. |
| qBittorrent | internal | Local? | Web UI accounts and sessions. Operator service and automation API. |
| Radarr | internal | Local? | App basic or forms auth and API key. Operator service. |
| Radarr 4K | internal | Local? | Same authentication options as Radarr. |
| SABnzbd | internal | Local? | App credentials and API keys. Operator service. |
| Seerr | external | Local? | Plex, Jellyfin, Emby or Seerr accounts, depending on persisted settings. Native OIDC is available in preview. Keep the stable build and verify client migration before enrollment. |
| Slektly | external | Local? | Application-owned login and public paths. Confirm provider and route policy with the app owner. |
| Sonarr | internal | Local? | App basic or forms auth and API key. Operator service. |
| Sonarr 4K | internal | Local? | Same authentication options as Sonarr. |
| Subgen | internal | None | Transcription API. Authenticate at the API or its caller if exposure changes. |
| Tandoor | internal | OIDC | Authentik blueprint and app OIDC. |
| Tautulli | internal | Local? | App login and Plex accounts. Operator monitoring. |
| Tdarr | internal | Local? | Authentication depends on persisted server configuration. Operator service. |
| Tools platform and static site | external | None | Public content and dynamically admitted public tools. Individual tools can implement app login. |
| TrueNAS | internal | Local? | Upstream admin login or directory integration. Operator console. |
| Tube Archivist | internal | Local | App accounts and optional trusted-header login. Confirm audience and API/browser extension compatibility. |
| Turvis and Keycloak | external, internal | OIDC, Local | Turvis uses its own Keycloak realm. Admin console uses Keycloak auth. Apex redirect has no login. |
| Umami | external | Local | App accounts protect analytics UI. Public collection endpoints accept tracking traffic. |
| Vikunja | internal | OIDC | Authentik blueprint and app OIDC. |
| WatchState | internal | None? | UI and token-based API, depending on configuration. Operator sync service. |
| WordPress test stacks | internal | Local | WordPress accounts for admin. Test pages can be anonymous. |
| WordPress public test platform | external | Local | WordPress accounts for admin. Test pages are public by design. |
| Zigbee2MQTT | internal | Local? | Optional frontend token or browser proxy. Operator console. |

## Prepare Audiobookshelf and Kavita OIDC before merge

Create the two Bitwarden Secrets Manager secrets named by the
`dataFrom.extract.key` fields in the
[Authentik ExternalSecrets](../kubernetes/apps/security/authentik/app/externalsecret-app-credentials.yaml).
Each secret holds a JSON object with `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`.
Generate a distinct client ID and random client secret for each app. Keep the
PR labeled `needs-tor` until both entries exist. If the PR merges without
either entry, the affected blueprint cannot validate and the nightly
`authentik-blueprint-sync` Job fails until both credentials reach the worker.

## Activate Audiobookshelf and Kavita OIDC after merge

1. Reconcile the Authentik Kustomization and both new ExternalSecrets.
2. Confirm each ExternalSecret reports Ready. Restart the Authentik server and
   worker if the initial Secret creation did not reload them. Check that both
   blueprint instances are discovered. If either is absent, run
   `blueprints_discovery.send()` from the Authentik shell and rerun the
   blueprint sync. Check that both providers apply and that their application
   bindings point to Household.
3. In Audiobookshelf's Authentication settings, enable OpenID Connect. Use
   the discovery document for the issuer at `/application/o/audiobookshelf/`
   on Authentik, select RS256, and use its credential pair from the store. Leave auto-registration disabled. For
   existing accounts, verify each Authentik username belongs to the owner of
   the matching Audiobookshelf account before temporarily enabling username
   matching. Disable matching after the accounts have linked, then test
   browser and mobile sign-in.
4. In Kavita's OpenID Connect settings, use the issuer at
   `/application/o/kavita/` on Authentik and its separate credential pair.
   Keep provisioning and role sync disabled. Request `openid profile email
   offline_access`. Keep Require Verified Emails enabled. Kavita links
   existing accounts by email on first SSO sign-in. Its Authentik provider
   marks email addresses as verified because users cannot change their own
   addresses. Before linking, confirm that the Authentik setting still
   disallows self-service email changes and each Household address matches
   the intended Kavita account. Test sign-in and sign-out with the linked
   accounts.
5. Verify a Household member can sign in and a Guests-only account is
   denied by Authentik. Retain local admin access during rollout. To roll back
   the login change, disable OIDC in the affected app and verify local sign-in.
