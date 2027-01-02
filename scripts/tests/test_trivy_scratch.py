"""Guard Trivy's scratch claims and the persistent database storage classes."""

from pathlib import Path

import pytest
import yaml

APP = Path(__file__).resolve().parents[2] / "kubernetes/apps/security/trivy-operator"
SCRATCH_CLASS = "openebs-zfs-16k-scratch"
DATA_CLASS = "openebs-zfs-128k"


@pytest.fixture
def release():
    return yaml.safe_load((APP / "app/helmrelease.yaml").read_text())["spec"]


def test_operator_scratch(release):
    cache, = [v for v in release["values"]["volumes"] if v["name"] == "cache-policies"]
    claim = cache["ephemeral"]["volumeClaimTemplate"]["spec"]
    assert claim["storageClassName"] == SCRATCH_CLASS


def test_server_scratch(release):
    patch, = [
        patch
        for renderer in release["postRenderers"]
        for patch in renderer["kustomize"]["patches"]
        if patch["target"] == {"kind": "StatefulSet", "name": "trivy-server"}
    ]
    guard, replacement = yaml.safe_load(patch["patch"])
    assert guard == {
        "op": "test",
        "path": "/spec/template/spec/volumes/0/name",
        "value": "tmp-data",
    }
    assert replacement["op"] == "replace"
    assert replacement["path"] == "/spec/template/spec/volumes/0"
    volume = replacement["value"]
    assert volume["name"] == "tmp-data"
    claim = volume["ephemeral"]["volumeClaimTemplate"]["spec"]
    assert claim["storageClassName"] == SCRATCH_CLASS


def test_scan_scratch():
    objects = list(yaml.safe_load_all((APP / "scratch/scan-scratch.yaml").read_text()))
    policy, = [obj for obj in objects if obj["kind"] == "MutatingAdmissionPolicy"]
    binding, = [obj for obj in objects if obj["kind"] == "MutatingAdmissionPolicyBinding"]
    assert binding["spec"]["policyName"] == policy["metadata"]["name"]
    spec = policy["spec"]
    assert spec["matchConstraints"] == {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "security"}},
        "objectSelector": {"matchLabels": {
            "app.kubernetes.io/managed-by": "trivy-operator",
            "vulnerabilityReport.scanner": "Trivy",
        }},
        "resourceRules": [{
            "apiGroups": ["batch"],
            "apiVersions": ["v1"],
            "operations": ["CREATE"],
            "resources": ["jobs"],
        }],
    }
    assert spec["matchConditions"] == [{
        "name": "scan-job",
        "expression": "object.metadata.name.startsWith('scan-vulnerabilityreport-')",
    }]
    mutation, = spec["mutations"]
    assert mutation["patchType"] == "JSONPatch"
    expression = mutation["jsonPatch"]["expression"]
    # Both generated emptyDirs pass through the same ephemeral claim template.
    assert "v.name in ['tmp', 'scanresult'] && has(v.emptyDir)" in expression
    assert f"storageClassName: '{SCRATCH_CLASS}'," in expression
    assert "requests: {'storage': v.name == 'tmp' ? '20Gi' : '2Gi'}" in expression


def test_persistent_databases(release):
    values = release["values"]
    assert values["trivy"]["storageClassEnabled"] is True
    assert values["trivy"]["storageClassName"] == DATA_CLASS
    java_db = yaml.safe_load((APP / "app/java-db.yaml").read_text())
    assert java_db["kind"] == "PersistentVolumeClaim"
    assert java_db["spec"]["storageClassName"] == DATA_CLASS
    assert {
        "name": "trivy-java-db",
        "persistentVolumeClaim": {"claimName": java_db["metadata"]["name"]},
    } in values["trivyOperator"]["scanJobCustomVolumes"]
