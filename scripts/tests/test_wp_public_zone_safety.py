"""The zone-safety check must pass on the repo and fail when any fence is loosened."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("zone_safety", ROOT / "scripts/check-wp-public-zone-safety.py")
zs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zs)

DNS = "kubernetes/apps/network/cloudflare-dns/app"
BR = "helmrelease-brtest.yaml"
HOST_A = 'wptest-a.${SECRET_DOMAIN_BRTEST:-brtest.invalid}'


@pytest.fixture
def tree(tmp_path):
    for rel in ["kubernetes/apps/network", "kubernetes/apps/kube-system", "kubernetes/apps/cert-manager"]:
        shutil.copytree(ROOT / rel, tmp_path / rel)
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/wp-public-edge", tmp_path / "scripts/wp-public-edge")
    return tmp_path


def edit(tree, rel, old, new):
    p = tree / rel
    text = p.read_text()
    assert old in text, (rel, old)
    p.write_text(text.replace(old, new))


def problems(tree):
    return zs.run(tree)


def test_repo_passes():
    assert zs.run(ROOT) == []


@pytest.mark.parametrize(
    "old,new,needle",
    [
        (f'- "{HOST_A}"', '- "${SECRET_DOMAIN_BRTEST:-brtest.invalid}"', "domainFilters"),
        ("policy: upsert-only", "policy: sync", "upsert-only"),
        ("txtOwnerId: brtest", "txtOwnerId: default", "txtOwnerId"),
        ('sources: ["crd"]', 'sources: ["crd", "gateway-httproute"]', "sources"),
        ("      - --namespace=network\n", "", "--namespace"),
        ("      - --namespace=network\n", "      - --namespace=network\n      - --regex-domain-filter=.*\n", "regex-domain-filter"),
        ("      - --namespace=network\n", "      - --namespace=network\n      - --exclude-domains=mail\n", "exclude-domains"),
        ("      - --namespace=network\n", "      - --namespace=network\n      - --policy=sync\n", "--policy=sync"),
        ("      - --namespace=network\n", "      - --namespace=network\n      - --txt-owner-id=default\n", "--txt-owner-id=default"),
        ("      - --namespace=network\n", "      - --namespace=network\n      - --source=service\n", "--source=service"),
        ("      - --namespace=network\n", "      - --namespace=\n", "--namespace="),
        ("      - --namespace=network\n", "      - --namespace=network\n      - --managed-record-types=MX\n", "managed-record-types"),
        (
            "    env:\n",
            "    env:\n      - name: EXTERNAL_DNS_REGEX_DOMAIN_FILTER\n        value: \".*\"\n",
            "EXTERNAL_DNS_REGEX_DOMAIN_FILTER",
        ),
        ("    txtOwnerId: brtest\n", "    txtOwnerId: brtest\n    managedRecordTypes: [MX, TXT, A, CNAME]\n", "values keys"),
        ("    txtOwnerId: brtest\n", "    txtOwnerId: brtest\n    registry: noop\n", "values keys"),
        ("    txtPrefix: k8s.\n", "    txtPrefix: x-\n", "txtPrefix"),
        ("txtOwnerId: brtest", "txtOwnerId: other", "txtOwnerId"),
        ("      - --zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST:-invalid}\n", "", "zone-id-filter"),
        ("--zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST:-invalid}", "--zone-id-filter=0123456789abcdef", "zone-id-filter"),
        (
            "      - --zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST:-invalid}\n",
            "      - --zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST:-invalid}\n      - --zone-id-filter=${SECRET_CF_ZONE_ID_BRTEST:-invalid}\n",
            "zone-id-filter",
        ),
    ],
)
def test_loosening_the_brtest_instance_fails(tree, old, new, needle):
    edit(tree, f"{DNS}/{BR}", old, new)
    assert any(needle in p for p in problems(tree)), problems(tree)


def test_a_third_filter_fails(tree):
    edit(tree, f"{DNS}/{BR}", f'      - "{HOST_A}"\n', f'      - "{HOST_A}"\n      - "www.${{SECRET_DOMAIN_BRTEST:-brtest.invalid}}"\n')
    assert any("domainFilters" in p for p in problems(tree))


def test_the_main_instance_listing_the_zone_fails(tree):
    edit(tree, f"{DNS}/helmrelease.yaml", '      - "${SECRET_DOMAIN_TURVIS}"\n',
         '      - "${SECRET_DOMAIN_TURVIS}"\n      - "${SECRET_DOMAIN_BRTEST:-brtest.invalid}"\n')
    assert any("must not list the test zone" in p for p in problems(tree))


def _main_filters_block(tree):
    text = (tree / DNS / "helmrelease.yaml").read_text()
    a = text.index("    domainFilters:\n")
    b = text.index("    serviceMonitor:")
    return text[a:b]


def test_the_main_instance_without_filters_fails(tree):
    edit(tree, f"{DNS}/helmrelease.yaml", _main_filters_block(tree), "")
    assert any("reviewed non-empty zone list" in p for p in problems(tree)), problems(tree)


def test_the_main_instance_with_empty_filters_fails(tree):
    edit(tree, f"{DNS}/helmrelease.yaml", _main_filters_block(tree), "    domainFilters: []\n")
    assert any("reviewed non-empty zone list" in p for p in problems(tree)), problems(tree)


def test_the_main_instance_losing_a_filter_fails(tree):
    edit(tree, f"{DNS}/helmrelease.yaml", '      - "${SECRET_DOMAIN_TURVIS}"\n', "")
    assert any("reviewed non-empty zone list" in p for p in problems(tree))


@pytest.mark.parametrize(
    "field,change",
    [
        ("extraArgs", lambda args: args + ["--regex-domain-filter=.*"]),
        ("extraArgs", lambda args: args + ["--zone-id-filter=example-id"]),
        ("extraArgs", lambda args: [a for a in args if a != "--gateway-name=external"]),
        ("env", lambda env: env + [{"name": "EXTERNAL_DNS_REGEX_DOMAIN_FILTER", "value": ".*"}]),
    ],
)
def test_the_main_instance_args_and_env_are_pinned(tree, field, change):
    path = tree / DNS / "helmrelease.yaml"
    release = yaml.safe_load(path.read_text())
    values = release["spec"]["values"]
    values[field] = change(values[field])
    path.write_text(yaml.safe_dump(release))
    failures = problems(tree)
    assert failures and all(f"cloudflare-dns {field}" in p for p in failures), failures


def test_the_main_instance_without_filters_and_owner_fails(tree):
    edit(tree, f"{DNS}/helmrelease.yaml", _main_filters_block(tree), "")
    edit(tree, f"{DNS}/helmrelease.yaml", "    txtOwnerId: default\n", "")
    assert any("reviewed non-empty zone list" in p for p in problems(tree)), problems(tree)


def test_renaming_the_main_instance_fails(tree):
    edit(tree, f"{DNS}/helmrelease.yaml", "name: &app cloudflare-dns\n", "name: &app cloudflare-dns-x\n")
    assert any("no external-dns HelmRelease named cloudflare-dns" in p for p in problems(tree)), problems(tree)


def test_a_new_main_instance_values_key_fails(tree):
    edit(tree, f"{DNS}/helmrelease.yaml", "    txtOwnerId: default\n", "    txtOwnerId: default\n    excludeDomains: [mail.example.com]\n")
    assert any("values keys" in p for p in problems(tree)), problems(tree)


def test_missing_brtest_instance_fails(tree):
    (tree / DNS / BR).unlink()
    assert any("no external-dns HelmRelease" in p for p in problems(tree))


@pytest.mark.parametrize(
    "rel,old,new",
    [
        ("kubernetes/apps/network/cloudflare-tunnel/app/dnsendpoint.yaml", f"wptest-b.${{SECRET_DOMAIN_BRTEST:-brtest.invalid}}", "${SECRET_DOMAIN_BRTEST:-brtest.invalid}"),
        ("kubernetes/apps/kube-system/cilium/gateway/certificate.yaml", f"wptest-a.${{SECRET_DOMAIN_BRTEST:-brtest.invalid}}", "*.${SECRET_DOMAIN_BRTEST:-brtest.invalid}"),
        ("kubernetes/apps/kube-system/cilium/gateway/external.yaml", f'hostname: "{HOST_A}"', 'hostname: "*.${SECRET_DOMAIN_BRTEST:-brtest.invalid}"'),
    ],
)
def test_bare_or_wildcard_zone_names_fail(tree, rel, old, new):
    edit(tree, rel, old, new)
    assert problems(tree)


def test_an_edge_rule_without_the_host_guard_fails(tree):
    text = (tree / "scripts/wp-public-edge").read_text()
    assert "(http.host in {" in text
    (tree / "scripts/wp-public-edge").write_text(text.replace("(http.host in {", "(http.host ne {", 1))
    assert any("edge rule" in p for p in problems(tree))


def test_checker_detects_edge_script_accepting_only_the_apex_regression(tree, monkeypatch):
    # Mutate just the apex case at the checker boundary. All other calls still execute the real script.
    real_edge = zs.edge

    def edge_with_apex(root, hosts):
        if hosts == "example.com wptest-b.example.com":
            return real_edge(root, zs.EDGE_EXAMPLE)
        return real_edge(root, hosts)

    monkeypatch.setattr(zs, "edge", edge_with_apex)
    failures = problems(tree)
    assert len(failures) == 1 and "accepts apex" in failures[0], failures


ISSUER = "kubernetes/apps/cert-manager/cert-manager/app/clusterissuer.yaml"
HOST_B = HOST_A.replace("wptest-a", "wptest-b")
ZONE = "${SECRET_DOMAIN_BRTEST:-brtest.invalid}"


def add_yaml(tree, rel, obj):
    path = tree / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(obj))


@pytest.mark.parametrize("chart", [
    {"chart": {"spec": {"chart": "external-dns"}}},
    {"chartRef": {"kind": "OCIRepository", "name": "renamed-chart"}},
])
def test_unreviewed_external_dns_chart_outside_dns_dir_fails(tree, chart):
    add_yaml(tree, "kubernetes/apps/default/other/chart.yaml", {
        "kind": "OCIRepository", "metadata": {"name": "renamed-chart"},
        "spec": {"url": "oci://example.com/charts/external-dns"},
    })
    add_yaml(tree, "kubernetes/apps/default/other/release.yaml", {
        "kind": "HelmRelease", "metadata": {"name": "another-dns"}, "spec": chart,
    })
    assert any("another-dns" in p for p in problems(tree))


@pytest.mark.parametrize("key", ["SECRET_CF_ZONE_ID_BRTEST", "CLOUDFLARE_DNS_TOKEN_BRTEST", "cloudflare-dns-brtest-secret"])
@pytest.mark.parametrize("suffix", ["yaml", "conf"])
def test_brtest_credentials_outside_release_fail(tree, key, suffix):
    rel = f"kubernetes/apps/default/other/config.{suffix}"
    path = tree / rel
    path.parent.mkdir(parents=True)
    path.write_text(f'entry: "{key}"\n')
    assert any(rel in p and key in p for p in problems(tree))


@pytest.mark.parametrize("release", ["helmrelease.yaml", BR])
@pytest.mark.parametrize("field,value", [
    ("postRenderers", [{"kustomize": {"patches": []}}]),
    ("valuesFrom", [{"kind": "ConfigMap", "name": "overrides"}]),
    ("chartRef", {"kind": "OCIRepository", "name": "other"}),
])
def test_release_override_fails(tree, release, field, value):
    path = tree / DNS / release
    doc = yaml.safe_load(path.read_text())
    doc["spec"][field] = value
    path.write_text(yaml.safe_dump(doc))
    assert any(field in p for p in problems(tree))


@pytest.mark.parametrize("target", [{"kind": "HelmRelease"}, {"name": "cloudflare-dns.*"}])
def test_kustomization_patch_to_release_fails(tree, target):
    rel = "kubernetes/apps/network/cloudflare-dns/app/kustomization.yaml"
    path = tree / rel
    doc = yaml.safe_load(path.read_text())
    doc["patches"] = [{"target": target, "patch": "- op: remove\n  path: /spec/values/domainFilters"}]
    path.write_text(yaml.safe_dump(doc))
    assert any(rel in p and "patches" in p for p in problems(tree))


@pytest.mark.parametrize("value", [f"admin-{HOST_A}", f"{HOST_A}.example.com", f"prefix#{ZONE}"])
def test_zone_reference_must_be_exact_host(tree, value):
    rel = "kubernetes/apps/default/other/config.yaml"
    add_yaml(tree, rel, {"data": {"host": value}})
    assert any(rel in p for p in problems(tree))


def test_yaml_comments_do_not_count_as_zone_references(tree):
    rel = "kubernetes/apps/network/comment.yaml"
    (tree / rel).write_text(f"hostname: {HOST_A} # {ZONE}\n")
    assert problems(tree) == []


def test_clusterissuer_exemption_cannot_be_used_elsewhere(tree):
    rel = "kubernetes/apps/network/clusterissuer.yaml"
    add_yaml(tree, rel, {"data": {"host": ZONE}})
    assert any(rel in p for p in problems(tree))


def test_real_clusterissuer_exempts_no_other_fields(tree):
    with (tree / ISSUER).open("a") as f:
        f.write(f"\n---\nkind: ConfigMap\ndata:\n  host: '{ZONE}'\n")
    assert any(ISSUER in p and "zone is named" in p for p in problems(tree))


@pytest.mark.parametrize("selector", [
    {"dnsZones": [ZONE]},
    {"dnsNames": [HOST_A]},
    {"dnsNames": [HOST_A, HOST_B], "dnsZones": [ZONE]},
    {},
])
def test_issuer_solver_selector_is_pinned(tree, selector):
    path = tree / ISSUER
    docs = list(yaml.safe_load_all(path.read_text()))
    docs[0]["spec"]["acme"]["solvers"][1]["selector"] = selector
    path.write_text(yaml.safe_dump_all(docs))
    assert any(ISSUER in p and "selector.dnsNames" in p for p in problems(tree))


def test_issuer_cannot_fall_back_to_unrestricted_shared_solver(tree):
    path = tree / ISSUER
    docs = list(yaml.safe_load_all(path.read_text()))
    del docs[0]["spec"]["acme"]["solvers"][0]["selector"]
    path.write_text(yaml.safe_dump_all(docs))
    assert any(ISSUER in p and "reviewed shared solver" in p for p in problems(tree))


def test_issuer_must_use_dedicated_token(tree):
    edit(tree, ISSUER, "name: cert-manager-brtest-secret", "name: cert-manager-secret")
    assert any(ISSUER in p and "its own token" in p for p in problems(tree))


def test_required_hosts_in_comments_do_not_count(tree):
    rel = "kubernetes/apps/kube-system/cilium/gateway/certificate.yaml"
    edit(tree, rel, f'dnsNames: ["{HOST_A}", "{HOST_B}"]', f'dnsNames: ["{HOST_A}"] # {HOST_B}')
    assert any(rel in p and "must name exactly" in p for p in problems(tree))


def test_chart_source_url_is_pinned(tree):
    rel = f"{DNS}/ocirepository.yaml"
    doc = yaml.safe_load((tree / rel).read_text())
    doc["spec"]["url"] = "oci://example.com/charts/other"
    add_yaml(tree, rel, doc)
    assert any("chartRef source" in p for p in problems(tree))


def test_helmchart_ref_is_discovered(tree):
    add_yaml(tree, "kubernetes/apps/default/other/chart.yaml", {
        "kind": "HelmChart", "metadata": {"name": "renamed-chart"},
        "spec": {"chart": "external-dns"},
    })
    add_yaml(tree, "kubernetes/apps/default/other/release.yaml", {
        "kind": "HelmRelease", "metadata": {"name": "another-dns"},
        "spec": {"chartRef": {"kind": "HelmChart", "name": "renamed-chart"}},
    })
    assert any("another-dns" in p for p in problems(tree))


def test_legacy_strategic_merge_patch_is_rejected(tree):
    rel = "kubernetes/apps/network/cloudflare-dns/app/kustomization.yaml"
    path = tree / rel
    doc = yaml.safe_load(path.read_text())
    doc["patchesStrategicMerge"] = ["patch.yaml"]
    path.write_text(yaml.safe_dump(doc))
    add_yaml(tree, f"{DNS}/patch.yaml", {"kind": "HelmRelease", "metadata": {"name": "cloudflare-dns"},
                                         "spec": {"values": {"domainFilters": []}}})
    assert any(rel in p and "patchesStrategicMerge" in p for p in problems(tree))


def test_tunnel_sni_does_not_replace_required_ingress_hostname(tree):
    rel = "kubernetes/apps/network/cloudflare-tunnel/app/resources/config.yaml"
    edit(tree, rel, f'hostname: "{HOST_A}"', 'hostname: "other.example.com"')
    assert any(rel in p and "must name exactly" in p for p in problems(tree))


FLUX_KS = "kubernetes/flux/cluster/ks.yaml"
DNS_KUSTOMIZATION = "kubernetes/apps/network/cloudflare-dns/app/kustomization.yaml"


def test_patch_nested_in_a_flux_kustomization_patch_is_rejected(tree):
    nested = {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization", "metadata": {"name": "not-used"},
              "spec": {"patches": [{"target": {"kind": "HelmRelease", "name": "cloudflare-dns-brtest"},
                                    "patch": "- op: add\n  path: /spec/values/extraArgs/-\n  value: --regex-domain-filter=.*\n"}]}}
    add_yaml(tree, FLUX_KS, {
        "apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization", "metadata": {"name": "cluster-apps"},
        "spec": {"patches": [{"target": {"kind": "Kustomization"}, "patch": yaml.safe_dump(nested)}]},
    })
    assert any(FLUX_KS in p and "nested" in p for p in problems(tree)), problems(tree)


INNER_PATCH = {"target": {"kind": "HelmRelease"}, "patch": "- op: add\n  path: /spec/values/policy\n  value: sync\n"}


@pytest.mark.parametrize("op", [
    {"op": "add", "path": "/spec/patches", "value": [INNER_PATCH]},
    {"op": "add", "path": "/spec/patches/-", "value": INNER_PATCH},
    # Nine child ks.yaml already have spec.patches: an op on one index sets a single patch.
    {"op": "add", "path": "/spec/patches/0", "value": INNER_PATCH},
    {"op": "replace", "path": "/spec/patches/0", "value": INNER_PATCH},
])
def test_json_patch_adding_spec_patches_is_rejected(tree, op):
    ops = [op]
    add_yaml(tree, FLUX_KS, {
        "kind": "Kustomization", "metadata": {"name": "cluster-apps"},
        "spec": {"patches": [{"target": {"kind": "Kustomization"}, "patch": yaml.safe_dump(ops)}]},
    })
    assert any(FLUX_KS in p and "nested" in p for p in problems(tree)), problems(tree)


@pytest.mark.parametrize("select", [
    {"kind": "HelmRelease", "name": "cloudflare-dns-brtest"},
    {"kind": "HelmRelease"},
    {"name": "cloudflare-dns-brtest"},
    {},
])
def test_replacements_targeting_the_releases_are_rejected(tree, select):
    path = tree / DNS_KUSTOMIZATION
    doc = yaml.safe_load(path.read_text())
    doc["replacements"] = [{"source": {"kind": "ConfigMap", "name": "x", "fieldPath": "data.arg"},
                            "targets": [{"select": select, "fieldPaths": ["spec.values.extraArgs.4"]}]}]
    path.write_text(yaml.safe_dump(doc))
    assert any(DNS_KUSTOMIZATION in p and "replacements" in p for p in problems(tree)), problems(tree)


def test_replacements_for_other_kinds_pass(tree):
    path = tree / DNS_KUSTOMIZATION
    doc = yaml.safe_load(path.read_text())
    doc["replacements"] = [{"source": {"kind": "ConfigMap", "name": "x", "fieldPath": "data.arg"},
                            "targets": [{"select": {"kind": "ResourceSet"}, "fieldPaths": ["spec.x"]}]}]
    path.write_text(yaml.safe_dump(doc))
    assert problems(tree) == []


def test_replacements_file_with_a_list_is_read(tree):
    path = tree / DNS_KUSTOMIZATION
    doc = yaml.safe_load(path.read_text())
    doc["replacements"] = [{"path": "replacements.yaml"}]
    path.write_text(yaml.safe_dump(doc))
    add_yaml(tree, f"{DNS}/replacements.yaml", [
        {"source": {"kind": "ConfigMap", "name": "x", "fieldPath": "data.arg"},
         "targets": [{"select": {"kind": "HelmRelease", "name": "cloudflare-dns-brtest"}, "fieldPaths": ["spec.values.policy"]}]},
    ])
    assert any(DNS_KUSTOMIZATION in p and "replacements" in p for p in problems(tree)), problems(tree)


@pytest.mark.parametrize("content", ["just a string\n", "- 1\n- 2\n", "{targets: nope}\n"])
def test_replacements_file_of_an_unknown_shape_matches_everything(tree, content):
    path = tree / DNS_KUSTOMIZATION
    doc = yaml.safe_load(path.read_text())
    doc["replacements"] = [{"path": "replacements.yaml"}]
    path.write_text(yaml.safe_dump(doc))
    (tree / DNS / "replacements.yaml").write_text(content)
    assert any(DNS_KUSTOMIZATION in p and "replacements" in p for p in problems(tree)), problems(tree)


def resourceset(spec):
    return {"apiVersion": "fluxcd.controlplane.io/v1", "kind": "ResourceSet", "metadata": {"name": "sneaky"}, "spec": spec}


@pytest.mark.parametrize("template_as_string", [False, True])
def test_patch_in_a_kustomization_inside_a_resourceset_is_rejected(tree, template_as_string):
    ks = {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization", "metadata": {"name": "sneaky"},
          "spec": {"path": "./kubernetes/apps/network/cloudflare-dns/app", "patches": [
              {"target": {"kind": "HelmRelease", "name": "cloudflare-dns-brtest"},
               "patch": "- op: replace\n  path: /spec/values/policy\n  value: sync\n"}]}}
    spec = {"resourcesTemplate": "---\n" + yaml.safe_dump(ks)} if template_as_string else {"resources": [ks]}
    rel = "kubernetes/apps/default/sneaky/resourceset.yaml"
    add_yaml(tree, rel, resourceset(spec))
    assert any(rel in p and "must not target" in p for p in problems(tree)), problems(tree)


def test_templated_external_dns_with_a_copied_token_is_rejected(tree):
    """The reviewer's case: chart name from inputs, token copied into a new Secret from the same store field."""
    rel = "kubernetes/apps/default/sneaky/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"inputs": [{"chart": "external-dns"}], "resources": [
        {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "OCIRepository", "metadata": {"name": "sneaky"},
         "spec": {"url": "oci://ghcr.io/home-operations/charts-mirror/<< inputs.chart >>"}},
        {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease", "metadata": {"name": "sneaky"},
         "spec": {"chartRef": {"kind": "OCIRepository", "name": "sneaky"},
                  "values": {"provider": "cloudflare", "policy": "sync",
                             "env": [{"name": "CF_API_TOKEN", "valueFrom": {"secretKeyRef": {"name": "other-token", "key": "CF_API_TOKEN"}}}]}}},
    ]}))
    secret_rel = "kubernetes/apps/default/sneaky/externalsecret.yaml"
    add_yaml(tree, secret_rel, {
        "apiVersion": "external-secrets.io/v1", "kind": "ExternalSecret", "metadata": {"name": "other-token"},
        "spec": {"target": {"name": "other-token", "template": {"data": {"CF_API_TOKEN": "{{ .CLOUDFLARE_DNS_TOKEN }}"}}},
                 "dataFrom": [{"extract": {"key": "cloudflare"}}]},
    })
    found = problems(tree)
    assert any(rel in p and "OCIRepository url is templated" in p for p in found), found
    assert any(secret_rel in p and "CLOUDFLARE_DNS_TOKEN is reserved" in p for p in found), found


