# qBittorrent VPN

Gluetun runs with its built-in DNS server disabled (`DNS_SERVER: 'off'`).
It uses cluster DNS directly through `DNS_ADDRESS`.

External Secrets maps the existing `HEALTH_TARGET_ADDRESS` field in the secret
store to the `HEALTH_TARGET_ADDRESSES` key consumed by Gluetun. The container
requires that key at startup so it waits for the new Secret data if the pod rolls
out before External Secrets refreshes it.

After Flux reconciles, wait for the qBittorrent pod in `downloads` to become
Ready. Inspect the new pod's `gluetun` startup logs for deprecation warnings
and confirm the VPN connects and the health check succeeds.
