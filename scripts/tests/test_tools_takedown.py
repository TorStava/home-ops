"""scripts/tools-takedown over fixture state: mixed prior states, in dry-run (no cluster)."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools-takedown"
pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")


def fixture(tmp_path, tools):
    """tools: name -> (ks_suspended, hr_suspended, replicas)."""
    d = tmp_path / "fx"
    d.mkdir()
    ks = [{"metadata": {"name": "tools-platform"}, "spec": {"targetNamespace": "tools"}}]
    hr, dep = [], []
    for n, (k, h, r) in tools.items():
        ks.append({"metadata": {"name": n}, "spec": {"targetNamespace": "tools", "suspend": k}})
        hr.append({"metadata": {"name": n}, "spec": {"suspend": h}})
        dep.append({"metadata": {"name": n}, "spec": {"replicas": r}})
    for f, items in (("ks", ks), ("hr", hr), ("deploy", dep)):
        (d / f"{f}.json").write_text(json.dumps({"items": items}))
    return d


def run(tmp_path, fx, *args, check=True):
    env = dict(os.environ, TOOLS_STATE=str(tmp_path / "state"), TOOLS_FIXTURE_DIR=str(fx))
    r = subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)
    if check:
        assert r.returncode == 0, r.stderr
    return r


MIXED = {
    "tools-live": (False, False, 2),
    "tools-zero": (False, False, 0),  # stopped by scaling only: HelmRelease still active
    "tools-hrsusp": (False, True, 1),
    "tools-kssusp": (True, False, 1),
    "tools-allsusp": (True, True, 0),
    "tools-held": (False, False, 1),  # under investigation (--hold)
}


def commands(r):
    return [line[2:] for line in r.stdout.splitlines() if line.startswith("+ ")]


def write_state(tmp_path, fx, *down_args):
    """Write the state file the way a real down does (down is dry-run here), return its lines."""
    rec = run(tmp_path, fx, "down", *down_args, "--dry-run").stdout
    lines = [ln.strip() for ln in rec.splitlines() if ln.startswith("  tools-")]
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "tools.tsv").write_text("\n".join(lines) + "\n")


def test_down_stops_every_tool_including_held_and_mixed(tmp_path):
    """The zone goes dark whatever the prior state: no active reconciler and no replicas may remain."""
    fx = fixture(tmp_path, MIXED)
    out = commands(run(tmp_path, fx, "down", "--hold", "tools-held", "--dry-run"))
    for n, (k, h, r) in MIXED.items():
        assert (f"flux suspend kustomization {n} -n flux-system" in out) == (not k), n
        assert (f"flux suspend helmrelease {n} -n tools" in out) == (not h), n
        assert f"kubectl -n tools scale deployment {n} --replicas=0" in out, n
    # the held tool is stopped like the rest
    assert "flux suspend kustomization tools-held -n flux-system" in out
    assert "kubectl -n tools scale deployment tools-held --replicas=0" in out
    # reconcilers are suspended before the routes go, and pods stop after
    i_route = out.index("kubectl -n tools delete httproute --all")
    assert max(i for i, c in enumerate(out) if "suspend" in c) < i_route
    assert min(i for i, c in enumerate(out) if "scale" in c) > i_route


def test_mixed_state_leaves_nothing_serving(tmp_path):
    """Simulate the end state of down's commands over the fixture: every tool has suspended reconcilers, 0 replicas."""
    fx = fixture(tmp_path, MIXED)
    out = commands(run(tmp_path, fx, "down", "--hold", "tools-held", "--dry-run"))
    for n, (k, h, r) in MIXED.items():
        ks = k or f"flux suspend kustomization {n} -n flux-system" in out
        hr = h or f"flux suspend helmrelease {n} -n tools" in out
        rep = 0 if f"kubectl -n tools scale deployment {n} --replicas=0" in out else r
        assert ks and hr and rep == 0, n


def test_up_restores_only_components_active_before(tmp_path):
    fx = fixture(tmp_path, MIXED)
    write_state(tmp_path, fx, "--hold", "tools-held")
    out = run(tmp_path, fx, "up", "--dry-run")
    cmds = commands(out)
    assert sorted(cmds) == sorted([
        "flux resume kustomization tools-hrsusp -n flux-system",
        "flux resume kustomization tools-live -n flux-system",
        "flux resume helmrelease tools-live -n tools",
        "flux resume helmrelease tools-kssusp -n tools",
        "flux resume kustomization tools-zero -n flux-system",
        "kubectl -n tools scale deployment tools-hrsusp --replicas=1",
        "kubectl -n tools scale deployment tools-kssusp --replicas=1",
        "kubectl -n tools scale deployment tools-live --replicas=2",
    ])
    # scale comes after every resume, so a reapplied chart default cannot win
    assert max(i for i, c in enumerate(cmds) if "resume" in c) < min(i for i, c in enumerate(cmds) if "scale" in c)
    assert not any("tools-held " in c + " " or "tools-allsusp " in c + " " for c in cmds)
    assert "left down (held): tools-held" in out.stdout
    assert "left at 0, HelmRelease still suspended (was scaled to 0): tools-zero" in out.stdout