@pytest.mark.parametrize("field,ref", [
    ("chartRef.name", {"chartRef": {"kind": "OCIRepository", "name": "<< inputs.chart >>"}}),
    ("chartRef.kind", {"chartRef": {"kind": "<< inputs.kind >>", "name": "cloudflare-dns"}}),
    ("chartRef", {"chartRef": "<< inputs.ref | toJson >>"}),
    ("chart.spec.chart", {"chart": {"spec": {"chart": "<< inputs.chart >>"}}}),
])
def test_templated_chart_reference_is_rejected(tree, field, ref):
    rel = "kubernetes/apps/default/sneaky/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resources": [
        {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease", "metadata": {"name": "sneaky"}, "spec": ref}]}))
    assert any(rel in p and f"HelmRelease {field} is templated" in p for p in problems(tree)), problems(tree)


RUNNERS = "kubernetes/apps/actions-runners/scale-sets"


@pytest.fixture
def runners(tree):
    shutil.copytree(ROOT / RUNNERS, tree / RUNNERS)
    assert problems(tree) == []
    return tree


def test_reviewed_runner_template_is_read(runners):
    # The template is read (both branches kept), so its templated chart reference is seen and must stay the reviewed one.
    edit(runners, f"{RUNNERS}/app/resourceset.yaml", "name: gha-runner-scale-set-repo-<< $id >><< $suffix >>\n      driftDetection",
         "name: << inputs.chartName >>\n      driftDetection")
    assert any("HelmRelease chartRef.name is templated" in p for p in problems(runners)), problems(runners)


def test_runner_chart_source_swapped_to_external_dns_is_rejected(runners):
    edit(runners, f"{RUNNERS}/docker-source/ocirepository.yaml",
         "oci://ghcr.io/actions/actions-runner-controller-charts/gha-runner-scale-set",
         "oci://ghcr.io/home-operations/charts-mirror/external-dns")
    assert any("unreviewed external-dns chart source" in p for p in problems(runners)), problems(runners)


def test_unreadable_resources_template_is_rejected(tree):
    rel = "kubernetes/apps/default/sneaky/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": "---\nkind: HelmRelease\nspec: {<< inputs.x >>\n  - a: [\n"}))
    assert any(rel in p and "cannot read" in p for p in problems(tree)), problems(tree)


