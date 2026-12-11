"""Restore and verify one local restic backup in the scratch namespace."""

import datetime
import json
import os
from pathlib import Path
import ssl
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

APPS = ("recyclarr", "prowlarr")
STORAGE_CLASS = "openebs-zfs-128k"
CAPACITY = "1Gi"
SNAPSHOT_GROUP = "snapshot.storage.k8s.io"
DESTINATION_API = "volsync.backube/v1alpha1"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def api(method, collection, name="", body=None):
    request = Request(
        f"https://kubernetes.default.svc/{collection}{name}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bearer " + (SERVICE_ACCOUNT / "token").read_text().strip(),
            "Content-Type": "application/json",
        },
        method=method,
    )
    try:
        context = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
        with urlopen(request, context=context, timeout=10) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 404 and method in ("GET", "DELETE"):
            return None
        raise RuntimeError(f"{method} {collection}{name} failed (HTTP {error.code})") from None


def wait_for(description, timeout, check):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(5)
    raise TimeoutError(description)


def restore(app, name, namespace, owner):
    core = f"api/v1/namespaces/{namespace}/"
    destinations = f"apis/{DESTINATION_API}/namespaces/{namespace}/replicationdestinations/"
    claims = core + "persistentvolumeclaims/"
    pods = core + "pods/"
    created = []

    def create(collection, version, kind, spec):
        # Track before POST so a lost response still allows cleanup.
        created.append(collection)
        api("POST", collection, body={
            "apiVersion": version,
            "kind": kind,
            "metadata": {
                "name": name,
                "labels": {"app.kubernetes.io/name": "volsync-restore-test"},
                "ownerReferences": [owner],
            },
            "spec": spec,
        })

    def restored_snapshot():
        status = (api("GET", destinations, name) or {}).get("status") or {}
        image = status.get("latestImage") or {}
        if status.get("lastManualSync") == "verify-latest":
            if image.get("kind") != "VolumeSnapshot" or image.get("apiGroup") != SNAPSHOT_GROUP:
                raise RuntimeError("VolSync did not return a VolumeSnapshot")
            return image["name"]
        return None

    def verification_passed():
        status = (api("GET", pods, name) or {}).get("status") or {}
        phase = status.get("phase")
        if phase in ("Succeeded", "Failed"):
            for container in status.get("containerStatuses", []):
                terminated = container.get("state", {}).get("terminated", {})
                if terminated.get("message"):
                    print(terminated["message"].strip(), flush=True)
        if phase == "Failed":
            raise RuntimeError("Verifier rejected the restore or failed to run")
        return phase == "Succeeded"

    try:
        create(destinations, DESTINATION_API, "ReplicationDestination", {
            "trigger": {"manual": "verify-latest"},
            "restic": {
                "repository": f"{app}-volsync-local-secret",
                "copyMethod": "Snapshot",
                "volumeSnapshotClassName": os.environ["SNAPSHOT_CLASS"],
                "storageClassName": STORAGE_CLASS,
                "cacheStorageClassName": STORAGE_CLASS,
                "accessModes": ["ReadWriteOnce"],
                "cacheAccessModes": ["ReadWriteOnce"],
                "capacity": CAPACITY,
                "cacheCapacity": "2Gi",
                "cleanupCachePVC": True,
                "cleanupTempPVC": True,
            },
        })
        snapshot = wait_for("VolSync restore timed out", 1800, restored_snapshot)
        create(claims, "v1", "PersistentVolumeClaim", {
            "storageClassName": STORAGE_CLASS,
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": CAPACITY}},
            "dataSource": {"apiGroup": SNAPSHOT_GROUP, "kind": "VolumeSnapshot", "name": snapshot},
        })
        create(pods, "v1", "Pod", {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "containers": [{
                "name": "verify",
                "image": os.environ["VERIFY_IMAGE"],
                "command": ["python", "-u", "-c", Path(__file__).with_name("verify.py").read_text()],
                "securityContext": {
                    "runAsUser": 0,
                    "readOnlyRootFilesystem": True,
                    "allowPrivilegeEscalation": False,
                    "capabilities": {"drop": ["ALL"], "add": ["DAC_OVERRIDE"]},
                    "seccompProfile": {"type": "RuntimeDefault"},
                },
                "resources": {"requests": {"cpu": "10m", "memory": "32Mi"}, "limits": {"memory": "64Mi"}},
                "volumeMounts": [{"name": "restored", "mountPath": "/restored", "readOnly": True}],
            }],
            "volumes": [{"name": "restored", "persistentVolumeClaim": {"claimName": name, "readOnly": True}}],
        })
        wait_for("Scratch PVC or verifier timed out", 480, verification_passed)
    finally:
        # Stop the reader before deleting its PVC, then remove the destination and its snapshot.
        for collection in reversed(created):
            obj = api("GET", collection, name)
            if obj is None:
                continue
            metadata = obj["metadata"]
            if not any(ref["uid"] == owner["uid"] for ref in metadata.get("ownerReferences", [])):
                raise RuntimeError(f"Unexpected owner for {collection}{name}")
            api("DELETE", collection, name, {
                "preconditions": {"uid": metadata["uid"]},
                "propagationPolicy": "Foreground",
            })
            wait_for(f"Cleanup timed out for {collection}{name}", 90,
                     lambda: api("GET", collection, name) is None)


def main():
    today = datetime.datetime.now(datetime.timezone.utc)
    app = APPS[(today.year * 12 + today.month - 1) % len(APPS)]
    uid = os.environ["JOB_UID"]
    owner = {"apiVersion": "batch/v1", "kind": "Job", "name": os.environ["JOB_NAME"], "uid": uid}
    name = f"restore-{uid}"
    print(f"Checking the latest local backup of {app} ({name})", flush=True)
    restore(app, name, os.environ["NAMESPACE"], owner)
    print(f"Restore passed and scratch resources were removed for {app}", flush=True)


if __name__ == "__main__":
    main()
