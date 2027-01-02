# wp-public: a shared zone is reached through two names only

Status: accepted (Thu 10 Dec 2026, #1459, re-landing #1389).

## Context

The two public WordPress test sites live in a zone that also carries a live site and its mail. A mistake there
(a delete, an overwrite, a rule on the apex) costs a real site and real mail, not a test.

## Decision

- **Names, not the zone.** Every piece that can write to the zone lists the two exact hostnames: external-dns
  `domainFilters`, the DNSEndpoint, the tunnel entries, the gateway listeners, the certificate, the Cloudflare rules.
  The dedicated cert-manager DNS-01 solver also selects only the two exact hostnames using `dnsNames` and a
  zone-scoped token. No wildcard and no bare zone.
- **A second external-dns for the zone**, not two more filters on the shared one. The shared instance is `sync` with
  owner `default` for every other zone, so it cannot be upsert-only or have its own owner. The second instance is
  `upsert-only`, owner `brtest`, source `crd` in one namespace. It cannot delete and cannot claim another owner's record.
- **The zone is picked by id, the records by name.** external-dns v0.23 matches the zone name against the domain
  filters, so two hostname filters alone select no zone and nothing is created (seen in the dry run). The instance
  passes `--zone-id-filter` from a cluster variable (an object id, so not in the public repo); the exact-host filters
  still decide which records can change.
- **Enforced, not described.** `scripts/check-wp-public-zone-safety.py` runs in CI and fails when a filter widens, the
  policy loosens, the owner is shared, a source is added, an `extraArgs` entry, `env` var or chart `values` key appears that is not on
  the reviewed list (allowlists, because the chart renders `extraArgs` last and every flag has an `EXTERNAL_DNS_*`
  env var), a rule loses its host guard or the edge script accepts an
  apex or `www`. It also pins the main instance's non-empty zone list, args and env (removing its filters would make
  it manage every zone the token reaches) and the exact owner `brtest`. The check finds releases by chart
  throughout `kubernetes/`, rejects unreviewed instances and pins the chart reference and rejects `valuesFrom` and
  `postRenderers`. Kustomize patches, shared secret and solver reservation and render-time checks are not covered yet
  (see docs/wp-public.md). It checks parsed YAML scalars for exact hostnames and
  scans generated ConfigMap input files for reserved credential references.
- **Dry run before merge.** Merge starts the writes, so the plan against the live zone (zone id set, the DNSEndpoint in a scratch namespace) is compared with the mail baseline before it.
- **A missing key fails small** (#1389 was reverted for this). Shared files use `${SECRET_DOMAIN_BRTEST:-brtest.invalid}`
  and fixed Secret names; `scripts/check-cluster-secret-keys.py` checks the key before merge.

## Consequences

- One more small Deployment (`cloudflare-dns-brtest`).
- Removing the sites means removing the two names and the instance; upsert-only leaves the two CNAMEs and their TXT
  records until someone deletes them by hand in the zone.
