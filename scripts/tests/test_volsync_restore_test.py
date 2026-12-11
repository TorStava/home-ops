"""Exercise the restore runner against a fake API and the verifier against scratch files."""

import importlib.util
import os
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

APP_DIR = (
    Path(__file__).resolve().parents[2]
    / "kubernetes/apps/volsync-system/restore-test/app"
)
NAMESPACE = "volsync-restore-test"
OWNER = {"apiVersion": "batch/v1", "kind": "Job", "name": "test-job", "uid": "job-uid"}

spec = importlib.util.spec_from_file_location("restore", APP_DIR / "restore.py")
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)


class ScratchAPI:
    def __init__(self, snapshot_ready, verifier_phase):
        self.snapshot_ready = snapshot_ready
        self.verifier_phase = verifier_phase
        self.objects = {}
        self.created = {}
        self.deleted = []

    def __call__(self, method, collection, name="", body=None):
        assert collection.split("/namespaces/")[1].split("/")[0] == NAMESPACE
        resource = collection.rstrip("/").split("/")[-1]
        if method == "POST":
            assert resource not in self.objects
            assert body["metadata"]["ownerReferences"] == [OWNER]
            body["metadata"]["uid"] = f"{resource}-uid"
            if resource == "replicationdestinations" and self.snapshot_ready:
                body["status"] = {
                    "lastManualSync": "verify-latest",
                    "latestImage": {
                        "apiGroup": "snapshot.storage.k8s.io",
                        "kind": "VolumeSnapshot",
                        "name": "restored-snapshot",
                    },
                }
            if resource == "pods":
                body["status"] = {"phase": self.verifier_phase}
            self.objects[resource] = self.created[resource] = body
        elif method == "GET":
            return self.objects.get(resource)
        else:
            assert method == "DELETE"
            assert name == self.objects[resource]["metadata"]["name"]
            assert body == {
                "preconditions": {"uid": f"{resource}-uid"},
                "propagationPolicy": "Foreground",
            }
            self.deleted.append(resource)
            del self.objects[resource]


@pytest.mark.parametrize(
    "snapshot_ready,verifier_phase,error,message",
    [
        (True, "Succeeded", None, None),
        (False, "Pending", TimeoutError, "VolSync restore timed out"),
        (True, "Failed", RuntimeError, "Verifier rejected the restore"),
    ],
)
def test_restore_cleanup(monkeypatch, snapshot_ready, verifier_phase, error, message):
    api = ScratchAPI(snapshot_ready, verifier_phase)
    elapsed = 0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    monkeypatch.setattr(restore, "api", api)
    monkeypatch.setattr(restore, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep))
    monkeypatch.setenv("SNAPSHOT_CLASS", "test-snapshotclass")
    monkeypatch.setenv("VERIFY_IMAGE", "python:test")

    args = ("recyclarr", "restore-test", NAMESPACE, OWNER)
    if error:
        with pytest.raises(error, match=message):
            restore.restore(*args)
    else:
        restore.restore(*args)

    destination = api.created["replicationdestinations"]["spec"]
    assert destination["trigger"] == {"manual": "verify-latest"}
    assert destination["restic"]["copyMethod"] == "Snapshot"
    assert destination["restic"]["repository"] == "recyclarr-volsync-local-secret"
    if snapshot_ready:
        assert api.created["persistentvolumeclaims"]["spec"]["dataSource"] == {
            "apiGroup": "snapshot.storage.k8s.io",
            "kind": "VolumeSnapshot",
            "name": "restored-snapshot",
        }
        pod = api.created["pods"]["spec"]
        assert pod["volumes"][0]["persistentVolumeClaim"] == {
            "claimName": "restore-test",
            "readOnly": True,
        }
        assert pod["containers"][0]["volumeMounts"][0]["readOnly"] is True
        assert api.deleted == ["pods", "persistentvolumeclaims", "replicationdestinations"]
    else:
        assert elapsed == 1800
        assert list(api.created) == api.deleted == ["replicationdestinations"]
    assert not api.objects


@pytest.mark.parametrize(
    "size,valid",
    [(None, False), (1023, False), (1024, True), (1024**3, True), (1024**3 + 1, False)],
)
def test_verifier_size_bounds(monkeypatch, tmp_path, size, valid):
    if size is not None:
        with (tmp_path / "sample").open("wb") as file:
            file.truncate(size)

    walk = os.walk
    termination_log = tmp_path / "termination-log"
    write_text = Path.write_text

    def walk_scratch(path, **kwargs):
        assert path == "/restored"
        return walk(tmp_path, **kwargs)

    def write_result(path, data):
        assert path == Path("/dev/termination-log")
        return write_text(termination_log, data)

    monkeypatch.setattr(os, "walk", walk_scratch)
    monkeypatch.setattr(Path, "write_text", write_result)
    if valid:
        runpy.run_path(str(APP_DIR / "verify.py"))
    else:
        with pytest.raises(SystemExit, match="outside the expected range"):
            runpy.run_path(str(APP_DIR / "verify.py"))

    count = int(size is not None)
    assert termination_log.read_text() == (
        f"Restore contains {count} regular files totalling {size or 0} bytes\n"
    )