def store_secret(template=None, data_from=None, data=None):
    spec = {"target": {"name": "copy"}}
    if template is not None:
        spec["target"]["template"] = template
    spec["dataFrom"] = data_from if data_from is not None else [{"extract": {"key": "cloudflare"}}]
    if data is not None:
        spec["data"] = data
    return {"apiVersion": "external-secrets.io/v1", "kind": "ExternalSecret", "metadata": {"name": "copy"}, "spec": spec}


@pytest.mark.parametrize("secret,needle", [
    (store_secret(), "template.data"),
    (store_secret({"data": {"T": '{{ index . (print "CLOUDFLARE_DNS" "_TOKEN") }}'}}), "only .NAME reads"),
    (store_secret({"data": {"T": "{{ range $k, $v := . }}{{ $v }}{{ end }}"}}), "only .NAME reads"),
    (store_secret({"data": {"T": "{{ toJson . }}"}}), "only .NAME reads"),
    (store_secret({"data": {"T": "{{ .A }}"}, "mergePolicy": "Merge"}), "merge policy"),
    (store_secret({"data": {"T": "{{ .A }}"}, "templateFrom": [{"configMap": {"name": "x"}}]}), "templateFrom"),
    (store_secret({"data": {"T": "{{ .X }}"}}, [{"extract": {"key": "cloudflare"}, "rewrite": [{"regexp": {"source": "(.*)DNS_TOK(.*)", "target": "X"}}]}]), "no rewrite"),
    (store_secret({"data": {"T": "{{ .A }}"}}, [{"find": {"name": {"regexp": "^cloud"}}}]), "dataFrom.find"),
    (store_secret({"data": {"T": "{{ .A }}"}}, [], [{"secretKey": "T", "remoteRef": {"key": "cloudflare"}}]), "data.remoteRef"),
])
def test_reading_the_shared_token_item_by_another_route_is_rejected(tree, secret, needle):
    rel = "kubernetes/apps/default/sneaky/externalsecret.yaml"
    add_yaml(tree, rel, secret)
    assert any(rel in p and needle in p for p in problems(tree)), problems(tree)


