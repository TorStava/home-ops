"""Check runner identities and versions in the inputs Kustomize passes to Flux."""

import subprocess
from pathlib import Path

import pytest
import yaml

RUNNERS = Path(__file__).resolve().parents[2] / "kubernetes/apps/actions-runners"
DOCKER = RUNNERS.with_name("actions-runners-docker")


@pytest.fixture(scope="module")
def docker_values():
    return yaml.safe_load((DOCKER / "runner/app/helmrelease.yaml").read_text())["spec"]["values"]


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


def test_runner_versions(slots, docker_values):
    controller = yaml.safe_load((RUNNERS / "controller/app/ocirepository.yaml").read_text())
    containers = docker_values["template"]["spec"]["containers"]
    runner_image = next(c["image"] for c in containers if c["name"] == "runner")
    assert {1, 2, "org"} <= {slot["id"] for slot in slots}
    for slot in slots:
        assert slot["chart"]["ref"]["tag"] == controller["spec"]["ref"]["tag"]
        assert slot["runnerImage"] == runner_image
        assert slot["dockerSpec"] == docker_values["template"]["spec"]


def test_docker_job_mounts(docker_values):
    pod = docker_values["template"]["spec"]
    runner, daemon = pod["containers"]
    assert runner["volumeMounts"] == daemon["volumeMounts"]
    externals, = [m for m in runner["volumeMounts"] if m["mountPath"] == "/home/runner/externals"]
    assert externals["readOnly"]
    init, = pod["initContainers"]
    assert init["image"] == runner["image"]
    assert init["volumeMounts"][0]["name"] == externals["name"]


def test_docker_memory_headroom(slots, docker_values):
    quota = yaml.safe_load((DOCKER / "platform/app/quota.yaml").read_text())["spec"]["hard"]
    jobs = docker_values["maxRunners"] + sum(
        slot.get("maxRunners", 2) for slot in slots if slot.get("docker") and not slot.get("disabled")
    )
    org, = [slot for slot in slots if slot["id"] == "org"]
    runner, daemon = docker_values["template"]["spec"]["containers"]
    runner_gi = int(runner["resources"]["limits"]["memory"].removesuffix("Gi"))
    daemon_gi = int(daemon["resources"]["limits"]["memory"].removesuffix("Gi"))
    # Only the organization runner has a separate limit in the ResourceSet template.
    total = jobs * (runner_gi + daemon_gi) + org.get("maxRunners", 2) * (16 + daemon_gi)
    assert int(quota["limits.memory"].removesuffix("Gi")) * 10 >= total * 11
