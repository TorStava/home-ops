#!/usr/bin/env python3
"""Pre-merge check: the shared BackupRidge test zone is only ever touched through its two test hostnames.

That zone also carries a live site and mail, so nothing in this repo may be able to create, change or delete a
record or rule outside `wptest-a.<zone>` and `wptest-b.<zone>`. Static, no cluster, no secrets.

1. external-dns: the main instance must not list the zone at all. Exactly one instance (`cloudflare-dns-brtest`)
   lists it, with exactly the two exact-host filters, `upsert-only`, its own `txtOwnerId`, source `crd` only, one
   namespace, and no regex, exclude or zone-wide filter argument. Discover all external-dns charts (also inside
   ResourceSets), allow only the reviewed chart sources and templated references, forbid overrides of the reviewed
   releases and reserve the test zone credentials and the shared DNS token for their intended use.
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
# The shared Cloudflare token can reach the test zone. Its Secret name is reserved to the two reviewed releases and
# the ExternalSecret that creates it; its field in the secret store is reserved to the two ExternalSecrets that read
# it today. Neither stops a new Secret that copies the token by another route on its own, so check_store_item also
# limits how an ExternalSecret may read the store item that holds it.
SHARED_DNS_SECRET = "cloudflare-dns-secret"
DNS_STORE_FIELD = "CLOUDFLARE_DNS_TOKEN"
DNS_STORE_ITEM = "cloudflare"
# A Flux ResourceSet template can compute a chart source or reference, which no static check can follow. These are
# the reviewed templated values (path, kind, field, value); any other templated chart source or reference fails.
REVIEWED_TEMPLATED = {
    ("kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml", "OCIRepository", "spec", "<< inputs.chart | toJson >>"),
    ("kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml", "HelmRelease", "chartRef.name",
     "gha-runner-scale-set-repo-<< $id >><< $suffix >>"),
}
ACME_SECRET = "cert-manager-brtest-secret"
ACME_TOKEN = "CERT_MANAGER_BRTEST_API_TOKEN"
ISSUER_SECRET_PATH = "kubernetes/apps/cert-manager/cert-manager/app/externalsecret.yaml"
HOST_PATTERN = re.compile(r"wptest-[ab]\.\$\{" + VAR + r":-brtest\.invalid\}")
BRTEST_RELEASE = "cloudflare-dns-brtest"
FORBIDDEN_ARGS = ("--regex-domain-filter", "--exclude-domains", "--regex-domain-exclusion", "--domain-filter")
MAIN_RELEASE = "cloudflare-dns"
# The only external-dns chart sources: anything else could be swapped in under a templated reference.
REVIEWED_DNS_SOURCES = {
    ("OCIRepository", MAIN_RELEASE, f"{DNS_DIR}/ocirepository.yaml"),
    ("OCIRepository", "pihole-external-dns", "kubernetes/apps/network/pihole-external-dns/app/ocirepository.yaml"),
}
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
KUSTOMIZATION_FILES = {"kustomization.yaml", "kustomization.yml", "Kustomization"}

# Credential exceptions are scoped to the reviewed resource and scalar field, including its expected value.
# None in a field path matches any list element (the release and solver checks pin their contents).
RELEASE_CREDENTIAL_FIELDS = {
    ("spec", "values", "env", None, "valueFrom", "secretKeyRef", "name"): SHARED_DNS_SECRET,
    ("spec", "values", "podAnnotations", "secret.reloader.stakater.com/reload"): SHARED_DNS_SECRET,
}
REVIEWED_CREDENTIALS = {
    (f"{DNS_DIR}/helmrelease.yaml", "HelmRelease", MAIN_RELEASE, "network"): RELEASE_CREDENTIAL_FIELDS,
    (f"{DNS_DIR}/helmrelease-brtest.yaml", "HelmRelease", BRTEST_RELEASE, "network"): {
        **RELEASE_CREDENTIAL_FIELDS,
        ("spec", "values", "extraArgs", None): ZONE_ID_ARG,
    },
    (f"{DNS_DIR}/externalsecret.yaml", "ExternalSecret", MAIN_RELEASE, "network"): {
        ("spec", "target", "name"): SHARED_DNS_SECRET,
        ("spec", "target", "template", "data", "CF_API_TOKEN"): "{{ ." + DNS_STORE_FIELD + " }}",
    },
    (ISSUER_SECRET_PATH, "ExternalSecret", "cert-manager", "cert-manager"): {
        ("spec", "target", "template", "data", "API_TOKEN"): "{{ ." + DNS_STORE_FIELD + " }}",
    },
    (ISSUER_SECRET_PATH, "ExternalSecret", "cert-manager-brtest", "cert-manager"): {
        ("spec", "target", "name"): ACME_SECRET,
        ("spec", "target", "template", "data", "API_TOKEN"): "{{ ." + ACME_TOKEN + " }}",
    },
    (ISSUER_PATH, "ClusterIssuer", "letsencrypt-production", None): {
        ("spec", "acme", "solvers", None, "dns01", "cloudflare", "apiTokenSecretRef", "name"): ACME_SECRET,
    },
}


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
        if path.suffix in {".yaml", ".yml", ".json"} or path.name in KUSTOMIZATION_FILES:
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


TEMPLATE_LINE = re.compile(r"\s*(?:<<.*?>>\s*)+")


# The one reviewed ResourceSet may use action-only lines that only steer the template (control flow and variable
# assignments, trimmed with `<<-`). They emit nothing. Any other action-only line, in any other template, can
# supply a whole field or document (it is dropped before parsing), so it is refused.
REVIEWED_ACTION_LINE_PATH = "kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml"
STEERING_ACTION = re.compile(r"<<-?\s+(?:(?:if|else|end|range)\b|\$\w+\s*:?=)[^<>]*>>")


def unreviewed_action_lines(path, text):
    """Action-only lines of a resourcesTemplate that the reviewed runner template does not own."""
    for line in text.splitlines():
        if TEMPLATE_LINE.fullmatch(line):
            actions = re.findall(r"<<.*?>>", line)
            if path == REVIEWED_ACTION_LINE_PATH and all(STEERING_ACTION.fullmatch(a) for a in actions):
                continue
            yield line.strip()


def ambiguous_chart_selection(node):
    """Reject duplicate keys in a resource's chart selection after dropping template actions."""
    if isinstance(node, yaml.SequenceNode):
        return any(ambiguous_chart_selection(item) for item in node.value)
    if not isinstance(node, yaml.MappingNode):
        return False
    pairs = [(key.value, value) for key, value in node.value if isinstance(key, yaml.ScalarNode)]
    fields = dict(pairs)
    if "kind" in fields and "metadata" in fields:
        kinds = [value.value for key, value in pairs if key == "kind" and isinstance(value, yaml.ScalarNode)]
        if len(kinds) > 1:
            return True
        if any(kind in {"HelmRelease", "OCIRepository", "HelmChart"} for kind in kinds):
            # The runner template has mutually exclusive workload values. Only its resource header and chart
            # selection mappings must have unique keys; values may legitimately differ between branches.
            def duplicates_at(mapping_node, children):
                if not isinstance(mapping_node, yaml.MappingNode):
                    return False
                keys = [key.value for key, _ in mapping_node.value if isinstance(key, yaml.ScalarNode)]
                return len(keys) != len(set(keys)) or any(
                    duplicates_at(value, children[key.value])
                    for key, value in mapping_node.value
                    if isinstance(key, yaml.ScalarNode) and key.value in children
                )

            if duplicates_at(node, {"spec": {"chartRef": {}, "chart": {"spec": {"sourceRef": {}}}, "sourceRef": {}}}):
                return True
    return any(ambiguous_chart_selection(value) for _, value in pairs)