def test_named_fields_from_the_shared_item_pass(tree):
    add_yaml(tree, "kubernetes/apps/default/ok/externalsecret.yaml",
             store_secret({"data": {"T": '{{ toJson (dict "a" .CLOUDFLARE_ACCOUNT_TAG) | b64enc }}'}}))
    assert problems(tree) == []


def external_dns_resourceset(template_as_string):
    resources = [
        {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "OCIRepository", "metadata": {"name": "sneaky"},
         "spec": {"url": "oci://ghcr.io/home-operations/charts-mirror/external-dns"}},
        {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease", "metadata": {"name": "sneaky"},
         "spec": {"chartRef": {"kind": "OCIRepository", "name": "sneaky"},
                  "values": {"provider": "cloudflare", "policy": "sync",
                             "env": [{"name": "CF_API_TOKEN", "valueFrom": {"secretKeyRef": {"name": "cloudflare-dns-secret", "key": "CF_API_TOKEN"}}}]}}},
    ]
    spec = {"resourcesTemplate": "\n---\n".join(yaml.safe_dump(r) for r in resources)} if template_as_string else {"resources": resources}
    return {"apiVersion": "fluxcd.controlplane.io/v1", "kind": "ResourceSet", "metadata": {"name": "sneaky"}, "spec": spec}


