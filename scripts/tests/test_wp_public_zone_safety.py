"""The zone-safety check must pass on the repo and fail when any fence is loosened."""

import importlib.util
import shutil
from pathlib import Path

import pytest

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
            "    extraArgs:\n",
            "    env:\n      - name: EXTERNAL_DNS_REGEX_DOMAIN_FILTER\n        value: \".*\"\n    extraArgs:\n",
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
    "old,new",
    [
        ("      - --gateway-name=external\n", "      - --gateway-name=external\n      - --regex-domain-filter=.*\n"),
        ("      - --gateway-name=external\n", "      - --gateway-name=external\n      - --zone-id-filter=0123\n"),
        ("      - --gateway-name=external\n", ""),
        ("    provider: cloudflare\n", "    provider: cloudflare\n    env:\n      - name: EXTERNAL_DNS_REGEX_DOMAIN_FILTER\n        value: .*\n"),
    ],
)
def test_the_main_instance_args_and_env_are_pinned(tree, old, new):
    p = tree / DNS / "helmrelease.yaml"
    text = p.read_text()
    assert old in text
    if "env:" in new:
        text = text.replace("    env:\n", "    env0:\n", 1)  # keep one env key only
    p.write_text(text.replace(old, new, 1))
    assert problems(tree), "main instance args/env change passed"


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


def test_the_edge_script_accepting_an_apex_fails(tree):
    p = tree / "scripts/wp-public-edge"
    text = p.read_text()
    assert "validate_hosts() {" in text
    p.write_text(text.replace("validate_hosts() {", "validate_hosts() {\n  HOSTS=(${WP_PUBLIC_HOSTS}); return 0", 1))
    assert any("accepts" in x for x in problems(tree))
