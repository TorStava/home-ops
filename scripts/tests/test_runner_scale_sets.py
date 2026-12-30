"""Check runner identities and versions in the inputs Kustomize passes to Flux."""

import json
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

RUNNERS = Path(__file__).resolve().parents[2] / "kubernetes/apps/actions-runners"
DOCKER = RUNNERS.with_name("actions-runners-docker")
SOURCE = RUNNERS / "scale-sets/docker-source"


@pytest.fixture(scope="module")
def docker_values():
    return yaml.safe_load((SOURCE / "helmrelease.yaml").read_text())["spec"]["values"]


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


def named(items, *names):
    """Select entries by name, so extra containers do not shift positions."""
    by_name = {item["name"]: item for item in items}
    return [by_name[name] for name in names]


def assert_docker_job_mounts(pod):
    runner, daemon = named(pod["containers"], "runner", "dind")
    daemon_mounts = {m["mountPath"]: m for m in daemon["volumeMounts"]}
    for mount in runner["volumeMounts"]:
        assert daemon_mounts.pop(mount["mountPath"]) == mount
    assert daemon_mounts == {
        "/home/rootless/.local/share/docker": {
            "name": "work", "mountPath": "/home/rootless/.local/share/docker",
            "subPath": "docker",
        },
    }
    work, = [m for m in runner["volumeMounts"] if m["mountPath"] == "/home/runner/_work"]
    assert work["subPath"] == "work"
    work_volume, = named(pod["volumes"], "work")
    assert work_volume["ephemeral"]["volumeClaimTemplate"]["spec"] == {
        "accessModes": ["ReadWriteOnce"],
        "storageClassName": "openebs-zfs-xfs-16k",
        "resources": {"requests": {"storage": "19Gi"}},
    }
    assert pod["hostUsers"] is False
    # Keep the runner and daemon's distinct directory owners and socket group.
    assert "fsGroup" not in pod["securityContext"]
    assert pod["securityContext"]["supplementalGroups"] == [1000]
    externals, = [m for m in runner["volumeMounts"] if m["mountPath"] == "/home/runner/externals"]
    assert externals["readOnly"]
    init, = named(pod["initContainers"], "copy-externals")
    assert init["image"] == runner["image"]
    assert init["volumeMounts"][0]["name"] == externals["name"]
    prepare, = named(pod["initContainers"], "prepare-disk")
    assert {"name": "work", "mountPath": "/disk"} in prepare["volumeMounts"]
    assert "chown 1001:1001 /disk/work /shared-externals" in prepare["args"][0]
    assert "chown 1000:1000 /disk/docker" in prepare["args"][0]
    assert {c["name"] for c in pod["containers"]} == {"runner", "dind"}


def test_docker_job_mounts(docker_values):
    assert_docker_job_mounts(docker_values["template"]["spec"])


def test_docker_storage_class():
    storage_classes = RUNNERS.parent / "openebs-system/openebs/app/zfs-storageclass.yaml"
    docker_class, = [s for s in yaml.safe_load_all(storage_classes.read_text())
                     if s["metadata"]["name"] == "openebs-zfs-xfs-16k"]
    assert docker_class["provisioner"] == "zfs.csi.openebs.io"
    assert docker_class["parameters"]["poolname"] == "zfspv-pool"
    assert docker_class["parameters"]["fstype"] == "xfs"
    assert docker_class["parameters"]["volblocksize"] == "16k"
    assert docker_class["parameters"]["thinprovision"] == "no"
    assert docker_class["reclaimPolicy"] == "Delete"


def test_rootless_runner_ids(docker_values, tmp_path):
    runner, daemon = named(docker_values["template"]["spec"]["containers"], "runner", "dind")
    # RootlessKit assigns inner IDs from 1 in file order. ID 0 uses the daemon user.
    setup, _ = daemon["args"][0].split("chown 1000:1000", 1)
    subprocess.run(["sh", "-ec", setup.replace("/etc/sub", "./sub")], cwd=tmp_path, check=True)
    for name, field in (("subuid", "runAsUser"), ("subgid", "runAsGroup")):
        mapping = [1000]
        for line in (tmp_path / name).read_text().splitlines():
            user, start, count = line.split(":")
            assert user == "rootless"
            mapping.extend(range(int(start), int(start) + int(count)))
        runner_id = runner["securityContext"][field]
        assert mapping[runner_id] == runner_id
        assert mapping[1000] == 65535
        assert mapping[1:1000] == list(range(1, 1000))
        assert mapping[1001:] == list(range(1001, 65535))