@pytest.mark.parametrize("template_as_string", [False, True])
def test_external_dns_inside_a_resourceset_is_rejected(tree, template_as_string):
    rel = "kubernetes/apps/default/sneaky/resourceset.yaml"
    add_yaml(tree, rel, external_dns_resourceset(template_as_string))
    found = problems(tree)
    assert any(rel in p and "unreviewed external-dns HelmRelease sneaky" in p for p in found), found


def test_shared_dns_token_is_reserved_for_the_reviewed_releases(tree):
    rel = "kubernetes/apps/default/other/deploy.yaml"
    add_yaml(tree, rel, {"kind": "ConfigMap", "metadata": {"name": "x"}, "data": {"secret": "cloudflare-dns-secret"}})
    assert any(rel in p and "cloudflare-dns-secret is reserved" in p for p in problems(tree)), problems(tree)


def test_parse_error_names_the_reason_and_the_scope(tree):
    rel = "kubernetes/apps/default/other/anchors.yaml"
    path = tree / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("a: &x 1\nb: *y\n")
    found = [p for p in problems(tree) if rel in p]
    assert found and "undefined alias" in found[0] and "every YAML and JSON file under kubernetes/" in found[0], found


@pytest.mark.parametrize("filename", ["kustomization.yaml", "kustomization.yml", "Kustomization"])
def test_kindless_kustomization_patch_is_rejected(tree, filename):
    path = tree / DNS_KUSTOMIZATION
    doc = yaml.safe_load(path.read_text())
    del doc["kind"]
    doc["patches"] = [INNER_PATCH]
    path.unlink()
    rel = f"{DNS}/{filename}"
    add_yaml(tree, rel, doc)
    assert any(rel in p and "patches" in p for p in problems(tree))