def test_hold_stays_down_through_up(tmp_path):
    fx = fixture(tmp_path, {"tools-held": (False, False, 1)})
    down = commands(run(tmp_path, fx, "down", "--hold", "tools-held", "--dry-run"))
    assert "flux suspend helmrelease tools-held -n tools" in down
    assert "kubectl -n tools scale deployment tools-held --replicas=0" in down
    write_state(tmp_path, fx, "--hold", "tools-held")
    assert commands(run(tmp_path, fx, "up", "--dry-run")) == []


def test_zero_replicas_with_active_helmrelease_is_suspended(tmp_path):
    fx = fixture(tmp_path, {"tools-zero": (False, False, 0)})
    r = run(tmp_path, fx, "down", "--dry-run")
    assert "tools-zero\tfalse\tfalse\t0\tdown" in r.stdout
    assert "+ flux suspend helmrelease tools-zero -n tools" in r.stdout
    assert "kubectl -n tools scale deployment tools-zero --replicas=0" in r.stdout


def simulate(tmp_path, fx, cmds, hr_reapplies_chart=2):
    """Apply commands to a model of the cluster: resuming a HelmRelease reconciles the chart (replicas -> chart count)."""
    deps = {d["metadata"]["name"]: d["spec"]["replicas"] for d in json.loads((fx / "deploy.json").read_text())["items"]}
    hrs = {h["metadata"]["name"]: h["spec"]["suspend"] for h in json.loads((fx / "hr.json").read_text())["items"]}
    for c in cmds:
        w = c.split()
        if w[:3] == ["flux", "suspend", "helmrelease"]:
            hrs[w[3]] = True
        elif w[:3] == ["flux", "resume", "helmrelease"]:
            hrs[w[3]] = False
            deps[w[3]] = hr_reapplies_chart
        elif w[:4] == ["kubectl", "-n", "tools", "scale"]:
            deps[w[5]] = int(w[6].split("=")[1])
    return deps, hrs


def test_reconcile_between_snapshot_and_suspension_is_scaled_down(tmp_path):
    """A tool recorded at 0 with an active HelmRelease was reconciled to 2 replicas after the snapshot."""
    fx = fixture(tmp_path, {"tools-zero": (False, False, 0), "tools-live": (False, False, 1)})
    after = json.loads((fx / "deploy.json").read_text())
    for d in after["items"]:
        d["spec"]["replicas"] = 2
    (fx / "deploy_now.json").write_text(json.dumps(after))
    out = commands(run(tmp_path, fx, "down", "--dry-run"))
    assert "kubectl -n tools scale deployment tools-zero --replicas=0" in out
    assert out.index("flux suspend helmrelease tools-zero -n tools") < out.index(
        "kubectl -n tools scale deployment tools-zero --replicas=0")


def test_up_keeps_recorded_zero_at_zero(tmp_path):
    """After up, a tool recorded at 0 has 0 replicas even though resuming reconciles the chart."""
    fx = fixture(tmp_path, MIXED)
    down = commands(run(tmp_path, fx, "down", "--hold", "tools-held", "--dry-run"))
    write_state(tmp_path, fx, "--hold", "tools-held")
    deps, hrs = simulate(tmp_path, fx, down + commands(run(tmp_path, fx, "up", "--dry-run")))
    assert deps["tools-zero"] == 0 and hrs["tools-zero"] is True  # HelmRelease left suspended, so nothing reconciles it
    assert deps["tools-live"] == 2 and deps["tools-hrsusp"] == 1 and deps["tools-kssusp"] == 1
    assert deps["tools-allsusp"] == 0


def test_second_down_refuses_to_overwrite_state(tmp_path):
    fx = fixture(tmp_path, {"tools-live": (False, False, 1)})
    state = tmp_path / "state"
    state.mkdir()
    (state / "tools.tsv").write_text("tools-live\tfalse\tfalse\t1\tdown\n")
    r = run(tmp_path, fx, "down", "--dry-run", check=False)
    assert r.returncode == 1
    assert "already recorded" in r.stderr


def test_up_without_state_fails(tmp_path):
    fx = fixture(tmp_path, {})
    assert run(tmp_path, fx, "up", "--dry-run", check=False).returncode == 1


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
    for args in (["down", "--hold", "tools-held"], ["up"]):
        r = subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    calls = log.read_text()
    assert "tools-live" in calls and "scale deployment tools-live --replicas=2" in calls
    assert "suspend helmrelease tools-allsusp" not in calls and "resume helmrelease tools-allsusp" not in calls and "tools-held " in calls
    assert "resume helmrelease tools-held" not in calls and "scale deployment tools-held --replicas=1" not in calls
    assert not (tmp_path / "state" / "tools.tsv").exists()
