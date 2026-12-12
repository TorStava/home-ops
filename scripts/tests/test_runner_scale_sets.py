"""Check Renovate updates against the inputs Kustomize actually passes to Flux."""

import subprocess
from pathlib import Path

import yaml

RUNNERS = Path(__file__).resolve().parents[2] / "kubernetes/apps/actions-runners"


def test_runner_versions():
    build = subprocess.check_output(
        # Match Flux, which permits sibling files from the same source artifact.
        ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone",
         RUNNERS / "scale-sets/app"], text=True
    )
    # The reference HelmRelease and OCIRepository must never leave the build.
    resource_set, = yaml.safe_load_all(build)
    assert resource_set["kind"] == "ResourceSet"

    controller = yaml.safe_load((RUNNERS / "controller/app/ocirepository.yaml").read_text())
    ordinary = yaml.safe_load((RUNNERS / "repo-1/app/helmrelease.yaml").read_text())
    containers = ordinary["spec"]["values"]["template"]["spec"]["containers"]
    runner_image = next(c["image"] for c in containers if c["name"] == "runner")
    for slot in resource_set["spec"]["inputs"]:
        assert slot["chart"]["ref"]["tag"] == controller["spec"]["ref"]["tag"]
        assert slot["runnerImage"] == runner_image
        assert slot["dockerImage"]