def template_documents(text):
    """Read template documents with action-only lines dropped, rejecting ambiguous chart selections."""
    cleaned = "\n".join(line for line in text.splitlines() if not TEMPLATE_LINE.fullmatch(line)) if "<<" in text else text
    try:
        if any(ambiguous_chart_selection(node) for node in yaml.compose_all(cleaned, Loader=Loader)):
            return None
        return list(yaml.load_all(cleaned, Loader=Loader))
    except yaml.YAMLError:
        return None


def nested_documents(value, depth=0):
    """Every mapping at any depth, including documents inside a string (a ResourceSet resourcesTemplate)."""
    if depth > 40:
        return
    if isinstance(value, dict):
        yield value
        for key, item in value.items():
            if key == "resourcesTemplate" and isinstance(item, str):
                for resource in template_documents(item) or []:
                    yield from nested_documents(resource, depth + 1)
            else:
                yield from nested_documents(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from nested_documents(item, depth + 1)
    elif isinstance(value, str) and "\n" in value:
        # A resourcesTemplate that cannot be read at all fails in check_templates.
        for item in template_documents(value) or []:
            yield from nested_documents(item, depth + 1)


def mapping(value):
    return value if isinstance(value, dict) else {}


NULLED = "<< a template action line was dropped here >>"


def chart_fields(doc):
    """(field, value) for every field of a chart source or HelmRelease that picks the chart."""
    # A key that is present but null lost its value to a dropped action-only line: treat it as templated.
    def get(node, key, default=""):
        node = mapping(node)
        if key in node and node[key] is None:
            return NULLED
        return node.get(key, default)

    kind, spec = str(doc.get("kind")), get(doc, "spec", None)
    if kind in {"OCIRepository", "HelmChart", "HelmRelease"} and not isinstance(spec, dict):
        yield "spec", spec
    spec = mapping(spec)
    if kind == "OCIRepository":
        yield "url", get(spec, "url")
    elif kind == "HelmChart":
        yield "chart", get(spec, "chart")
        ref = get(spec, "sourceRef", None)
        yield "sourceRef", ref if not isinstance(ref, dict) else ""
        yield "sourceRef.name", get(ref, "name")
    elif kind == "HelmRelease":
        ref = get(spec, "chartRef", None)
        yield "chartRef", ref if not isinstance(ref, dict) else ""
        yield "chartRef.kind", get(ref, "kind")
        yield "chartRef.name", get(ref, "name")
        chart = get(spec, "chart", None)
        yield "chart", chart if not isinstance(chart, dict) else ""
        chart = get(chart, "spec", None)
        yield "chart.spec", chart if not isinstance(chart, dict) else ""
        yield "chart.spec.chart", get(chart, "chart")
        ref = get(chart, "sourceRef", None)
        yield "chart.spec.sourceRef", ref if not isinstance(ref, dict) else ""
        yield "chart.spec.sourceRef.name", get(ref, "name")


def flat(manifests):
    return [(path, nested) for path, doc in manifests for nested in nested_documents(doc)
            if isinstance(nested.get("metadata"), dict)]


def external_dns_sources(manifests):
    for path, doc in flat(manifests):
        spec = mapping(doc.get("spec"))
        if (doc.get("kind") == "OCIRepository" and chart_is_external_dns(spec.get("url", ""))) or (
            doc.get("kind") == "HelmChart" and chart_is_external_dns(spec.get("chart", ""))
        ):
            yield path, doc


def external_dns_releases(manifests):
    sources = {(doc["kind"], doc["metadata"].get("name")) for _, doc in external_dns_sources(manifests)}
    for path, doc in flat(manifests):
        if doc.get("kind") != "HelmRelease":
            continue
        name = doc["metadata"].get("name")
        spec = mapping(doc.get("spec"))
        ref = mapping(spec.get("chartRef"))
        chart = mapping(mapping(spec.get("chart")).get("spec"))
        if name in {MAIN_RELEASE, BRTEST_RELEASE} or chart_is_external_dns(chart.get("chart", "")) or chart_is_external_dns(ref.get("name", "")) or (
            ref.get("kind"), ref.get("name")
        ) in sources:
            yield path, doc


def check_templates(manifests, problems: list[str]) -> None:
    """A templated chart source or reference can resolve to external-dns: allow only the reviewed ones."""
    for path, doc in manifests:
        for item in nested_documents(doc):
            text = item.get("resourcesTemplate")
            if isinstance(text, str) and template_documents(text) is None:
                problems.append(f"{path}: a resourcesTemplate this check cannot read (it must be YAML with unambiguous chart selections once its `<< >>` action-only lines are dropped)")
            if isinstance(text, str):
                for line in unreviewed_action_lines(path, text):
                    problems.append(f"{path}: a resourcesTemplate has an action-only line ({line[:60]!r}); it could supply a field or document this check cannot see, and only the reviewed runner template may have such lines")
                for tdoc in template_documents(text) or []:
                    if tdoc is None:
                        continue
                    if not isinstance(tdoc, dict) or any(not tdoc.get(k) for k in ("kind", "apiVersion", "metadata")):
                        problems.append(f"{path}: a resourcesTemplate document must have kind, apiVersion and metadata set once parsed")
    for path, doc in flat(manifests):
        for field in ("kind", "apiVersion"):
            if "<<" in str(doc.get(field, "")):
                problems.append(f"{path}: a resource {field} is templated ({str(doc[field])[:60]!r}); its chart checks cannot be applied")
        for field, value in chart_fields(doc):
            if (value and not isinstance(value, str)) or "<<" in str(value):
                if not isinstance(value, str) or (path, doc["kind"], field, value) not in REVIEWED_TEMPLATED:
                    problems.append(f"{path}: {doc['kind']} {field} is templated ({str(value)[:60]!r}); only the reviewed templated chart sources and references are allowed")
    for path, doc in external_dns_sources(manifests):
        if (doc["kind"], doc["metadata"].get("name"), path) not in REVIEWED_DNS_SOURCES:
            problems.append(f"{path}: unreviewed external-dns chart source {doc['kind']} {doc['metadata'].get('name')}")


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


def scalar_fields(value, field=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from scalar_fields(key, field + ("<key>",))
            yield from scalar_fields(item, field + (key,))
    elif isinstance(value, list):
        for item in value:
            yield from scalar_fields(item, field + (None,))
    elif isinstance(value, str):
        yield field, value


def scalars(value):
    return (scalar for _, scalar in scalar_fields(value))


def check_zone_names(manifests, problems: list[str]) -> None:
    for path, doc in manifests:
        metadata = mapping(mapping(doc).get("metadata"))
        reviewed = {}
        for (rel, kind, name, namespace), fields in REVIEWED_CREDENTIALS.items():
            if (path == rel and mapping(doc).get("kind") == kind and metadata.get("name") == name
                    and metadata.get("namespace") in (None, namespace)):
                reviewed = fields
                break
        for field, value in scalar_fields(doc):
            if VAR in value and not HOST_PATTERN.fullmatch(value):
                problems.append(f"{path}: the zone is named without an exact wptest-a./wptest-b. hostname")
            if reviewed.get(field) == value:
                continue
            if ZONE_KEY in value:
                problems.append(f"{path}: {ZONE_KEY} is reserved for {BRTEST_RELEASE}")
            if token := TOKEN_KEYS.search(value):
                problems.append(f"{path}: {token.group()} is reserved for {BRTEST_RELEASE}")
            if DNS_STORE_FIELD in value:
                problems.append(f"{path}: {DNS_STORE_FIELD} is reserved for the two reviewed ExternalSecrets that read it")
            if SHARED_DNS_SECRET in value:
                problems.append(f"{path}: {SHARED_DNS_SECRET} is reserved for the two reviewed external-dns releases")
            if ACME_TOKEN in value or ACME_SECRET in value:
                problems.append(f"{path}: test ACME credentials are reserved for the reviewed ClusterIssuer")

    # Count only the resource fields that actually select hostnames, never comments, annotations or SNI alone.
    required = {
        "kubernetes/apps/network/cloudflare-tunnel/app/dnsendpoint.yaml": ("DNSEndpoint", "wp-public", "spec", "endpoints", "dnsName"),
        "kubernetes/apps/network/cloudflare-tunnel/app/resources/config.yaml": (None, None, "", "ingress", "hostname"),
        "kubernetes/apps/kube-system/cilium/gateway/external.yaml": ("Gateway", "external", "spec", "listeners", "hostname"),
        "kubernetes/apps/kube-system/cilium/gateway/certificate.yaml": ("Certificate", "wptest-production", "spec", "dnsNames", ""),
    }
    for rel, (kind, resource_name, parent, field, item_key) in required.items():
        docs = [doc for path, doc in manifests if path == rel and isinstance(doc, dict)
                and doc.get("kind") == kind and mapping(doc.get("metadata")).get("name") == resource_name]
        names = []
        for doc in docs:
            section = doc.get(parent, {}) if parent else doc
            for item in section.get(field) or []:
                name = item.get(item_key) if item_key else item
                if name in HOSTS:
                    names.append(name)
        if len(docs) != 1 or sorted(names) != sorted(HOSTS):
            problems.append(f"{rel}: must name exactly {sorted(HOSTS)} for the test zone in {field}")


# In an ExternalSecret template, only `.NAME` field reads and plain functions: `index`, `range`, `$` or a bare `.`
# could read the shared DNS token without naming it.
TEMPLATE_ACTION = re.compile(r"\{\{(.*?)\}\}", re.S)
UNSAFE_TEMPLATE = re.compile(r"\b(?:index|range|with|template|include|define|block|get|pick|values|keys|toYaml|toJson\s+\.)\b|\$|\.(?![A-Za-z_])")


def check_store_item(manifests, problems: list[str]) -> None:
    """The store item that holds the shared DNS token may reach a Secret only through named template fields."""
    for path, doc in manifests:
        for item in nested_documents(doc):
            if str(item.get("kind")) not in {"ExternalSecret", "ClusterExternalSecret"}:
                continue
            spec = mapping(item.get("spec"))
            spec = mapping(spec.get("externalSecretSpec")) if item["kind"] == "ClusterExternalSecret" else spec
            data_from = spec.get("dataFrom") if isinstance(spec.get("dataFrom"), list) else []
            data = spec.get("data") if isinstance(spec.get("data"), list) else []
            name = mapping(item.get("metadata")).get("name")
            if any(isinstance(d, dict) and "find" in d for d in data_from):
                problems.append(f"{path}: ExternalSecret {name} must not use dataFrom.find (it can select the {DNS_STORE_ITEM!r} store item)")
            if any(mapping(mapping(d).get("remoteRef")).get("key") == DNS_STORE_ITEM for d in data):
                problems.append(f"{path}: ExternalSecret {name} must not read the {DNS_STORE_ITEM!r} store item through data.remoteRef (the provider returns the whole item)")
            extracts = [mapping(d) for d in data_from if mapping(mapping(d).get("extract")).get("key") == DNS_STORE_ITEM]
            if not extracts:
                continue
            template = mapping(mapping(spec.get("target")).get("template"))
            fields = template.get("data")
            why = []
            if any("rewrite" in d for d in extracts):
                why.append("no rewrite")
            if "templateFrom" in template or template.get("mergePolicy", "Replace") != "Replace":
                why.append("no templateFrom or merge policy")
            if not isinstance(fields, dict) or not fields:
                why.append("a template.data that names its fields")
            else:
                for value in fields.values():
                    for action in TEMPLATE_ACTION.findall(str(value)):
                        if UNSAFE_TEMPLATE.search(action):
                            why.append(f"only .NAME reads in template.data, got {{{{{action.strip()[:40]}}}}}")
            if why:
                problems.append(f"{path}: ExternalSecret {name} extracts the {DNS_STORE_ITEM!r} store item, so it needs {', '.join(why)}")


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
    } or secrets[0].get("secretStoreRef") != {
        "kind": "ClusterSecretStore", "name": "bitwarden",
    } or secrets[0].get("dataFrom") != [{"extract": {"key": DNS_STORE_ITEM}}] or secrets[0].get("data"):
        problems.append(f"{ISSUER_SECRET_PATH}: dedicated test solver must use its own token key and reviewed store extraction")
    for path, doc in flat(manifests):
        if str(doc.get("kind")) in {"ClusterIssuer", "Issuer"}:
            if doc is not issuers[0] and any(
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
        # A file we cannot read gives no target, which is treated as matching everything.
        try:
            return base.parent.joinpath(str(ref)).read_text()
        except OSError:
            return ""

    def body_lists(body):
        """Patch lists planted inside a patch body: spec.patches in a merge patch, or a JSON patch op."""
        for item in nested_documents(body):
            for field in PATCH_FIELDS:
                if isinstance(item.get(field), list):
                    yield field, item[field], item.get("targetNamespace")
            op_path = str(item.get("path", ""))
            value = item.get("value")
            for field in PATCH_FIELDS:
                if op_path.endswith(f"/{field}") and isinstance(value, list):
                    yield field, value, None
                # One element: appended (/-) or set at an index (/0), as a single patch.
                if re.search(rf"/{field}/(?:\d+|-)$", op_path) and value is not None:
                    yield field, [value], None

    def check_list(path, base, field, patches, namespace, depth=0):
        if depth > 5:
            problems.append(message.format(path=path, field=field))
            return
        for patch in patches or []:
            if isinstance(patch, dict):
                text = patch.get("patch")
                if text is None:
                    text = read(base, patch.get("path", ""))
            else:
                text = patch if "\n" in patch else read(base, patch)
            try:
                body = list(yaml.load_all(text, Loader=Loader))
            except (yaml.YAMLError, TypeError, AttributeError):
                problems.append(message.format(path=path, field=field))
                continue
            if isinstance(patch, dict) and "target" in patch:
                targets = [patch["target"] or {}]
            else:
                # Strategic merge patches without a target use the patch object's identity.
                targets = [{"kind": item.get("kind"), "name": item.get("metadata", {}).get("name")}
                           for item in body if isinstance(item, dict)]
            if (path == "kubernetes/apps/actions-runners/scale-sets/app/kustomization.yaml"
                    and field == "patches" and isinstance(patch, dict) and set(patch) == {"target", "patch"}
                    and patch.get("target") == {"kind": "OCIRepository|HelmRelease"}
                    and yaml.safe_load(patch.get("patch", "")) == [
                        {"op": "add", "path": "/metadata/annotations",
                         "value": {"config.kubernetes.io/local-config": "true"}}
                    ]):
                continue  # Reviewed values-only runner sources; this patch changes only an annotation.
            if not body or not targets or any(could_target(target, namespace) for target in targets):
                problems.append(message.format(path=path, field=field))
            # A patch body can itself carry patches (a Flux Kustomization patch that adds spec.patches to its children).
            for inner_field, inner, inner_ns in body_lists(body):
                check_list(path, base, f"{field} (nested {inner_field})", inner, inner_ns, depth + 1)

    def replacements(base, entries):
        """Inline replacements, and the ones in a replacements file (Kustomize takes a list or a single object)."""
        for replacement in entries if isinstance(entries, list) else [entries]:
            if isinstance(replacement, dict) and "path" in replacement and "targets" not in replacement:
                loaded = yaml.load(read(base, replacement["path"]), Loader=Loader)
                loaded = loaded if isinstance(loaded, list) else [loaded]
                for item in loaded:
                    # A shape we cannot read is treated as targeting everything.
                    yield item if isinstance(item, dict) and isinstance(item.get("targets"), list) else {"targets": [{}]}
            elif isinstance(replacement, dict):
                yield replacement

    base_of = lambda path: root / path
    # Every Kustomization or Component at any depth: a ResourceSet's resources or resourcesTemplate can hold a
    # Flux Kustomization with its own patches.
    for path, top, doc in ((path, top, item) for path, top in manifests for item in nested_documents(top)):
        if (str(doc.get("kind")) not in {"Kustomization", "Component"}
                and not (doc is top and Path(path).name in KUSTOMIZATION_FILES)):
            continue
        spec = doc.get("spec", doc)
        if not isinstance(spec, dict):
            continue
        for field in PATCH_FIELDS:
            check_list(path, base_of(path), field, spec.get(field), spec.get("targetNamespace"))
        for replacement in replacements(base_of(path), spec.get("replacements") or []):
            for target in replacement.get("targets") or []:
                select = target.get("select") if isinstance(target, dict) else None
                if could_target(select or {}, spec.get("targetNamespace")):
                    problems.append(f"{path}: replacements must not target the reviewed external-dns releases, chart or ClusterIssuer")


def edge(root: Path, hosts: str):
    env = {"PATH": os.environ["PATH"], "WP_PUBLIC_HOSTS": hosts}
    return subprocess.run([str(root / "scripts/wp-public-edge"), "plan"], capture_output=True, text=True, env=env)


def has_unguarded_disjunction(conditions: str) -> bool:
    # Ignore quoted path literals and track grouping, including function calls.
    depth = 0
    for token in re.findall(r'"(?:\\.|[^"\\])*"|[()]|\b(?:or|xor)\b|\|\||\^\^', conditions):
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0 and token in {"or", "xor", "||", "^^"}:
            return True
        if depth < 0:
            return True
    return depth != 0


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
        if re.search(r"\bor\b", guard) or "http.host" in conditions or has_unguarded_disjunction(conditions):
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
    check_templates(manifests, problems)
    check_store_item(manifests, problems)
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