def test_rootless_mirrors(docker_values, tmp_path):
    containers = docker_values["template"]["spec"]["containers"]
    command = next(c["args"][0] for c in containers if c["name"] == "dind")
    # Run only the unprivileged setup, with a stand-in for the daemon.
    setup = shlex.split(command.split("exec su rootless", 1)[1])[-1]
    origin = "registry.example.com"
    entrypoint = tmp_path / "dockerd-entrypoint.sh"
    entrypoint.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    entrypoint.chmod(0o755)
    args = subprocess.check_output(
        ["sh", "-ec", setup.replace("${RUNNERS_MCR_DOMAIN}", origin)],
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"}, text=True,
    )
    assert "containerd-snapshotter=true" in args.splitlines()
    hub_mirror = "dockerhub-mirror.kube-system.svc.cluster.local:5000"
    assert f"--registry-mirror=http://{hub_mirror}" in args.splitlines()
    config = tmp_path / ".config/docker"
    assert list((config / "certs.d").iterdir()) == [config / "certs.d" / origin]
    cache = "runner-cache.runner-cache.svc.cluster.local"
    hosts = config / "certs.d" / origin / "hosts.toml"
    assert tomllib.loads(hosts.read_text()) == {
        "server": f"https://{origin}",
        "host": {f"http://{cache}:5001/v2/mcr": {"capabilities": ["pull", "resolve"], "override_path": True}},
    }
    assert json.loads((config / "daemon.json").read_text()) == {
        "insecure-registries": [hub_mirror, f"{cache}:5000", f"{cache}:5001"],
    }


def storage_mi(value):
    if value.endswith("Gi"):
        return int(value.removesuffix("Gi")) * 1024
    return int(value.removesuffix("Mi"))


def test_plain_headroom(slots, docker_values):
    quota, limits = yaml.safe_load_all((RUNNERS / "platform/app/limits.yaml").read_text())
    hard = quota["spec"]["hard"]
    plain = [s for s in slots if s["id"] != "org" and not s.get("disabled")]
    jobs = sum(s.get("maxRunners", 2) for s in plain)
    # Every enabled input has one listener. Docker inputs have a second.
    listeners = 1 + sum(2 if s.get("docker") else 1 for s in slots if not s.get("disabled"))
    overhead = listeners + 1  # controller
    assert int(hard["pods"]) * 10 >= (jobs + overhead) * 11
    defaults = limits["spec"]["limits"][0]
    controller = yaml.safe_load((RUNNERS / "controller/app/helmrelease.yaml").read_text())
    controller_resources = controller["spec"]["values"]["resources"]
    listener = docker_values["listenerTemplate"]["spec"]["containers"][0]["resources"]
    # Plain jobs use the same runner resources as slot 2's Docker set, without the daemon.
    runner, = named(docker_values["template"]["spec"]["containers"], "runner")
    runner = runner["resources"]
    for kind, default in (("requests", "defaultRequest"), ("limits", "default")):
        for resource in ("memory", "ephemeral-storage"):
            total_mi = jobs * storage_mi(runner[kind][resource])
            total_mi += listeners * storage_mi(listener[kind].get(resource, defaults[default][resource]))
            total_mi += storage_mi(controller_resources[kind].get(resource, defaults[default][resource]))
            assert storage_mi(hard[f"{kind}.{resource}"]) * 10 >= total_mi * 11


def test_dind_limits(slots, docker_values):
    daemon, = named(docker_values["template"]["spec"]["containers"], "dind")
    limits = daemon["resources"]["limits"]
    assert (limits["cpu"], limits["memory"]) == ("2", "6Gi")
    assert daemon["resources"]["requests"] == {"cpu": "100m", "memory": "1Gi", "ephemeral-storage": "4Gi"}
    assert any(s["id"] == 5 and s.get("docker") and not s.get("disabled") for s in slots)
    overrides = {
        slot["id"]: (slot.get("dindCpuLimit"), slot.get("dindMemoryLimit"))
        for slot in slots if "dindCpuLimit" in slot or "dindMemoryLimit" in slot
    }
    assert overrides == {5: ("6", "12Gi")}


