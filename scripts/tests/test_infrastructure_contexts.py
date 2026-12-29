"""Security contexts for the five namespaces audited in #1611."""

from pathlib import Path

import pytest
import yaml

APPS = Path(__file__).resolve().parents[2] / "kubernetes/apps"

# Exact capability exceptions from scripts/kubeconform.allowlist, including the controller.
KEEP_CAPS = {
    ("home-automation/esphome", "esphome", "containers", "app"),
    ("network/pihole", "pihole", "initContainers", "init"),
    ("network/pihole", "pihole", "containers", "pihole"),
}


def values(release, directory="app"):
    path = APPS / release / directory / "helmrelease.yaml"
    return yaml.safe_load(path.read_text())["spec"]["values"]


def check_container(pod, context, *, keep_caps=False):
    assert pod["seccompProfile"]["type"] == "RuntimeDefault"
    assert context.get("seccompProfile", pod["seccompProfile"])["type"] == "RuntimeDefault"
    assert context["allowPrivilegeEscalation"] is False
    caps = context.get("capabilities", {})
    assert not caps.get("add")
    if not keep_caps:
        assert "ALL" in caps.get("drop", [])


@pytest.mark.parametrize("release", [
    "default/echo", "home-automation/esphome", "home-automation/node-red",
    "network/cloudflare-tunnel", "network/dnscrypt-proxy", "network/pihole",
    "observability/alloy", "observability/blackbox-exporter", "observability/gatus",
    "observability/goldilocks", "observability/redfish-exporter", "observability/scrutiny",
])
def test_app_template_contexts(release):
    config = values(release)
    default = config.get("defaultPodOptions", {}).get("securityContext", {})
    assert config["controllers"]
    for controller, spec in config["controllers"].items():
        # A controller context replaces the entire default in app-template.
        pod = spec.get("pod", {}).get("securityContext", default)
        assert spec["containers"]
        for group in ("initContainers", "containers"):
            for name, container in spec.get(group, {}).items():
                where = (release, controller, group, name)
                check_container(pod, container["securityContext"], keep_caps=where in KEEP_CAPS)


def test_authentik_contexts():
    config = values("security/authentik")
    for component in ("server", "worker"):
        spec = config[component]
        pod = config["global"]["securityContext"] | spec.get("securityContext", {})
        check_container(pod, spec["containerSecurityContext"])
        for init in spec.get("initContainers", []):
            check_container(pod, init["securityContext"])

    sync = next(obj for obj in config["additionalObjects"] if obj["metadata"]["name"] == "authentik-blueprint-sync")
    pod = sync["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    for container in pod["containers"]:
        check_container(pod["securityContext"], container["securityContext"])


def test_trivy_contexts():
    config = values("security/trivy-operator")
    assert config["podSecurityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
    scan = config["trivyOperator"]["scanJobPodTemplatePodSecurityContext"]
    assert scan["seccompProfile"]["type"] == "RuntimeDefault"
    server = config["trivy"]["server"]
    check_container(server["podSecurityContext"], server["securityContext"])


def test_vpa_hook_context():
    tests = values("observability/goldilocks", "vpa")["tests"]
    assert tests["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
