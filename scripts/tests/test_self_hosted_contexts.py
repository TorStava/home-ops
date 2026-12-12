"""Check the controllers and containers changed in the self-hosted security context audit."""

from pathlib import Path

import pytest
import yaml

APPS = Path(__file__).resolve().parents[2] / "kubernetes/apps/self-hosted"


@pytest.mark.parametrize("app", [
    "bentopdf", "bookorbit", "docmost", "drawio", "gods-eye-view", "homebox",
    "joplin", "karakeep", "mermaid", "n8n", "ntfy", "ollama", "outline",
    "tandoor", "umami", "vikunja", "watchstate",
])
def test_self_hosted_contexts(app):
    release = yaml.safe_load((APPS / app / "app/helmrelease.yaml").read_text())
    values = release["spec"]["values"]
    default = values.get("defaultPodOptions", {}).get("securityContext", {})
    assert values["controllers"]
    for controller, config in values["controllers"].items():
        # app-template replaces the whole default context on a controller override.
        pod = config.get("pod", {}).get("securityContext", default)
        assert pod.get("seccompProfile", {}).get("type") == "RuntimeDefault", controller
        assert config["containers"], controller
        for group in ("initContainers", "containers"):
            for name, container in config.get(group, {}).items():
                where = (controller, group, name)
                context = container.get("securityContext", {})
                assert context.get("seccompProfile", pod["seccompProfile"])["type"] == "RuntimeDefault", where
                assert context.get("allowPrivilegeEscalation") is False, where
                caps = context.get("capabilities", {})
                assert not caps.get("add"), where
                # The two nginx masters retain capabilities for worker setup.
                if app in {"bentopdf", "mermaid"} and (controller, group, name) == (app, "containers", "app"):
                    continue
                assert "ALL" in caps.get("drop", []), where
