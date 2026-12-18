"""Guard the operator's cluster permissions separately from image scan Jobs (#1617)."""

import subprocess
from collections import defaultdict
from pathlib import Path

import yaml

APP = Path(__file__).resolve().parents[2] / "kubernetes/apps/security/trivy-operator/app"


def test_trivy_cluster_access():
    build = subprocess.check_output(["kubectl", "kustomize", APP], text=True)
    objects = list(yaml.safe_load_all(build))
    release, = [obj for obj in objects if obj["kind"] == "HelmRelease"]
    values = release["spec"]["values"]
    assert values["rbac"]["create"] is False
    assert values["trivyOperator"]["scanJobAutomountServiceAccountToken"] is False

    binding, = [obj for obj in objects if obj["kind"] == "ClusterRoleBinding"]
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": "trivy-operator", "namespace": "security"}
    ]
    role, = [
        obj for obj in objects
        if obj["kind"] == "ClusterRole" and obj["metadata"]["name"] == binding["roleRef"]["name"]
    ]
    grants = defaultdict(set)
    for rule in role["rules"]:
        assert not rule.get("resourceNames")
        for group in rule["apiGroups"]:
            for resource in rule["resources"]:
                grants[group, resource].update(rule["verbs"])

    read = {"get", "list", "watch"}
    reports = "aquasecurity.github.io"
    assert grants == {
        ("", "persistentvolumes"): read,
        ("apiextensions.k8s.io", "customresourcedefinitions"): read,
        ("rbac.authorization.k8s.io", "clusterroles"): read,
        ("rbac.authorization.k8s.io", "clusterrolebindings"): read,
        (reports, "clusterrbacassessmentreports"): read,
        (reports, "clustercompliancereports"): read,
        (reports, "clusterconfigauditreports"): read | {"create", "update", "patch", "delete"},
    }
