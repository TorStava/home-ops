"""scripts/tools-takedown over fixtures rendered from the real tool template (no cluster).

The fixture is built from kubernetes/apps/tools/_template/{ks,helmrelease}.yaml.tmpl, so a rename in the template
that the script does not follow fails here. Flux's owner labels are added as Flux adds them.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "tools-takedown"
TEMPLATE = ROOT / "kubernetes/apps/tools/_template"
pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
CHART_REPLICAS = 2  # what a resumed HelmRelease reapplies


def render(name):
    """The Kustomization and HelmRelease of tool <name>, from the template."""
    out = []
    for f in ("ks", "helmrelease"):
        text = (TEMPLATE / f"{f}.yaml.tmpl").read_text().replace("__TOOL__", name).replace("__OWNER_REPO__", name)
        out.append(yaml.safe_load(text))
    return out


def fixture(tmp_path, tools):
    """tools: name -> (ks_suspended, hr_suspended, replicas)."""
    d = tmp_path / "fx"
    d.mkdir()
    ks_items = [{"metadata": {"name": "tools-platform"}, "spec": {"targetNamespace": "tools"}}]
    hr_items, dep_items = [], []
    for n, (k, h, r) in tools.items():
        ks, hr = render(n)
        ks["spec"]["suspend"] = k
        hr["spec"]["suspend"] = h
        hr["metadata"]["labels"] = {  # what Flux stamps on what a Kustomization applies
            "kustomize.toolkit.fluxcd.io/name": ks["metadata"]["name"],
            "kustomize.toolkit.fluxcd.io/namespace": "flux-system",
        }
        dep = {  # app-template: one controller, named after the release
            "metadata": {"name": hr["metadata"]["name"], "labels": {
                "helm.toolkit.fluxcd.io/name": hr["metadata"]["name"], "helm.toolkit.fluxcd.io/namespace": "tools"}},
            "spec": {"replicas": r},
        }
        ks_items.append(ks); hr_items.append(hr); dep_items.append(dep)
    for f, items in (("ks", ks_items), ("hr", hr_items), ("deploy", dep_items)):
        (d / f"{f}.json").write_text(json.dumps({"items": items}))
    return d


def run(tmp_path, fx, *args, check=True):
    env = dict(os.environ, TOOLS_STATE=str(tmp_path / "state"), TOOLS_FIXTURE_DIR=str(fx))
    r = subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)
    if check:
        assert r.returncode == 0, r.stderr
    return r


def commands(r):
    return [line[2:] for line in r.stdout.splitlines() if line.startswith("+ ")]


def write_state(tmp_path, fx, *down_args):
    """Write the state file as a real down does (down is dry-run here)."""
    rec = run(tmp_path, fx, "down", *down_args, "--dry-run").stdout
    lines = [ln.strip() for ln in rec.splitlines() if ln.startswith("  tools-")]
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "tools.tsv").write_text("\n".join(lines) + "\n")


class Cluster:
    """The fixture's end state after commands. A HelmRelease recreates its route and chart replicas on resume."""

    def __init__(self, fx):
        self.ks = {k["metadata"]["name"]: k["spec"].get("suspend", False) for k in json.loads((fx / "ks.json").read_text())["items"]}
        hrs = json.loads((fx / "hr.json").read_text())["items"]
        self.hr = {h["metadata"]["name"]: h["spec"]["suspend"] for h in hrs}
        self.rep = {d["metadata"]["name"]: d["spec"]["replicas"] for d in json.loads((fx / "deploy.json").read_text())["items"]}
        self.routes = {n for n, s in self.hr.items() if not s}

    def apply(self, cmds):
        for c in cmds:
            w = c.split()
            if w[:3] == ["flux", "suspend", "kustomization"]:
                self.ks[w[3]] = True
            elif w[:3] == ["flux", "resume", "kustomization"]:
                self.ks[w[3]] = False
            elif w[:3] == ["flux", "suspend", "helmrelease"]:
                self.hr[w[3]] = True
            elif w[:3] == ["flux", "resume", "helmrelease"]:
                self.hr[w[3]] = False
                self.rep[w[3]] = CHART_REPLICAS
                self.routes.add(w[3])
            elif w[:4] == ["kubectl", "-n", "tools", "scale"]:
                self.rep[w[5]] = int(w[6].split("=")[1])
            elif w[:5] == ["kubectl", "-n", "tools", "delete", "httproute"]:
                self.routes.clear()
            else:
                raise AssertionError(c)


MIXED = {
    "live": (False, False, 1),
    "zero": (False, False, 0),  # stopped by scaling only: HelmRelease still active
    "hrsusp": (False, True, 1),
    "kssusp": (True, False, 1),
    "allsusp": (True, True, 0),
    "held": (False, False, 1),  # under investigation (--hold)
}


def test_down_from_template_leaves_nothing_serving(tmp_path):
    fx = fixture(tmp_path, MIXED)
    c = Cluster(fx)
    c.apply(commands(run(tmp_path, fx, "down", "--hold", "held", "--dry-run")))
    assert c.routes == set()
    assert all(c.hr.values()) and all(v == 0 for v in c.rep.values())
    assert all(c.ks[f"tools-{n}"] for n in MIXED)
    assert c.ks["tools-platform"] is False  # never touched