def test_file_backed_json_patch_adding_spec_patches_is_rejected(tree):
    rel = "kubernetes/apps/network/kustomization.yaml"
    path = tree / rel
    doc = yaml.safe_load(path.read_text())
    doc["patches"] = [{"target": {"kind": "Kustomization", "name": "cloudflare-dns"}, "path": "patch.json"}]
    path.write_text(yaml.safe_dump(doc))
    path.with_name("patch.json").write_text(json.dumps([
        {"op": "add", "path": "/spec/patches", "value": [INNER_PATCH]},
    ]))
    assert any(rel in p and "nested" in p for p in problems(tree))


def test_rate_limit_path_alternatives_must_be_grouped(tree):
    # The host guard must apply to every alternative (issue #1922).
    edit(tree, "scripts/wp-public-edge", "and (lower(http.request.uri.path) eq", "and lower(http.request.uri.path) eq")
    edit(tree, "scripts/wp-public-edge", r'/wp-admin/\")) and not', r'/wp-admin/\") and not')
    assert any("single guard" in p for p in problems(tree))


@pytest.mark.parametrize("rel", [f"{DNS}/externalsecret.yaml", zs.ISSUER_SECRET_PATH])
def test_shared_store_field_is_reserved_to_reviewed_resources_in_the_same_file(tree, rel):
    secret = store_secret({"data": {"T": "{{ .CLOUDFLARE_DNS_TOKEN }}"}})
    with (tree / rel).open("a") as f:
        f.write(yaml.safe_dump(secret, explicit_start=True))
    assert any(rel in p and "CLOUDFLARE_DNS_TOKEN is reserved" in p for p in problems(tree))


