"""A missing SECRET_DOMAIN_TOOLS must fail the tools Kustomizations only.

The kustomize-controller substitutes an empty string for an unset variable (no strict mode), so each tools-only
Kustomization carries a ConfigMap whose name ends in "-" when the variable is empty; the API server rejects it.
Shared files use a default and must never use the bare variable.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "kubernetes/apps/tools"
BARE = "${SECRET_DOMAIN_TOOLS}"
DNS1123 = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$")
GUARDED = ["platform", "edge", "site"]


def substitute(text, value):
    """The controller's semantics: unset becomes empty, ${VAR:-d} takes d when empty."""
    text = re.sub(r"\$\{SECRET_DOMAIN_TOOLS:-([^}]*)\}", lambda m: value or m.group(1), text)
    return text.replace(BARE, value)


def guard_name(part, value):
    doc = yaml.safe_load(substitute((TOOLS / part / "app/zone-guard.yaml").read_text(), value))
    return doc["metadata"]["name"]


@pytest.mark.parametrize("part", GUARDED)
def test_guard_rejects_a_missing_key(part):
    assert not DNS1123.match(guard_name(part, ""))


@pytest.mark.parametrize("part", GUARDED)
def test_guard_accepts_a_set_key(part):
    assert DNS1123.match(guard_name(part, "example.app"))


@pytest.mark.parametrize("part", GUARDED)
def test_guard_is_in_the_kustomization(part):
    k = yaml.safe_load((TOOLS / part / "app/kustomization.yaml").read_text())
    assert "./zone-guard.yaml" in k["resources"]


@pytest.mark.skipif(shutil.which("flux") is None, reason="flux CLI not installed")
@pytest.mark.parametrize("part", GUARDED)
def test_real_envsubst_leaves_an_invalid_name(part):
    out = subprocess.run(
        ["flux", "envsubst"], input=(TOOLS / part / "app/zone-guard.yaml").read_text(),
        capture_output=True, text=True, env={"PATH": __import__("os").environ["PATH"]},
    )
    assert out.returncode == 0  # the controller does not fail here; the API server does
    assert not DNS1123.match(yaml.safe_load(out.stdout)["metadata"]["name"])


def test_shared_files_never_use_the_bare_variable():
    offenders = []
    for p in (ROOT / "kubernetes").rglob("*"):
        if p.is_file() and TOOLS not in p.parents and p.suffix in {".yaml", ".yml", ".tmpl"}:
            if BARE in p.read_text(errors="ignore"):
                offenders.append(str(p.relative_to(ROOT)))
    assert offenders == []


def test_shared_files_keep_a_default_so_they_build_without_the_key():
    for rel in [
        "kubernetes/apps/cert-manager/cert-manager/app/clusterissuer.yaml",
        "kubernetes/apps/kube-system/cilium/gateway/external.yaml",
        "kubernetes/apps/network/cloudflare-dns/app/helmrelease.yaml",
        "kubernetes/apps/network/cloudflare-tunnel/app/resources/config.yaml",
    ]:
        text = (ROOT / rel).read_text()
        assert "SECRET_DOMAIN_TOOLS:-tools.invalid" in text
        assert "${SECRET_DOMAIN_TOOLS" in text and BARE not in text
        assert list(yaml.safe_load_all(substitute(text.replace("${SECRET_DOMAIN}", "x.example"), "")))