def test_down_names_come_from_the_cluster(tmp_path):
    """The Kustomization is tools-foo, the HelmRelease and Deployment are foo: each command uses its own name."""
    fx = fixture(tmp_path, {"foo": (False, False, 1)})
    out = commands(run(tmp_path, fx, "down", "--dry-run"))
    assert out == [
        "flux suspend kustomization tools-foo -n flux-system",
        "flux suspend helmrelease foo -n tools",
        "kubectl -n tools delete httproute --all",
        "kubectl -n tools scale deployment foo --replicas=0",
    ]


def test_down_then_up_restores_only_previously_active(tmp_path):
    fx = fixture(tmp_path, MIXED)
    c = Cluster(fx)
    c.apply(commands(run(tmp_path, fx, "down", "--hold", "held", "--dry-run")))
    write_state(tmp_path, fx, "--hold", "held")
    up = run(tmp_path, fx, "up", "--dry-run")
    c.apply(commands(up))
    assert c.rep["live"] == 1 and c.rep["hrsusp"] == 1 and c.rep["kssusp"] == 1
    assert c.rep["zero"] == 0 and c.hr["zero"] is True  # recorded 0: HelmRelease left suspended, stays at 0
    assert c.rep["allsusp"] == 0 and c.hr["allsusp"] is True and c.ks["tools-allsusp"] is True
    assert c.ks["tools-live"] is False and c.ks["tools-zero"] is False and c.ks["tools-hrsusp"] is False
    assert c.ks["tools-kssusp"] is True and c.hr["hrsusp"] is True and c.hr["kssusp"] is False
    # held stays down: reconcilers suspended, no replicas, no route
    assert c.ks["tools-held"] and c.hr["held"] and c.rep["held"] == 0 and "held" not in c.routes
    assert c.routes == {"live", "kssusp"}
    cmds = commands(up)
    assert max(i for i, x in enumerate(cmds) if "resume" in x) < min(i for i, x in enumerate(cmds) if "scale" in x)
    assert "left down (held): tools-held" in up.stdout
    assert "left at 0, HelmRelease still suspended (was scaled to 0): tools-zero; resume it with 'flux resume helmrelease zero -n tools'" in up.stdout


def test_reconcile_between_snapshot_and_suspension_is_scaled_down(tmp_path):
    """A tool recorded at 0 with an active HelmRelease was reconciled to 2 replicas after the snapshot."""
    fx = fixture(tmp_path, {"zero": (False, False, 0), "live": (False, False, 1)})
    after = json.loads((fx / "deploy.json").read_text())
    for d in after["items"]:
        d["spec"]["replicas"] = 2
    (fx / "deploy_now.json").write_text(json.dumps(after))
    out = commands(run(tmp_path, fx, "down", "--dry-run"))
    assert out.index("flux suspend helmrelease zero -n tools") < out.index("kubectl -n tools scale deployment zero --replicas=0")


def test_unlabelled_or_ambiguous_ownership_fails_loudly(tmp_path):
    fx = fixture(tmp_path, {"foo": (False, False, 1)})
    hr = json.loads((fx / "hr.json").read_text())
    hr["items"].append(json.loads(json.dumps(hr["items"][0])) | {"metadata": {"name": "dup", "labels": hr["items"][0]["metadata"]["labels"]}})
    (fx / "hr.json").write_text(json.dumps(hr))
    r = run(tmp_path, fx, "down", "--dry-run", check=False)
    assert r.returncode != 0 and "more than one HelmRelease" in r.stderr


def test_second_down_refuses_to_overwrite_state(tmp_path):
    fx = fixture(tmp_path, {"live": (False, False, 1)})
    state = tmp_path / "state"
    state.mkdir()
    (state / "tools.tsv").write_text("tools-live\tlive\tlive\tfalse\tfalse\t1\tdown\n")
    r = run(tmp_path, fx, "down", "--dry-run", check=False)
    assert r.returncode == 1 and "already recorded" in r.stderr


def test_up_without_state_fails(tmp_path):
    assert run(tmp_path, fixture(tmp_path, {}), "up", "--dry-run", check=False).returncode == 1


def test_real_round_trip_with_stub_binaries(tmp_path):
    """down then up without --dry-run, flux and kubectl stubbed: state is written, then consumed."""
    fx = fixture(tmp_path, MIXED)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    for b in ("flux", "kubectl"):
        (bindir / b).write_text(f'#!/bin/sh\necho "{b} $*" >> "{log}"\n')
        (bindir / b).chmod(0o755)
    env = dict(os.environ, TOOLS_STATE=str(tmp_path / "state"), TOOLS_FIXTURE_DIR=str(fx),
               PATH=f"{bindir}:{os.environ['PATH']}")
    for args in (["down", "--hold", "held"], ["up"]):
        r = subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert "scale deployment live --replicas=1" in calls
    assert "resume helmrelease held" not in calls and "scale deployment held --replicas=1" not in calls
    assert "resume helmrelease allsusp" not in calls
    assert not (tmp_path / "state" / "tools.tsv").exists()


def test_hold_matches_any_of_the_tool_names_and_rejects_unknown(tmp_path):
    fx = fixture(tmp_path, {"foo": (False, False, 1)})
    for name in ("tools-foo", "foo"):
        assert "\theld" in run(tmp_path, fx, "down", "--hold", name, "--dry-run").stdout
    r = run(tmp_path, fx, "down", "--hold", "nope", "--dry-run", check=False)
    assert r.returncode == 2 and "no such tool" in r.stderr