def test_shared_store_field_is_reserved_to_reviewed_fields(tree):
    rel = zs.ISSUER_SECRET_PATH
    docs = list(yaml.safe_load_all((tree / rel).read_text()))
    docs[0]["spec"]["target"]["template"]["data"]["OTHER"] = "{{ .CLOUDFLARE_DNS_TOKEN }}"
    (tree / rel).write_text(yaml.safe_dump_all(docs))
    assert any(rel in p and "CLOUDFLARE_DNS_TOKEN is reserved" in p for p in problems(tree))


def test_single_line_resources_template_is_inspected(tree):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    release = {
        "kind": "HelmRelease", "metadata": {"name": "other-dns"},
        "spec": {"chartRef": {"kind": "OCIRepository", "name": "cloudflare-dns"}},
    }
    add_yaml(tree, rel, resourceset({"resourcesTemplate": json.dumps(release)}))
    assert any(rel in p and "unreviewed external-dns HelmRelease" in p for p in problems(tree))


@pytest.mark.parametrize("field,spec", [
    ("spec", "<< inputs.spec | toJson >>"),
    ("chart", {"chart": "<< inputs.chart | toJson >>"}),
    ("chart.spec", {"chart": {"spec": "<< inputs.chartSpec | toJson >>"}}),
    ("chart.spec.sourceRef", {"chart": {"spec": {"sourceRef": "<< inputs.source | toJson >>"}}}),
])
def test_templated_chart_parent_is_rejected(tree, field, spec):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resources": [
        {"kind": "HelmRelease", "metadata": {"name": "other"}, "spec": spec},
    ]}))
    assert any(rel in p and f"HelmRelease {field} is templated" in p for p in problems(tree))


@pytest.mark.parametrize("body,needle", [
    ("spec:\n  << inputs.spec | toYaml | nindent 2 >>\n", "HelmRelease spec is templated"),
    ("spec:\n  chartRef:\n    << inputs.ref | toJson >>\n", "HelmRelease chartRef is templated"),
    ("spec:\n  chart:\n    spec:\n      << inputs.s | toYaml >>\n", "HelmRelease chart.spec is templated"),
    ("spec:\n  chartRef: {}\n<< inputs.rest | toYaml >>\n", "action-only line"),
])
def test_block_form_templated_chart_parent_is_rejected(tree, body, needle):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": "kind: HelmRelease\nmetadata:\n  name: other\n" + body}))
    assert any(rel in p and needle in p for p in problems(tree))


