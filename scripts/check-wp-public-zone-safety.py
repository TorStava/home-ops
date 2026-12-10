#!/usr/bin/env python3
"""Pre-merge check: the shared BackupRidge test zone is only ever touched through its two test hostnames.

That zone also carries a live site and mail, so nothing in this repo may be able to create, change or delete a
record or rule outside `wptest-a.<zone>` and `wptest-b.<zone>`. Static, no cluster, no secrets.

1. external-dns: the main instance must not list the zone at all. Exactly one instance (`cloudflare-dns-brtest`)
   lists it, with exactly the two exact-host filters, `upsert-only`, its own `txtOwnerId`, source `crd` only, one
   namespace, and no regex, exclude or zone-wide filter argument.
2. Cloudflare rules: `scripts/wp-public-edge plan` for example hosts must scope both expressions to the two names,
   and the script must refuse an apex, a `www` name, a third name or two zones.
3. Everything else that names the zone (DNSEndpoint, tunnel ingress, gateway listeners, certificate) lists only
   the two names, never the bare zone or a wildcard.

Exit status 1 with one line per problem, 0 when everything passes.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

VAR = "SECRET_DOMAIN_BRTEST"
HOSTS = {f"wptest-a.${{{VAR}:-brtest.invalid}}", f"wptest-b.${{{VAR}:-brtest.invalid}}"}
DNS_DIR = "kubernetes/apps/network/cloudflare-dns/app"
BRTEST_RELEASE = "cloudflare-dns-brtest"
FORBIDDEN_ARGS = ("--regex-domain-filter", "--exclude-domains", "--regex-domain-exclusion", "--domain-filter")
MAIN_RELEASE = "cloudflare-dns"
# The shared sync instance: its zones are pinned so removing or emptying the filters (which would make it
# manage every zone the token reaches, the test zone included) fails. Changing this set is a reviewed edit here.
MAIN_FILTERS = {
    "${SECRET_DOMAIN}", "${SECRET_DOMAIN_SLEKTLY}", "${SECRET_DOMAIN_SLEKTLY_COM}", "${SECRET_DOMAIN_AFTERWORD}",
    "${SECRET_DOMAIN_TURVIS}", "${SECRET_DOMAIN_TOOLS:-tools.invalid}",
}
MAIN_ARGS = sorted([
    "--cloudflare-dns-records-per-page=1000", "--cloudflare-proxied", "--crd-source-apiversion=externaldns.k8s.io/v1alpha1",
    "--crd-source-kind=DNSEndpoint", "--gateway-name=external", "--annotation-prefix=external-dns.alpha.kubernetes.io/",
])
ALLOWED_VALUE_KEYS = {
    "provider", "env", "extraArgs", "triggerLoopOnEvent", "policy", "sources", "txtPrefix", "txtOwnerId",
    "domainFilters", "serviceMonitor", "podAnnotations", "fullnameOverride",
}
ALLOWED_ARGS = sorted([
    "--cloudflare-dns-records-per-page=1000",
    "--cloudflare-proxied",
    "--crd-source-apiversion=externaldns.k8s.io/v1alpha1",
    "--crd-source-kind=DNSEndpoint",
    "--namespace=network",
    "--zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST:-invalid}",
    "--annotation-prefix=external-dns.alpha.kubernetes.io/",
])
ALLOWED_ENV = {"CF_API_TOKEN"}
ZONE_ID_ARG = "--zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST:-invalid}"
EDGE_EXAMPLE = "wptest-a.example.com wptest-b.example.com"


class Loader(yaml.SafeLoader):
    pass


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def docs(path: Path):
    return [d for d in yaml.load_all(path.read_text(), Loader=Loader) if isinstance(d, dict)]


def check_external_dns(root: Path, problems: list[str]) -> None:
    found = []
    main_found = []
    for path in sorted((root / DNS_DIR).glob("*.yaml")):
        for d in docs(path):
            if d.get("kind") != "HelmRelease":
                continue
            values = (d.get("spec") or {}).get("values") or {}
            name = d["metadata"]["name"]
            if name != MAIN_RELEASE and "domainFilters" not in values and "txtOwnerId" not in values:
                continue
            filters = values.get("domainFilters") or []
            mentions = [f for f in filters if VAR in str(f)]
            if name == MAIN_RELEASE:
                main_found.append(name)
                if set(values) != ALLOWED_VALUE_KEYS:
                    problems.append(f"{path}: {name} values keys must be exactly the reviewed set; unexpected {sorted(set(values) - ALLOWED_VALUE_KEYS)}, missing {sorted(ALLOWED_VALUE_KEYS - set(values))}")
                if set(map(str, filters)) != MAIN_FILTERS or len(filters) != len(MAIN_FILTERS):
                    problems.append(f"{path}: {name} domainFilters must be exactly the reviewed non-empty zone list, got {len(filters)} entries (missing {sorted(MAIN_FILTERS - set(map(str, filters)))}, unexpected {sorted(set(map(str, filters)) - MAIN_FILTERS)})")
                margs = values.get("extraArgs")
                if not isinstance(margs, list) or sorted(map(str, margs)) != MAIN_ARGS:
                    problems.append(f"{path}: {name} extraArgs must be exactly the reviewed list (no regex, exclude or zone-id changes), got {margs!r}")
                menv = values.get("env") or []
                if {str(e.get("name")) for e in menv} != ALLOWED_ENV or len(menv) != 1:
                    problems.append(f"{path}: {name} env must be exactly {sorted(ALLOWED_ENV)}")
            if name != BRTEST_RELEASE:
                if mentions:
                    problems.append(f"{path}: external-dns {name} must not list the test zone (filters: {mentions})")
                continue
            found.append(name)
            if set(map(str, filters)) != HOSTS or len(filters) != 2:
                problems.append(f"{path}: {name} domainFilters must be exactly {sorted(HOSTS)}, got {filters}")
            if values.get("policy") != "upsert-only":
                problems.append(f"{path}: {name} policy must be upsert-only, got {values.get('policy')!r}")
            owner = values.get("txtOwnerId")
            if owner != "brtest":
                problems.append(f"{path}: {name} txtOwnerId must be exactly 'brtest', got {owner!r}")
            if values.get("sources") != ["crd"]:
                problems.append(f"{path}: {name} sources must be ['crd'], got {values.get('sources')!r}")
            # Every values key can render a flag (managedRecordTypes, registry, namespaced ...): pin the key set.
            keys = set(values)
            if keys != ALLOWED_VALUE_KEYS:
                problems.append(f"{path}: {name} values keys must be exactly the reviewed set; unexpected {sorted(keys - ALLOWED_VALUE_KEYS)}, missing {sorted(ALLOWED_VALUE_KEYS - keys)}")
            if values.get("txtPrefix") != "k8s.":
                problems.append(f"{path}: {name} txtPrefix must be 'k8s.', got {values.get('txtPrefix')!r}")
            if not isinstance(values.get("extraArgs"), list):
                problems.append(f"{path}: {name} extraArgs must be a list (the chart also accepts a map)")
            args = [str(a) for a in (values.get("extraArgs") if isinstance(values.get("extraArgs"), list) else [])]
            if not any(a.startswith("--namespace=") for a in args):
                problems.append(f"{path}: {name} must pass --namespace=<ns> so it reads one namespace")
            # v0.23 matches the zone NAME against domainFilters, so the two exact hosts never select a zone.
            # The zone is picked by id instead; the exact-host filters still decide which records can change.
            zone_args = [a for a in args if a.startswith("--zone-id-filter")]
            if zone_args != [ZONE_ID_ARG]:
                problems.append(f"{path}: {name} must pass exactly one {ZONE_ID_ARG}, got {zone_args}")
            # Allowlists: the chart renders extraArgs after its own flags and external-dns reads every flag
            # from EXTERNAL_DNS_* env vars, so a denylist cannot close either route.
            if sorted(args) != ALLOWED_ARGS:
                extra = sorted(set(args) - set(ALLOWED_ARGS)) + [a for a in set(args) if args.count(a) > 1]
                missing = sorted(set(ALLOWED_ARGS) - set(args))
                problems.append(f"{path}: {name} extraArgs must be exactly the reviewed list; unexpected {extra}, missing {missing}")
            env_names = {str(e.get("name")) for e in values.get("env") or []}
            if env_names != ALLOWED_ENV or len(values.get("env") or []) != 1:
                problems.append(f"{path}: {name} env must be exactly {sorted(ALLOWED_ENV)}, got {sorted(env_names)} (EXTERNAL_DNS_* env vars can override any flag)")
            for a in args:
                if a.startswith(FORBIDDEN_ARGS):
                    problems.append(f"{path}: {name} must not pass {a.split('=')[0]} (it can widen the scope)")
    if not main_found:
        problems.append(f"{DNS_DIR}: no external-dns HelmRelease named {MAIN_RELEASE} (its zone list is pinned)")
    if not found:
        problems.append(f"{DNS_DIR}: no external-dns HelmRelease named {BRTEST_RELEASE}")
    for other in (root / DNS_DIR).glob("*.yaml"):
        for d in docs(other):
            if d.get("kind") == "HelmRelease" and d["metadata"]["name"] == BRTEST_RELEASE and not found:
                problems.append(f"{other}: {BRTEST_RELEASE} has no values")


def zone_mentions(root: Path):
    """Yield (path, line number, line) for every line under kubernetes/ that uses the zone variable."""
    for path in sorted((root / "kubernetes").rglob("*")):
        if path.is_file() and path.suffix in {".yaml", ".yml"}:
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if VAR in line:
                    yield path, n, line


def check_zone_names(root: Path, problems: list[str]) -> None:
    allowed = re.compile(r"wptest-[ab]\.\$\{" + VAR + r":-brtest\.invalid\}")
    bare = re.compile(r"\$\{" + VAR + r"[^}]*\}")
    for path, n, line in zone_mentions(root):
        text = line.split("#", 1)[0]
        for m in bare.finditer(text):
            before = text[: m.start()]
            if not re.search(r"wptest-[ab]\.$", before):
                if path.name == "clusterissuer.yaml":
                    continue  # the DNS-01 solver's zone list; it can only write _acme-challenge TXT records
                problems.append(f"{path}:{n}: the zone is named without wptest-a./wptest-b.: {line.strip()}")
        if "*." in text and VAR in text:
            problems.append(f"{path}:{n}: no wildcard for the test zone: {line.strip()}")
    # Each manifest that lists names lists exactly the two.
    for rel in [
        "kubernetes/apps/network/cloudflare-tunnel/app/dnsendpoint.yaml",
        "kubernetes/apps/network/cloudflare-tunnel/app/resources/config.yaml",
        "kubernetes/apps/kube-system/cilium/gateway/external.yaml",
        "kubernetes/apps/kube-system/cilium/gateway/certificate.yaml",
    ]:
        names = [m.group(0) for m in allowed.finditer((root / rel).read_text())]
        uniq = set(names)
        if uniq != HOSTS:
            problems.append(f"{rel}: must name exactly {sorted(HOSTS)} for the test zone, got {sorted(uniq)}")


def edge(root: Path, hosts: str):
    env = {"PATH": os.environ["PATH"], "WP_PUBLIC_HOSTS": hosts}
    return subprocess.run([str(root / "scripts/wp-public-edge"), "plan"], capture_output=True, text=True, env=env)


def check_edge(root: Path, problems: list[str]) -> None:
    out = edge(root, EDGE_EXAMPLE)
    if out.returncode != 0:
        problems.append(f"scripts/wp-public-edge plan failed: {out.stderr.strip()}")
        return
    plan = json.loads(out.stdout)
    prefix = '(http.host in {"wptest-a.example.com" "wptest-b.example.com"}) and '
    rules = [plan.get("http_request_firewall_custom"), plan.get("http_ratelimit")]
    if len(rules) != 2 or not all(rules):
        problems.append("scripts/wp-public-edge plan must print exactly the block rule and the rate-limit rule")
        return
    for rule in rules:
        expr = rule["expression"]
        if not expr.startswith(prefix):
            problems.append(f"edge rule {rule['ref']}: expression must start with the two-host condition: {expr[:90]}")
        hosts_in_expr = set(re.findall(r'"([^"]+\.[^"]+)"', expr.split(") and ", 1)[0]))
        if hosts_in_expr != {"wptest-a.example.com", "wptest-b.example.com"}:
            problems.append(f"edge rule {rule['ref']}: host set is {sorted(hosts_in_expr)}")
        if re.search(r"\bor\b", expr.split(") and ", 1)[0]) or "http.host" in expr.split(") and ", 1)[1]:
            problems.append(f"edge rule {rule['ref']}: the host condition must be a single guard that every path rule is ANDed with")
        if "ne " in expr or " not (http.host" in expr or "contains" in expr or "matches" in expr:
            problems.append(f"edge rule {rule['ref']}: no host negation, contains or matches")
    for bad, why in [
        ("example.com wptest-b.example.com", "apex"),
        ("www.example.com wptest-b.example.com", "www"),
        ("wptest-a.example.com wptest-b.example.com www.example.com", "third name"),
        ("wptest-a.example.com wptest-b.example.org", "two zones"),
        ("wptest-b.example.com wptest-a.example.com", "swapped"),
        ("*.example.com wptest-b.example.com", "wildcard"),
    ]:
        if edge(root, bad).returncode == 0:
            problems.append(f"scripts/wp-public-edge accepts {why} ({bad!r}); it must accept only the two exact names")


def run(root: Path) -> list[str]:
    problems: list[str] = []
    check_external_dns(root, problems)
    check_zone_names(root, problems)
    check_edge(root, problems)
    return problems


def main() -> int:
    problems = run(Path.cwd())
    for p in problems:
        print(f"FAIL {p}")
    if not problems:
        print("ok: the test zone is reachable only through wptest-a and wptest-b (external-dns, edge rules, manifests)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
