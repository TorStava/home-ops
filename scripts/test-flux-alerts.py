#!/usr/bin/env python3
"""Run the committed Flux PrometheusRule tests against its actual expression."""

import pathlib
import subprocess
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
RULE = ROOT / "kubernetes/apps/observability/kube-prometheus-stack/app/flux-prometheusrule.yaml"
TEST = ROOT / "scripts/tests/flux-alerts.yaml"
IMAGE = "quay.io/prometheus/prometheus:v3.9.1@sha256:1f0f50f06acaceb0f5670d2c8a658a599affe7b0d8e78b898c1035653849a702"

with tempfile.TemporaryDirectory(prefix="flux-alert-test-") as directory:
    path = pathlib.Path(directory)
    path.chmod(0o755)  # The promtool container runs as a non-root user.
    resource = yaml.safe_load(RULE.read_text())
    (path / "rules.yaml").write_text(yaml.safe_dump({"groups": resource["spec"]["groups"]}))
    (path / "tests.yaml").write_text(TEST.read_text())
    subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "promtool", "-v", f"{path}:/work:ro",
         IMAGE, "test", "rules", "/work/tests.yaml"],
        check=True,
    )