def test_docker_headroom(slots, docker_values):
    quota = yaml.safe_load((DOCKER / "platform/app/quota.yaml").read_text())["spec"]["hard"]
    runner, daemon = [c["resources"]["limits"] for c in named(docker_values["template"]["spec"]["containers"], "runner", "dind")]
    cpu = memory_mi = total_jobs = 0
    for slot in slots:
        org = slot["id"] == "org"
        if slot.get("disabled") or not (slot.get("docker") or org):
            continue
        jobs = slot.get("dockerMaxRunners", slot.get("maxRunners", 2))
        total_jobs += jobs
        runner_memory = "16Gi" if org else runner["memory"]
        cpu += jobs * (int(runner["cpu"]) + int(slot.get("dindCpuLimit", daemon["cpu"])))
        daemon_memory = slot.get("dindMemoryLimit", daemon["memory"])
        memory_mi += jobs * (storage_mi(runner_memory) + storage_mi(daemon_memory))
    assert int(quota["limits.cpu"]) * 10 >= cpu * 11
    assert storage_mi(quota["limits.memory"]) * 10 >= memory_mi * 11
    # Include the retained 20Gi local claim and allow 10% extra per-pod claims.
    pod = docker_values["template"]["spec"]
    work, = named(pod["volumes"], "work")
    size = work["ephemeral"]["volumeClaimTemplate"]["spec"]["resources"]["requests"]["storage"]
    claims = int(quota["persistentvolumeclaims"]) - 1
    assert claims * 10 >= total_jobs * 11
    assert storage_mi(quota["requests.storage"]) >= claims * storage_mi(size) + storage_mi("20Gi")
    # Kubernetes charges the larger of regular-container sum and init-container max.
    cleanup = yaml.safe_load((DOCKER / "platform/app/runners-disk-cleanup.yaml").read_text())
    cleanup_resources = cleanup["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["resources"]
    for kind in ("requests", "limits"):
        regular = sum(storage_mi(c["resources"][kind]["ephemeral-storage"]) for c in pod["containers"])
        init = max(storage_mi(c["resources"][kind]["ephemeral-storage"]) for c in pod["initContainers"])
        total = total_jobs * max(regular, init) + storage_mi(cleanup_resources[kind]["ephemeral-storage"])
        assert storage_mi(quota[f"{kind}.ephemeral-storage"]) * 10 >= total * 11


def test_docker_tun_capacity():
    quota = yaml.safe_load((DOCKER / "platform/app/quota.yaml").read_text())["spec"]["hard"]
    plugin = RUNNERS.parent / "kube-system/generic-device-plugin/app/helmrelease.yaml"
    controllers = yaml.safe_load(plugin.read_text())["spec"]["values"]["controllers"]
    args = controllers["generic-device-plugin"]["containers"]["app"]["args"]
    device = yaml.safe_load(args[args.index("--device") + 1])
    assert device["name"] == "tun"
    assert device["groups"][0]["count"] >= int(quota["pods"]) + 1


def test_legacy_docker_storage_is_retained_for_cleanup_and_rollback():
    platform = DOCKER / "platform/app"
    pv, pvc = yaml.safe_load_all((platform / "storage.yaml").read_text())
    assert pv["spec"]["local"]["path"] == "/var/mnt/builders/runners"
    assert pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
    assert pv["spec"]["storageClassName"] == pvc["spec"]["storageClassName"] == "builders-local"
    assert pv["spec"]["claimRef"] == {"namespace": "actions-runners-docker", "name": pvc["metadata"]["name"]}
    assert pvc["spec"]["volumeName"] == pv["metadata"]["name"]
    cleanup = yaml.safe_load((platform / "runners-disk-cleanup.yaml").read_text())
    volumes = cleanup["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"]
    runners, = named(volumes, "runners")
    assert runners["persistentVolumeClaim"]["claimName"] == pvc["metadata"]["name"] == "arc-docker-work"


def test_source_stays_values_only(docker_values):
    pod = docker_values["template"]["spec"]
    assert not any("hostPath" in volume for volume in pod["volumes"])
    # The retired standalone release must not return.
    assert not (DOCKER / "runner").exists()
    assert not list(SOURCE.glob("kustomization.y*ml"))


def test_slot_2_docker_set(slots):
    slot, = [s for s in slots if s["id"] == 2]
    assert slot["docker"] is True
    assert (slot["maxRunners"], slot["dockerMaxRunners"]) == (1, 1)


def test_generated_runner_storage(slots):
    """Render all enabled slots and check storage in the generated pod specs."""
    operator = shutil.which("flux-operator")
    if operator is None:
        pytest.skip("flux-operator CLI is not installed")
    build = subprocess.check_output(
        ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", RUNNERS / "scale-sets/app"],
        text=True,
    )
    # Fake the substituted variables and give every URL input its own value.
    for name in ("RUNNERS_GHCR_DOMAIN", "RUNNERS_GHCR_OWNER", "RUNNERS_MCR_DOMAIN"):
        build = build.replace("${" + name + "}", "registry.example.com" if "DOMAIN" in name else "example-owner")
    resource_set = yaml.safe_load(build)
    for slot in resource_set["spec"]["inputs"]:
        if "url" in slot:
            slot["url"] = f"https://example.com/org/repo-{slot['id']}"
    rendered = subprocess.run(
        [operator, "build", "rset", "-f", "-"], input=yaml.safe_dump(resource_set),
        capture_output=True, text=True, check=True,
    ).stdout
    releases = [d for d in yaml.safe_load_all(rendered) if d and d["kind"] == "HelmRelease"]
    docker = [r for r in releases if r["spec"].get("targetNamespace") == "actions-runners-docker"]
    plain = [r for r in releases if r not in docker]
    expected = {s["id"] for s in slots if (s.get("docker") or s["id"] == "org") and not s.get("disabled")}
    assert len(docker) == len(expected) >= 10
    assert len(plain) == sum(s["id"] != "org" and not s.get("disabled") for s in slots)
    storage_classes = RUNNERS.parent / "openebs-system/openebs/app/zfs-storageclass.yaml"
    work_class, = [s for s in yaml.safe_load_all(storage_classes.read_text()) if s["metadata"]["name"] == "openebs-zfs-16k"]
    assert work_class["parameters"]["recordsize"] == "16k"
    assert work_class["reclaimPolicy"] == "Delete"
    for release in plain:
        pod = release["spec"]["values"]["template"]["spec"]
        work, = named(pod["volumes"], "work")
        assert work["ephemeral"]["volumeClaimTemplate"]["spec"] == {
            "accessModes": ["ReadWriteOnce"],
            "storageClassName": "openebs-zfs-16k",
            "resources": {"requests": {"storage": "9Gi"}},
        }
        runner, = named(pod["containers"], "runner")
        assert {"name": "work", "mountPath": "/home/runner/_work"} in runner["volumeMounts"]
    for release in docker:
        pod = release["spec"]["values"]["template"]["spec"]
        containers = [c["name"] for c in pod["containers"]]
        inits = [c["name"] for c in pod.get("initContainers", [])]
        where = release["metadata"]["name"]
        assert len(containers) == len(set(containers)), where
        assert len(inits) == len(set(inits)), where
        assert {"runner", "dind"} <= set(containers), where
        for container in pod["containers"]:
            paths = [m["mountPath"] for m in container.get("volumeMounts", [])]
            assert len(paths) == len(set(paths)), (where, container["name"])
            assert not any(e["name"] == "POD_NAME" for e in container.get("env", [])), (where, container["name"])
        names = [v["name"] for v in pod["volumes"]]
        assert len(names) == len(set(names)), where
        assert_docker_job_mounts(pod)
        assert not any("hostPath" in volume for volume in pod["volumes"]), where
    assert "k3s-runner-docker" in {r["metadata"]["name"] for r in docker}


def test_dockerhub_mirror_init_targets_the_mounted_folder():
    deploy = yaml.safe_load(
        (RUNNERS.parent / "kube-system/dockerhub-mirror/app/deployment.yaml").read_text()
    )
    pod = deploy["spec"]["template"]["spec"]
    init = pod["initContainers"][0]
    mount = next(m for m in init["volumeMounts"] if m["name"] == "disk")
    assert "subPath" not in mount
    script = init["command"][-1]
    # The mount is the hostPath folder itself: a subfolder of it does not exist.
    assert script == f"chmod 0700 {mount['mountPath']} && chown 1000:1000 {mount['mountPath']}"
    registry = next(c for c in pod["containers"] if c["name"] == "registry")
    assert all("subPath" not in m for m in registry["volumeMounts"])