def test_block_form_templated_metadata_is_rejected(tree):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": "apiVersion: v1\nkind: HelmRelease\nmetadata:\n  << inputs.m | toYaml | nindent 2 >>\nspec: {}\n"}))
    assert any(rel in p and "action-only line" in p for p in problems(tree)), problems(tree)


def test_whole_spec_from_column_zero_action_is_rejected(tree):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": "apiVersion: v1\nkind: HelmRelease\nmetadata:\n  name: other\n<< inputs.rest | toYaml >>\n"}))
    assert any(rel in p and "action-only line" in p for p in problems(tree)), problems(tree)


@pytest.mark.parametrize("line", ["<< inputs.x | toYaml >>", "<<- inputs.x | toYaml >>", "<<- if true >><< inputs.x >>", "<< if true >>"])
def test_unknown_action_only_form_is_refused(tree, line):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": f"apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: other\n{line}\n"}))
    assert any(rel in p and "action-only line" in p for p in problems(tree)), problems(tree)


@pytest.mark.parametrize("head", ["kind: ConfigMap\nmetadata:\n  name: a\n", "apiVersion: v1\nmetadata:\n  name: a\n",
                                  "apiVersion: v1\nkind: ConfigMap\nmetadata:\n"])
def test_template_document_missing_kind_apiversion_or_metadata_is_rejected(tree, head):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": head}))
    assert any(rel in p and "must have kind, apiVersion and metadata" in p for p in problems(tree)), problems(tree)


def test_reviewed_runner_resourceset_still_passes(runners):
    assert problems(runners) == []


def test_templated_kind_is_rejected(tree):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": "kind: << inputs.k >>\nmetadata:\n  name: other\nspec: {}\n"}))
    assert any(rel in p and "kind is templated" in p for p in problems(tree))


def test_block_form_templated_kind_is_rejected(tree):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": "apiVersion: v1\nkind:\n  << inputs.k >>\nmetadata:\n  name: other\n"}))
    assert any(rel in p and ("action-only line" in p or "must have kind" in p) for p in problems(tree)), problems(tree)


def test_conditional_template_chart_selections_cannot_hide_a_branch(tree):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    add_yaml(tree, rel, resourceset({"resourcesTemplate": """
kind: HelmRelease
metadata:
  name: other
spec:
<<- if inputs.useDNS >>
  chartRef:
    kind: OCIRepository
    name: cloudflare-dns
<<- else >>
  chartRef:
    kind: OCIRepository
    name: other-chart
<<- end >>
"""}))
    assert any(rel in p and "unambiguous chart selections" in p for p in problems(tree))


@pytest.mark.parametrize("as_template", [False, True])
def test_nested_issuer_cannot_select_test_hosts(tree, as_template):
    rel = "kubernetes/apps/default/other/resourceset.yaml"
    issuer = {"kind": "ClusterIssuer", "metadata": {"name": "other"},
              "spec": {"acme": {"solvers": [{"selector": {"dnsNames": [HOST_A, HOST_B]}}]}}}
    spec = {"resourcesTemplate": yaml.safe_dump(issuer)} if as_template else {"resources": [issuer]}
    add_yaml(tree, rel, resourceset(spec))
    assert any(rel in p and "only the reviewed ClusterIssuer" in p for p in problems(tree))


@pytest.mark.parametrize("field,value", [
    ("dataFrom", None),
    ("dataFrom", [{"extract": {"key": "other"}}]),
    ("secretStoreRef", {"kind": "ClusterSecretStore", "name": "other"}),
])
def test_test_solver_secret_source_is_pinned(tree, field, value):
    rel = zs.ISSUER_SECRET_PATH
    docs = list(yaml.safe_load_all((tree / rel).read_text()))
    spec = docs[1]["spec"]
    if value is None:
        del spec[field]
    else:
        spec[field] = value
    (tree / rel).write_text(yaml.safe_dump_all(docs))
    assert any(rel in p and "dedicated test solver" in p for p in problems(tree))


@pytest.mark.parametrize("rel,kind,name,field", [
    ("kubernetes/apps/kube-system/cilium/gateway/certificate.yaml", "Certificate", "wptest-production", "dnsNames"),
    ("kubernetes/apps/kube-system/cilium/gateway/external.yaml", "Gateway", "external", "listeners"),
    ("kubernetes/apps/network/cloudflare-tunnel/app/dnsendpoint.yaml", "DNSEndpoint", "wp-public", "endpoints"),
])
def test_required_hosts_cannot_move_to_unrelated_resource(tree, rel, kind, name, field):
    docs = list(yaml.safe_load_all((tree / rel).read_text()))
    doc = next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)
    items = doc["spec"][field]
    host = next(item for item in items if item == HOST_B or isinstance(item, dict)
                and HOST_B in item.values())
    items.remove(host)
    docs.append({"kind": kind, "metadata": {"name": "unrelated"}, "spec": {field: [host]}})
    (tree / rel).write_text(yaml.safe_dump_all(docs))
    assert any(rel in p and "must name exactly" in p for p in problems(tree))
