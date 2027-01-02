"""Check the controllers and containers changed in the downloads security context follow-up (#1609)."""

from pathlib import Path

import pytest
import yaml

APPS = Path(__file__).resolve().parents[2] / "kubernetes/apps/downloads"

RELEASES = [
    "bazarr/subgen", "flaresolverr/app", "jellyseerr/app", "lidarr/app",
    "maintainerr/app", "plex-courses/app", "plex-music-videos/app", "prowlarr/app", "qbittorrent/app",
    "radarr/app", "radarr-4k/app", "recyclarr/app", "sabnzbd/app",
    "sonarr/app", "sonarr-4k/app", "tautulli/app", "tdarr/app",
    "tdarr/inform", "tdarr/node", "tubearchivist/app",
    "tubearchivist/elasticsearch", "unpackerr/app",
]

# Containers that keep capabilities, as documented in docs/security-context-audit.md.
# The first four do not drop ALL. Tube Archivist drops ALL and adds back DAC_OVERRIDE and FOWNER
# (its /youtube tree is owned 568:ta with 640/750 modes). Every other container drops ALL and adds nothing.
EXCEPTIONS = {
    ("bazarr/subgen", "containers", "app"),
    ("qbittorrent/app", "initContainers", "gluetun"),
    ("tdarr/app", "containers", "app"),
    ("tdarr/node", "containers", "node"),
    ("tubearchivist/app", "containers", "app"),
}


def test_exceptions_exist():
    seen = set()
    for release in RELEASES:
        values = yaml.safe_load((APPS / release / "helmrelease.yaml").read_text())["spec"]["values"]
        for config in values["controllers"].values():
            for group in ("initContainers", "containers"):
                seen.update((release, group, name) for name in config.get(group, {}))
    assert set(EXCEPTIONS) <= seen


@pytest.mark.parametrize("release", RELEASES)
def test_downloads_contexts(release):
    values = yaml.safe_load((APPS / release / "helmrelease.yaml").read_text())["spec"]["values"]
    default = values.get("defaultPodOptions", {}).get("securityContext", {})
    assert values["controllers"]
    for controller, config in values["controllers"].items():
        # app-template replaces the whole default context on a controller override.
        pod = config.get("pod", {}).get("securityContext", default)
        assert pod.get("seccompProfile", {}).get("type") == "RuntimeDefault", controller
        assert config["containers"], controller
        for group in ("initContainers", "containers"):
            for name, container in config.get(group, {}).items():
                where = (release, group, name)
                context = container.get("securityContext", {})
                assert context.get("seccompProfile", pod["seccompProfile"])["type"] == "RuntimeDefault", where
                assert context.get("allowPrivilegeEscalation") is False, where
                caps = context.get("capabilities", {})
                if where in EXCEPTIONS:
                    continue
                assert "ALL" in caps.get("drop", []), where
                assert not caps.get("add"), where
