# Immich metrics targets

The `immich-server` ServiceMonitor scrapes two ports of the server pod: `metrics-api` (8081) and `metrics-ms`
(8082). Fixed Thu 10 Dec 2026 (#1317).

## What was wrong

`TargetDown` fired for both targets while the pod was Running and the Service had endpoints. Telemetry was on
(`IMMICH_TELEMETRY_INCLUDE=all` comes from `immich.metrics.enabled`), the ports were right, and no NetworkPolicy
selects the pod. The scrape error was `server returned HTTP status 400 Bad Request`, and the same 400 came back
from inside the pod, on any path.

Immich binds to `IMMICH_HOST`, which defaults to `::`. The OpenTelemetry Prometheus exporter builds a base URL
from that host, `http://:::8081/`, and `new URL(request.url, base)` throws on it. The exporter's handler catches
the error and answers 400 to every request.

## Fix

`IMMICH_HOST: 0.0.0.0` on the server container in
`kubernetes/apps/self-hosted/immich/immich/helmrelease.yaml`. The base URL becomes valid and `/metrics` answers.
The pod network is IPv4-only (the node has one IPv4 pod CIDR), so binding the IPv4 wildcard loses nothing, and the
Service, probes and the gateway reach the pod over its IPv4 address.

## Check

- Both targets are `up` in Prometheus (`up{service="immich-server"}` is 1 for the two ports).
- `TargetDown` no longer lists `immich-server`.
- The web UI and the phone app still load (the main port now binds IPv4 only).

If the cluster ever gets IPv6 pods, set `IMMICH_HOST` to a value that is both bindable and valid in a URL, or
re-check this note.
