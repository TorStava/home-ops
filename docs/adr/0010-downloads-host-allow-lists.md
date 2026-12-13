# ADR 0010 — Downloads host allow-lists

**Status** Accepted

## Decision

Set Allowed Hosts through each app's native server environment settings. The
pinned releases read these settings at startup and give them precedence over
`config.xml`, so Flux can manage the setting on new and existing volumes.

Use exact names for the internal gateway and Kubernetes Service paths.
Keep the root URL base used by the app routes, Gatus and direct Service clients.
Manage stale Prowlarr indexers in its UI, where the app can sync the change to
connected clients. See the [downloads operator notes](../downloads-hosts.md).
