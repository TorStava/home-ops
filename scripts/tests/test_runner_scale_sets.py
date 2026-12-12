"""Check runner identities and versions in the inputs Kustomize passes to Flux."""

import subprocess
from pathlib import Path

import pytest
import yaml

RUNNERS = Path(__file__).resolve().parents[2] / "kubernetes/apps/actions-runners"


@pytest.fixture(scope="module")
def slots():
    build = subprocess.check_output(
        # Match Flux, which permits sibling files from the same source artifact.
        ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone",
         RUNNERS / "scale-sets/app"], text=True
    )
    # The reference HelmRelease and OCIRepository must never leave the build.
    resource_set, = yaml.safe_load_all(build)
    assert resource_set["kind"] == "ResourceSet"
    return resource_set["spec"]["inputs"]


def test_original_sets_keep_their_inline_urls(slots):
    for slot in (1, 2):
        original, = [entry for entry in slots if entry["id"] == slot]
        assert not original.get("disabled")
        assert original["url"] == f"${{RUNNERS_REPO_{slot}_URL}}"


def test_runner_versions(slots):
    controller = yaml.safe_load((RUNNERS / "controller/app/ocirepository.yaml").read_text())
    docker = RUNNERS.with_name("actions-runners-docker")
    source = yaml.safe_load((docker / "runner/app/helmrelease.yaml").read_text())
    containers = source["spec"]["values"]["template"]["spec"]["containers"]
    runner_image = next(c["image"] for c in containers if c["name"] == "runner")
    assert {1, 2, "org"} <= {slot["id"] for slot in slots}
    for slot in slots:
        assert slot["chart"]["ref"]["tag"] == controller["spec"]["ref"]["tag"]
        assert slot["runnerImage"] == runner_image
        assert slot["dockerImage"]
