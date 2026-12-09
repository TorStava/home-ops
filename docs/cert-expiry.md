# Certificate expiry alerts

blackbox-exporter probes one representative host on each gateway (internal, external, direct) every 5 minutes and
reads the certificate the gateway actually serves. cert-manager alerts only cover in-cluster Certificate objects.

| Alert | Fires when | Severity |
| --- | --- | --- |
| `GatewayCertExpiringSoon` | less than 21 days and at least 7 days left, for 10 minutes | warning |
| `GatewayCertExpiryCritical` | less than 7 days left, for 10 minutes | critical |
| `GatewayCertProbeFailing` | `probe_success == 0` for 10 minutes | critical |

Files: `kubernetes/apps/observability/blackbox-exporter/app/` (`probe-cert-expiry.yaml`, `prometheusrule.yaml`).
Metric: `probe_ssl_earliest_cert_expiry{job="blackbox-cert-expiry", gateway=...}`. The probes use the stock `http_2xx`
module, which follows redirects.

## Limits

- A probe needs an HTTP 2xx at the end of its redirects, so a host that returns an error page fails the probe even
  with a valid certificate. The direct probe uses `/api/server/ping` because `/` is a 404 there.
- The hosts resolve through cluster DNS. If the external host resolves to the CDN edge, the probe reads the edge
  certificate rather than the gateway's. Check the `gateway="external"` series after a DNS change.
- The gateways share one wildcard certificate per domain, so an expiry usually fires on all three together.
- Change the hosts in `probe-cert-expiry.yaml`; use `${SECRET_DOMAIN}`, never a literal domain.

## Testing an alert

Rules: `promtool check rules`, and `promtool test rules` with a faked series, e.g.
`probe_ssl_earliest_cert_expiry{job="blackbox-cert-expiry",gateway="external"}` at `time() + 5d`.
