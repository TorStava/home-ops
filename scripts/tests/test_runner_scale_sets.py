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
    docker = RUNNERS.with_name("actions-runners-docker")
    source = yaml.safe_load((docker / "runner/app/helmrelease.yaml").read_text())
    containers = source["spec"]["values"]["template"]["spec"]["containers"]
    runner_image = next(c["image"] for c in containers if c["name"] == "runner")
    slots = resource_set["spec"]["inputs"]
    assert {1, 2, "org"} <= {slot["id"] for slot in slots}
    for slot in slots:
        assert slot["chart"]["ref"]["tag"] == controller["spec"]["ref"]["tag"]
        assert slot["runnerImage"] == runner_image
        assert slot["dockerImage"]


def test_existing_sets_are_handed_off_without_pruning():
    for slot in (1, 2):
        folder = RUNNERS / f"repo-{slot}"
        ks = yaml.safe_load((folder / "ks.yaml").read_text())
        assert ks["metadata"]["name"] == f"actions-runners-repo-{slot}"
        assert ks["spec"]["prune"] is False
        assert ks["spec"]["deletionPolicy"] == "Orphan"
        # The old spec must not see an empty build before the new prune policy lands.
        assert not (folder / "app").exists()
        target = RUNNERS.parents[2] / ks["spec"]["path"] / "kustomization.yaml"
        assert yaml.safe_load(target.read_text())["resources"] == []
