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


def test_down_touches_only_live_tools(tmp_path):
    fx = fixture(tmp_path, MIXED)
    out = commands(run(tmp_path, fx, "down", "--hold", "tools-held", "--dry-run"))
    assert "flux suspend kustomization tools-live -n flux-system" in out
    assert "kubectl -n tools scale deployment tools-live --replicas=0" in out
    for held in ("zero", "hrsusp", "kssusp", "allsusp", "held"):
        assert not any(f"tools-{held} " in c + " " for c in out), held
    assert "kubectl -n tools delete httproute --all" in out


def test_up_restores_only_what_down_took(tmp_path):
    fx = fixture(tmp_path, MIXED)
    # Real (non dry-run) down needs flux/kubectl: write the state the way down does, then dry-run up.
    run(tmp_path, fx, "down", "--hold", "tools-held", "--dry-run")
    state = tmp_path / "state"
    rec = run(tmp_path, fx, "down", "--hold", "tools-held", "--dry-run").stdout
    lines = [ln.strip() for ln in rec.splitlines() if ln.startswith("  tools-")]
    state.mkdir(exist_ok=True)
    (state / "tools.tsv").write_text("\n".join(lines) + "\n")
    out = run(tmp_path, fx, "up", "--dry-run")
    cmds = commands(out)
    assert "flux resume helmrelease tools-live -n tools" in cmds
    assert cmds[-1] == "kubectl -n tools scale deployment tools-live --replicas=2"
    # scale comes after every resume, so a reapplied chart default cannot win
    assert max(i for i, c in enumerate(cmds) if "resume" in c) < min(i for i, c in enumerate(cmds) if "scale" in c)
    for held in ("zero", "hrsusp", "kssusp", "allsusp", "held"):
        assert not any(f"tools-{held} " in c + " " for c in cmds), held
        assert f"left down (was down or held before the takedown): tools-{held}" in out.stdout


def test_zero_replicas_with_active_helmrelease_is_held(tmp_path):
    fx = fixture(tmp_path, {"tools-zero": (False, False, 0)})
    r = run(tmp_path, fx, "down", "--dry-run")
    assert "tools-zero\tfalse\tfalse\t0\theld" in r.stdout
    assert "flux suspend" not in r.stdout
    assert "scale" not in r.stdout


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
    for held in ("zero", "hrsusp", "kssusp", "allsusp", "held"):
        assert f"tools-{held} " not in calls + " ", held
    assert not (tmp_path / "state" / "tools.tsv").exists()
