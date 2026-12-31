#!/usr/bin/env python3
"""Pre-merge check: the shared BackupRidge test zone is only ever touched through its two test hostnames.

That zone also carries a live site and mail, so nothing in this repo may be able to create, change or delete a
record or rule outside `wptest-a.<zone>` and `wptest-b.<zone>`. Static, no cluster, no secrets.

1. external-dns: the main instance must not list the zone at all. Exactly one instance (`cloudflare-dns-brtest`)
   lists it, with exactly the two exact-host filters, `upsert-only`, its own `txtOwnerId`, source `crd` only, one
   namespace, and no regex, exclude or zone-wide filter argument. Discover all external-dns charts,
   forbid overrides of the reviewed releases and reserve the test zone credentials for their intended use.
2. Cloudflare rules: `scripts/wp-public-edge plan` for example hosts must scope both expressions to the two names,
   and the script must refuse an apex, a `www` name, a third name or two zones.
3. Everything else that names the zone (DNSEndpoint, tunnel ingress, gateway listeners, certificate) lists only
   the two names, never the bare zone or a wildcard. The ClusterIssuer has a dedicated exact-name solver.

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
ISSUER_PATH = "kubernetes/apps/cert-manager/cert-manager/app/clusterissuer.yaml"
ZONE_KEY = "SECRET_CF_ZONE_ID_BRTEST"
TOKEN_KEYS = re.compile(
    r"(?:[A-Z_]*(?:CF|CLOUDFLARE)_[A-Z_]*TOKEN[A-Z_]*BRTEST|"
    r"[A-Z_]*(?:CF|CLOUDFLARE)_[A-Z_]*BRTEST[A-Z_]*TOKEN|"
    r"[A-Z_]*BRTEST[A-Z_]*(?:CF|CLOUDFLARE)_[A-Z_]*TOKEN|cloudflare-dns-brtest-secret)"
)
# The token that actually reaches the test zone is the shared external-dns one: only the two reviewed releases
# (and the ExternalSecret that creates it) may name it, so no other instance can borrow it.
SHARED_DNS_SECRET = "cloudflare-dns-secret"
SHARED_DNS_SECRET_PATHS = {f"{DNS_DIR}/{f}" for f in ("helmrelease.yaml", "helmrelease-brtest.yaml", "externalsecret.yaml")}
ACME_SECRET = "cert-manager-brtest-secret"
ACME_TOKEN = "CERT_MANAGER_BRTEST_API_TOKEN"
ISSUER_SECRET_PATH = "kubernetes/apps/cert-manager/cert-manager/app/externalsecret.yaml"
HOST_PATTERN = re.compile(r"wptest-[ab]\.\$\{" + VAR + r":-brtest\.invalid\}")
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


class Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """Read custom tags used in embedded config without dropping their contents."""


def tagged(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


Loader.add_multi_constructor("!", tagged)
Loader.add_constructor("tag:yaml.org,2002:value", Loader.construct_scalar)


def load_manifests(root: Path, problems: list[str]):
    manifests = []
    for path in sorted((root / "kubernetes").rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        text = path.read_text(errors="replace")
        if path.suffix in {".yaml", ".yml", ".json"}:
            try:
                manifests.extend((rel, doc) for doc in yaml.load_all(text, Loader=Loader) if doc is not None)
            except yaml.YAMLError as err:
                # The whole tree is parsed, so say why: an unrelated PR can trip on an old file.
                reason = " ".join(str(err).split())
                problems.append(f"{rel}: cannot parse YAML ({reason}); this check parses every YAML and JSON file under kubernetes/")
        else:
            # ConfigMap generator inputs can be arbitrary text, including scripts.
            manifests.append((rel, text))
    return manifests


def chart_is_external_dns(chart: str) -> bool:
    name = str(chart).rstrip("/").rsplit("/", 1)[-1]
    return bool(re.fullmatch(r"external-dns(?::[^/]+|@[^/]+|-[0-9][^/]*\.tgz)?", name))


def nested_documents(value, depth=0):
    """Every mapping at any depth, including documents inside a string (a ResourceSet resourcesTemplate)."""
    if depth > 40:
        return
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from nested_documents(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from nested_documents(item, depth + 1)
    elif isinstance(value, str) and "\n" in value:
        try:
            parsed = list(yaml.load_all(value, Loader=Loader))
        except yaml.YAMLError:
            return  # a template that is not plain YAML is still covered by the credential reservation
        for item in parsed:
            yield from nested_documents(item, depth + 1)


def external_dns_releases(manifests):
    manifests = [(path, nested) for path, doc in manifests for nested in nested_documents(doc)]
    sources = set()
    for _, doc in manifests:
        if not isinstance(doc, dict) or not isinstance(doc.get("metadata"), dict):
            continue
        kind = doc.get("kind")
        spec = doc.get("spec") or {}
        if (kind == "OCIRepository" and chart_is_external_dns(spec.get("url", ""))) or (
            kind == "HelmChart" and chart_is_external_dns(spec.get("chart", ""))
        ):
            sources.add((kind, doc["metadata"].get("name")))
    for path, doc in manifests:
        if not isinstance(doc, dict) or doc.get("kind") != "HelmRelease" or not isinstance(doc.get("metadata"), dict):
            continue
        name = doc["metadata"]["name"]
        spec = doc.get("spec") or {}
        ref = spec.get("chartRef") or {}
        chart = (spec.get("chart") or {}).get("spec") or {}
        if name in {MAIN_RELEASE, BRTEST_RELEASE} or chart_is_external_dns(chart.get("chart", "")) or chart_is_external_dns(ref.get("name", "")) or (
            ref.get("kind"), ref.get("name")
        ) in sources:
            yield path, doc


def check_external_dns(manifests, problems: list[str]) -> None:
    found = []
    main_found = []
    for path, d in external_dns_releases(manifests):
        spec = d.get("spec") or {}
        values = spec.get("values") or {}
        name = d["metadata"]["name"]
        for field in ("postRenderers", "valuesFrom"):
            if field in spec:
                problems.append(f"{path}: {name} must not define {field}")
        if name not in {MAIN_RELEASE, BRTEST_RELEASE}:
            if path == "kubernetes/apps/network/pihole-external-dns/app/helmrelease.yaml" and name == "pihole-external-dns":
                if values.get("provider") != {"name": "pihole"}:
                    problems.append(f"{path}: pihole external-dns must use the reviewed pihole provider")
            else:
                problems.append(f"{path}: unreviewed external-dns HelmRelease {name}")
        else:
            expected_file = "helmrelease.yaml" if name == MAIN_RELEASE else "helmrelease-brtest.yaml"
            if path != f"{DNS_DIR}/{expected_file}":
                problems.append(f"{path}: {name} must be in its reviewed app manifest")
            if spec.get("chartRef") != {"kind": "OCIRepository", "name": MAIN_RELEASE} or "chart" in spec:
                problems.append(f"{path}: {name} chartRef must be the reviewed OCIRepository")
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
    for name, matches in ((MAIN_RELEASE, main_found), (BRTEST_RELEASE, found)):
        if not matches:
            problems.append(f"{DNS_DIR}: no external-dns HelmRelease named {name}")
        elif len(matches) > 1:
            problems.append(f"{DNS_DIR}: more than one external-dns HelmRelease named {name}")
    repositories = [(path, doc) for path, doc in manifests if isinstance(doc, dict)
                    and doc.get("kind") == "OCIRepository" and doc.get("metadata", {}).get("name") == MAIN_RELEASE]
    if len(repositories) != 1 or repositories[0][0] != f"{DNS_DIR}/ocirepository.yaml" or (
        repositories[0][1].get("spec", {}).get("url") != "oci://ghcr.io/home-operations/charts-mirror/external-dns"
    ):
        problems.append(f"{DNS_DIR}: external-dns chartRef source must be the reviewed OCIRepository URL")


def scalars(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from scalars(key)
            yield from scalars(item)
    elif isinstance(value, list):
        for item in value:
            yield from scalars(item)
    elif isinstance(value, str):
        yield value


def check_zone_names(manifests, problems: list[str]) -> None:
    for path, doc in manifests:
        is_brtest = (path == f"{DNS_DIR}/helmrelease-brtest.yaml" and isinstance(doc, dict)
                     and doc.get("kind") == "HelmRelease" and doc.get("metadata", {}).get("name") == BRTEST_RELEASE)
        for value in scalars(doc):
            if VAR in value and not HOST_PATTERN.fullmatch(value):
                problems.append(f"{path}: the zone is named without an exact wptest-a./wptest-b. hostname")
            if not is_brtest and ZONE_KEY in value:
                problems.append(f"{path}: {ZONE_KEY} is reserved for {BRTEST_RELEASE}")
            if not is_brtest and (token := TOKEN_KEYS.search(value)):
                problems.append(f"{path}: {token.group()} is reserved for {BRTEST_RELEASE}")
            if SHARED_DNS_SECRET in value and path not in SHARED_DNS_SECRET_PATHS:
                problems.append(f"{path}: {SHARED_DNS_SECRET} is reserved for the two reviewed external-dns releases")
            if ACME_TOKEN in value or ACME_SECRET in value:
                if path not in {ISSUER_PATH, ISSUER_SECRET_PATH}:
                    problems.append(f"{path}: test ACME credentials are reserved for the reviewed ClusterIssuer")

    # Count only the resource fields that actually select hostnames, never comments, annotations or SNI alone.
    required = {
        "kubernetes/apps/network/cloudflare-tunnel/app/dnsendpoint.yaml": ("spec", "endpoints", "dnsName"),
        "kubernetes/apps/network/cloudflare-tunnel/app/resources/config.yaml": ("", "ingress", "hostname"),
        "kubernetes/apps/kube-system/cilium/gateway/external.yaml": ("spec", "listeners", "hostname"),
        "kubernetes/apps/kube-system/cilium/gateway/certificate.yaml": ("spec", "dnsNames", ""),
    }
    for rel, (parent, field, item_key) in required.items():
        names = []
        for path, doc in manifests:
            if path != rel or not isinstance(doc, dict):
                continue
            section = doc.get(parent, {}) if parent else doc
            for item in section.get(field) or []:
                name = item.get(item_key) if item_key else item
                if name in HOSTS:
                    names.append(name)
        if sorted(names) != sorted(HOSTS):
            problems.append(f"{rel}: must name exactly {sorted(HOSTS)} for the test zone in {field}")


def check_issuer(manifests, problems: list[str]) -> None:
    # Pin both solvers: a fallback solver without a selector would also cover the test zone.
    issuers = [doc for path, doc in manifests if path == ISSUER_PATH and isinstance(doc, dict)
               and doc.get("kind") == "ClusterIssuer" and doc.get("metadata", {}).get("name") == "letsencrypt-production"]
    if len(issuers) != 1:
        problems.append(f"{ISSUER_PATH}: expected one letsencrypt-production ClusterIssuer")
        return
    solvers = issuers[0].get("spec", {}).get("acme", {}).get("solvers") or []
    test_solver = {
        "dns01": {"cloudflare": {"apiTokenSecretRef": {"name": ACME_SECRET, "key": "API_TOKEN"}}},
        "selector": {"dnsNames": sorted(HOSTS)},
    }
    shared_solver = {
        "dns01": {"cloudflare": {"apiTokenSecretRef": {"name": "cert-manager-secret", "key": "API_TOKEN"}}},
        "selector": {"dnsZones": sorted([
            "${SECRET_DOMAIN}", "${SECRET_DOMAIN_SLEKTLY}", "${SECRET_DOMAIN_AFTERWORD}",
            "${SECRET_DOMAIN_TURVIS}", "${SECRET_DOMAIN_TOOLS:-tools.invalid}",
        ])},
    }
    # Selector ordering is immaterial, but duplicates and extra selector keys are not allowed.
    normalized = []
    for solver in solvers:
        selector = {key: sorted(value) if key in {"dnsNames", "dnsZones"} and isinstance(value, list) else value
                    for key, value in (solver.get("selector") or {}).items()}
        normalized.append({**solver, "selector": selector})
    if len(normalized) != 2 or test_solver not in normalized or shared_solver not in normalized:
        problems.append(f"{ISSUER_PATH}: expected the reviewed shared solver and dedicated test solver with exactly two selector.dnsNames and its own token")
    secrets = [doc.get("spec", {}) for path, doc in manifests if path == ISSUER_SECRET_PATH
               and isinstance(doc, dict) and doc.get("kind") == "ExternalSecret"
               and doc.get("metadata", {}).get("name") == "cert-manager-brtest"]
    if len(secrets) != 1 or secrets[0].get("target") != {
        "name": ACME_SECRET, "template": {"data": {"API_TOKEN": "{{ ." + ACME_TOKEN + " }}"}},
    }:
        problems.append(f"{ISSUER_SECRET_PATH}: dedicated test solver must use its own token key")
    for path, doc in manifests:
        if isinstance(doc, dict) and doc.get("kind") in {"ClusterIssuer", "Issuer"}:
            if (path != ISSUER_PATH or doc.get("kind") != "ClusterIssuer"
                    or doc.get("metadata", {}).get("name") != "letsencrypt-production") and any(
                VAR in value for value in scalars(doc)
            ):
                problems.append(f"{path}: only the reviewed ClusterIssuer may select the test hosts")


PATCH_FIELDS = ("patches", "patchesStrategicMerge", "patchesJson6902")


def check_patches(root: Path, manifests, problems: list[str]) -> None:
    # Kustomize target name and kind are anchored regexes. A missing selector matches all resources.
    protected = [("HelmRelease", MAIN_RELEASE, "network"), ("HelmRelease", BRTEST_RELEASE, "network"),
                 ("HelmRelease", "pihole-external-dns", "network"), ("OCIRepository", MAIN_RELEASE, "network"),
                 ("ClusterIssuer", "letsencrypt-production", None), ("ExternalSecret", "cert-manager-brtest", "cert-manager")]
    message = "{path}: {field} must not target the reviewed external-dns releases, chart or ClusterIssuer"

    def could_target(target, build_namespace):
        try:
            return any(re.fullmatch(target.get("kind") or ".*", kind) and
                       re.fullmatch(target.get("name") or ".*", name) and
                       (namespace is None or build_namespace in {None, namespace})
                       for kind, name, namespace in protected)
        except (re.error, AttributeError):
            return True  # a selector we cannot read is treated as matching everything

    def read(base: Path, ref):
        return base.parent.joinpath(ref).read_text()

    def body_lists(body):
        """Patch lists planted inside a patch body: spec.patches in a merge patch, or a JSON patch op."""
        for item in nested_documents(body):
            for field in PATCH_FIELDS:
                if isinstance(item.get(field), list):
                    yield field, item[field], item.get("targetNamespace")
            op_path = str(item.get("path", ""))
            for field in PATCH_FIELDS:
                if op_path.endswith(f"/{field}") and isinstance(item.get("value"), list):
                    yield field, item["value"], None
                if op_path.endswith(f"/{field}/-") and item.get("value") is not None:
                    yield field, [item["value"]], None

    def check_list(path, base, field, patches, namespace, depth=0):
        for patch in patches or []:
            if isinstance(patch, dict) and "target" in patch:
                targets = [patch["target"] or {}]
            else:
                # Strategic merge patches without a target use the patch object's identity.
                if isinstance(patch, dict):
                    text = patch.get("patch")
                    if text is None:
                        text = read(base, patch["path"])
                else:
                    text = patch if "\n" in patch else read(base, patch)
                targets = [{"kind": item.get("kind"), "name": item.get("metadata", {}).get("name")}
                           for item in yaml.load_all(text, Loader=Loader) if isinstance(item, dict)]
            if (path == "kubernetes/apps/actions-runners/scale-sets/app/kustomization.yaml"
                    and field == "patches" and isinstance(patch, dict) and set(patch) == {"target", "patch"}
                    and patch.get("target") == {"kind": "OCIRepository|HelmRelease"}
                    and yaml.safe_load(patch.get("patch", "")) == [
                        {"op": "add", "path": "/metadata/annotations",
                         "value": {"config.kubernetes.io/local-config": "true"}}
                    ]):
                continue  # Reviewed values-only runner sources; this patch changes only an annotation.
            if not targets or any(could_target(target, namespace) for target in targets):
                problems.append(message.format(path=path, field=field))
            # A patch body can itself carry patches (a Flux Kustomization patch that adds spec.patches to its children).
            if isinstance(patch, dict) and isinstance(patch.get("patch"), str) and depth < 5:
                try:
                    body = list(yaml.load_all(patch["patch"], Loader=Loader))
                except yaml.YAMLError:
                    continue
                for inner_field, inner, inner_ns in body_lists(body):
                    check_list(path, base, f"{field} (nested {inner_field})", inner, inner_ns, depth + 1)

    base_of = lambda path: root / path
    for path, doc in manifests:
        if not isinstance(doc, dict) or doc.get("kind") not in {"Kustomization", "Component"}:
            continue
        spec = doc.get("spec", doc)
        for field in PATCH_FIELDS:
            check_list(path, base_of(path), field, spec.get(field), spec.get("targetNamespace"))
        for replacement in spec.get("replacements") or []:
            if isinstance(replacement, dict) and "path" in replacement and "targets" not in replacement:
                replacement = yaml.safe_load(read(base_of(path), replacement["path"])) or {}
            for target in (replacement.get("targets") or []) if isinstance(replacement, dict) else []:
                select = target.get("select") if isinstance(target, dict) else None
                if could_target(select or {}, spec.get("targetNamespace")):
                    problems.append(f"{path}: replacements must not target the reviewed external-dns releases, chart or ClusterIssuer")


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
            continue
        guard, _, conditions = expr.partition(") and ")
        hosts_in_expr = set(re.findall(r'"([^"]+\.[^"]+)"', guard))
        if hosts_in_expr != {"wptest-a.example.com", "wptest-b.example.com"}:
            problems.append(f"edge rule {rule['ref']}: host set is {sorted(hosts_in_expr)}")
        if re.search(r"\bor\b", guard) or "http.host" in conditions:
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
    manifests = load_manifests(root, problems)
    check_external_dns(manifests, problems)
    check_zone_names(manifests, problems)
    check_issuer(manifests, problems)
    check_patches(root, manifests, problems)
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
