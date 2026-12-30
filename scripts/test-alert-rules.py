#!/usr/bin/env python3
"""Run the committed promtool tests against the actual PrometheusRule manifests.

Each fixture in scripts/tests/ names the manifest it tests in RULES below. The `spec` of the
manifest is extracted into rules.yaml, which the fixture lists as its only rule_file. A
PrometheusRule anywhere under kubernetes/ without a fixture fails the run, so a new rule ships its tests.
"""

import pathlib
import subprocess
import sys
import tempfile

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
TESTS = ROOT / "scripts/tests"
APPS = "kubernetes/apps"
KUBERNETES = "kubernetes"
# Pinned promtool: the Prometheus release that ships it, by version and digest.
IMAGE = "quay.io/prometheus/prometheus:v3.9.1@sha256:1f0f50f06acaceb0f5670d2c8a658a599affe7b0d8e78b898c1035653849a702"

RULES = {
    "trivy-alerts.yaml": f"{APPS}/security/trivy-operator/app/prometheusrule.yaml",
    "flux-alerts.yaml": f"{APPS}/observability/kube-prometheus-stack/app/flux-prometheusrule.yaml",
    "volsync-alerts.yaml": f"{APPS}/observability/kube-prometheus-stack/app/volsync-prometheusrule.yaml",
    "builders-disk-alerts.yaml": f"{APPS}/observability/kube-prometheus-stack/app/builders-disk-prometheusrule.yaml",
    "scratch-pool-alerts.yaml": f"{APPS}/observability/kube-prometheus-stack/app/scratch-pool-prometheusrule.yaml",
    "data-pool-alerts.yaml": f"{APPS}/observability/kube-prometheus-stack/app/data-pool-prometheusrule.yaml",
    "cnpg-backup-alerts.yaml": f"{APPS}/observability/kube-prometheus-stack/app/cnpg-prometheusrule.yaml",
    "cnpg-alerts.yaml": f"{APPS}/database/cnpg/app/prometheusrule.yaml",
    "cloudflare-dns-alerts.yaml": f"{APPS}/network/cloudflare-dns/app/prometheusrule.yaml",
    "gatus-alerts.yaml": f"{APPS}/observability/gatus/app/prometheusrule.yaml",
    "cert-expiry-alerts.yaml": f"{APPS}/observability/blackbox-exporter/app/prometheusrule.yaml",
    "truenas-alerts.yaml": f"{APPS}/external-services/truenas/app/prometheusrule.yaml",
    "scrutiny-alerts.yaml": f"{APPS}/observability/scrutiny/app/prometheusrule.yaml",
    "vm-alerts.yaml": f"{APPS}/observability/vm-monitoring/app/prometheusrule.yaml",
}


def rule_documents(path):
    """Every PrometheusRule document in a manifest, found by parsing the YAML."""
    return [
        doc
        for doc in yaml.safe_load_all(path.read_text())
        if isinstance(doc, dict) and doc.get("kind") == "PrometheusRule"
    ]


def prometheus_rules(root=ROOT):
    """Map each manifest under kubernetes/ that holds a PrometheusRule to its document count."""
    found = {}
    for path in sorted(p for pattern in ("*.yaml", "*.yml") for p in (root / KUBERNETES).rglob(pattern)):
        try:
            count = len(rule_documents(path))
        except yaml.YAMLError:
            # Templated or otherwise unparseable: cannot be a Flux-applied manifest; skip.
            continue
        if count:
            found[str(path.relative_to(root))] = count
    return found


def coverage_problems(found, mapped):
    """Messages for manifests that lack a fixture or hold more than one PrometheusRule."""
    problems = [
        f"{rule}: no promtool fixture; add one to scripts/tests and to RULES"
        for rule in sorted(set(found) - set(mapped))
    ]
    problems += [
        f"{rule}: {count} PrometheusRule documents; the test maps one per file, split it"
        for rule, count in sorted(found.items())
        if count > 1
    ]
    return problems


def run(fixture, rule):
    with tempfile.TemporaryDirectory(prefix="alert-rules-test-") as directory:
        path = pathlib.Path(directory)
        path.chmod(0o755)  # The promtool container runs as a non-root user.
        (resource,) = rule_documents(ROOT / rule)
        (path / "rules.yaml").write_text(yaml.safe_dump({"groups": resource["spec"]["groups"]}))
        (path / "tests.yaml").write_text((TESTS / fixture).read_text())
        print(f"== {fixture} ({rule})", flush=True)
        return subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", "promtool", "-v", f"{path}:/work:ro",
             IMAGE, "test", "rules", "/work/tests.yaml"],
        ).returncode == 0


def main():
    failed = []
    for problem in coverage_problems(prometheus_rules(), set(RULES.values())):
        print(problem, file=sys.stderr)
        failed.append(problem.split(":")[0])
    only = sys.argv[1:]  # Optional: run just these fixtures.
    for fixture, rule in RULES.items():
        if only and fixture not in only:
            continue
        if not run(fixture, rule):
            failed.append(fixture)
    if failed:
        print("FAILED: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
