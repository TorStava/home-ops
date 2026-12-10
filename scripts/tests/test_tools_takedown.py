"""scripts/tools-takedown over fixtures rendered from the real tool template (no cluster).

The Kustomization and HelmRelease come from kubernetes/apps/tools/_template, so a rename in the template that the
script does not follow fails here. Flux's owner labels are added as Flux adds them. flux and kubectl are stubs
that log their arguments; `Cluster` replays that log onto the fixture, and the tests assert the end state.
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
    out = []
    for f in ("ks", "helmrelease"):
        text = (TEMPLATE / f"{f}.yaml.tmpl").read_text().replace("__TOOL__", name).replace("__OWNER_REPO__", name)
        out.append(yaml.safe_load(text))
    return out


def helm_owned(name, hr_name, kind=None, spec=None):
    o = {"metadata": {"name": name, "labels": {"helm.toolkit.fluxcd.io/name": hr_name}}, "spec": spec or {}}
    if kind:
        o["kind"] = kind
    return o


def fixture(tmp_path, tools):
    """tools: name -> (ks_suspended, hr_suspended, replicas, has_route)."""
    d = tmp_path / "fx"
    d.mkdir()
    ks_items = [{"metadata": {"name": "tools-platform"}, "spec": {"targetNamespace": "tools"}}]
    hr_items, wl_items, routes = [], [], []
    for n, (k, h, r, has_route) in tools.items():
        ks, hr = render(n)
        ks["spec"]["suspend"] = k
        hr["spec"]["suspend"] = h
        hr["metadata"]["labels"] = {"kustomize.toolkit.fluxcd.io/name": ks["metadata"]["name"]}
        hn = hr["metadata"]["name"]
        wl_items.append(helm_owned(hn, hn, "Deployment", {"replicas": r}))
        if has_route:
            routes.append(helm_owned(hn, hn, "HTTPRoute", {"hostnames": [f"{n}.example.com"]}) | {"status": {"x": 1}})
        ks_items.append(ks)
        hr_items.append(hr)
    for f, items in (("ks", ks_items), ("hr", hr_items), ("wl", wl_items), ("route", routes)):
        (d / f"{f}.json").write_text(json.dumps({"items": items}))
    return d


def edit(fx, name, fn):
    data = json.loads((fx / name).read_text())
    fn(data["items"])
    (fx / name).write_text(json.dumps(data))


def run(tmp_path, fx, *args, check=True, fail_once=None):
    """Run the script with flux and kubectl stubbed; return (result, logged commands). fail_once: the first call whose
    arguments contain this text fails (and is not logged), once per test."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    log = tmp_path / "calls.log"
    for b in ("flux", "kubectl"):
        (bindir / b).write_text(
            f'#!/bin/sh\nm="${{FAIL_ONCE:-}}"\n'
            f'if [ -n "$m" ] && [ ! -e "{tmp_path}/failed" ]; then case "$*" in *"$m"*) : > "{tmp_path}/failed"; exit 1;; esac; fi\n'
            f'echo "{b} $*" >> "{log}"\n'
        )
        (bindir / b).chmod(0o755)
    log.write_text("")
    env = dict(os.environ, TOOLS_STATE=str(tmp_path / "state"), TOOLS_FIXTURE_DIR=str(fx), PATH=f"{bindir}:{os.environ['PATH']}")
    if fail_once:
        env["FAIL_ONCE"] = fail_once
    r = subprocess.run([str(SCRIPT), *args], env=env, capture_output=True, text=True)
    if check:
        assert r.returncode == 0, r.stderr
    return r, log.read_text().splitlines()


class Cluster:
    """The fixture's state, changed by replaying the logged commands. Resuming a HelmRelease resets replicas to the
    chart's count and does NOT bring a deleted route back: only an apply does. A resumed HelmRelease reconciles
    asynchronously: `flux reconcile` waits for it, otherwise it lands after the last command (a delayed reconcile)."""

    def __init__(self, fx):
        load = lambda f: json.loads((fx / f).read_text())["items"]
        self.ks = {k["metadata"]["name"]: k["spec"].get("suspend", False) for k in load("ks.json")}
        self.hr = {h["metadata"]["name"]: h["spec"]["suspend"] for h in load("hr.json")}
        self.rep = {w["metadata"]["name"]: w["spec"]["replicas"] for w in load("wl.json")}
        self.routes = {r["metadata"]["name"] for r in load("route.json")}
        self.pending = set()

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
                self.pending.add(w[3])
            elif w[:3] == ["flux", "reconcile", "kustomization"]:
                pass
            elif w[:3] == ["flux", "reconcile", "helmrelease"]:
                self.reconcile(w[3])
            elif w[:4] == ["kubectl", "-n", "tools", "scale"]:
                self.rep[w[5]] = int(w[6].split("=")[1])
            elif w[:5] == ["kubectl", "-n", "tools", "delete", "httproute"]:
                self.routes.clear()
            elif w[:5] == ["kubectl", "-n", "tools", "apply", "-f"]:
                f = Path(w[5])
                if not f.exists():  # up has already moved the saved routes aside
                    f = f.parent.with_name("routes.restored") / f.name
                items = json.loads(f.read_text())["items"]
                assert all("status" not in i and "uid" not in i["metadata"] for i in items)
                self.routes |= {i["metadata"]["name"] for i in items}
            else:
                raise AssertionError(c)
        for h in sorted(self.pending):  # the delayed reconcile
            self.reconcile(h)

    def reconcile(self, hr):
        if hr in self.pending:
            self.pending.discard(hr)
            self.rep[hr] = CHART_REPLICAS


# name -> (ks suspended, hr suspended, replicas, route)
MIXED = {
    "live": (False, False, 1, True),
    "zero": (False, False, 0, True),  # stopped by scaling only: HelmRelease still active
    "hrsusp": (False, True, 1, True),  # HelmRelease suspended while the Deployment ran
    "kssusp": (True, False, 1, True),
    "allsusp": (True, True, 0, False),
    "held": (False, False, 1, True),  # under investigation (--hold)
}


def down_up(tmp_path, fx, *down_args):
    c = Cluster(fx)
    _, cmds = run(tmp_path, fx, "down", *down_args)
    c.apply(cmds)
    after_down = (dict(c.ks), dict(c.hr), dict(c.rep), set(c.routes))
    _, cmds = run(tmp_path, fx, "up")
    c.apply(cmds)
    return after_down, c, cmds


def test_down_end_state_leaves_nothing_serving(tmp_path):
    fx = fixture(tmp_path, MIXED)
    (ks, hr, rep, routes), _, _ = down_up(tmp_path, fx, "--hold", "held")
    assert routes == set()
    assert all(hr.values()) and all(v == 0 for v in rep.values())
    assert all(ks[f"tools-{n}"] for n in MIXED)
    assert ks["tools-platform"] is False  # never touched


def test_up_end_state_restores_only_what_the_snapshot_proves(tmp_path):
    fx = fixture(tmp_path, MIXED)
    _, c, cmds = down_up(tmp_path, fx, "--hold", "held")
    assert c.rep == {"live": 1, "zero": 0, "hrsusp": 1, "kssusp": 1, "allsusp": 0, "held": 0}
    assert c.hr == {"live": False, "zero": False, "hrsusp": True, "kssusp": False, "allsusp": True, "held": True}
    assert c.ks == {"tools-platform": False, "tools-live": False, "tools-zero": False, "tools-hrsusp": False,
                    "tools-kssusp": True, "tools-allsusp": True, "tools-held": True}
    # the route comes back whatever the HelmRelease state was (hrsusp: still suspended); held and route-less stay without
    assert c.routes == {"live", "zero", "hrsusp", "kssusp"}
    scale = min(i for i, x in enumerate(cmds) if " scale " in x)
    assert max(i for i, x in enumerate(cmds) if "resume" in x) < scale < min(i for i, x in enumerate(cmds) if "apply" in x)
    assert not (tmp_path / "state" / "tools.tsv").exists()


def test_hrsusp_route_is_restored_while_helmrelease_stays_suspended(tmp_path):
    fx = fixture(tmp_path, {"hrsusp": (False, True, 1, True)})
    _, c, _ = down_up(tmp_path, fx)
    assert c.routes == {"hrsusp"} and c.hr["hrsusp"] is True and c.rep["hrsusp"] == 1


def test_names_come_from_the_cluster(tmp_path):
    """The Kustomization is tools-foo, the HelmRelease and Deployment are foo: each command uses its own name."""
    fx = fixture(tmp_path, {"foo": (False, False, 1, True)})
    r, _ = run(tmp_path, fx, "down", "--dry-run")
    assert [ln[2:] for ln in r.stdout.splitlines() if ln.startswith("+ ")] == [
        "flux suspend kustomization tools-foo -n flux-system",
        "flux suspend helmrelease foo -n tools",
        "kubectl -n tools scale deployment foo --replicas=0",
        "kubectl -n tools delete httproute --all",
    ]


@pytest.mark.parametrize("what", ["hr", "deployment", "route", "statefulset"])
def test_unmatched_resource_fails_loudly_and_changes_nothing(tmp_path, what):
    fx = fixture(tmp_path, {"foo": (False, False, 1, True)})
    if what == "hr":
        edit(fx, "hr.json", lambda i: i[0]["metadata"].update(labels={}))
    elif what == "deployment":
        edit(fx, "wl.json", lambda i: i[0]["metadata"].update(labels={}))
    elif what == "route":
        edit(fx, "route.json", lambda i: i[0]["metadata"].update(labels={"helm.toolkit.fluxcd.io/name": "ghost"}))
    else:
        edit(fx, "wl.json", lambda i: i.append(helm_owned("db", "ghost", "StatefulSet", {"replicas": 1})))
    r, cmds = run(tmp_path, fx, "down", check=False)
    assert r.returncode == 1 and "no tool owns it" in r.stderr
    assert cmds == [] and not (tmp_path / "state" / "tools.tsv").exists()


def test_two_helmreleases_in_one_tool_fail(tmp_path):
    fx = fixture(tmp_path, {"foo": (False, False, 1, True)})
    edit(fx, "hr.json", lambda i: i.append(json.loads(json.dumps(i[0])) | {"metadata": {"name": "dup", "labels": i[0]["metadata"]["labels"]}}))
    r, cmds = run(tmp_path, fx, "down", check=False)
    assert r.returncode == 1 and "more than one HelmRelease" in r.stderr and cmds == []


def test_statefulset_is_scaled_and_restored(tmp_path):
    fx = fixture(tmp_path, {"foo": (False, False, 1, True)})
    edit(fx, "wl.json", lambda i: i.append(helm_owned("foo-db", "foo", "StatefulSet", {"replicas": 3})))
    _, cmds = run(tmp_path, fx, "down")
    assert "kubectl -n tools scale statefulset foo-db --replicas=0" in cmds
    _, cmds = run(tmp_path, fx, "up")
    assert "kubectl -n tools scale statefulset foo-db --replicas=3" in cmds


def test_workload_created_after_the_snapshot_is_stopped_and_restored(tmp_path):
    """A reconcile between snapshot and suspension: a recorded-0 Deployment scaled up, and a new one appeared."""
    fx = fixture(tmp_path, {"zero": (False, False, 0, True)})

    def now(items):
        items[0]["spec"]["replicas"] = 2
        items.append(helm_owned("zero-extra", "zero", "Deployment", {"replicas": 1}))

    data = json.loads((fx / "wl.json").read_text())
    now(data["items"])
    (fx / "wl_now.json").write_text(json.dumps(data))
    c = Cluster(fx)
    _, cmds = run(tmp_path, fx, "down")
    c.apply(cmds)
    assert c.rep["zero"] == 0 and "kubectl -n tools scale deployment zero-extra --replicas=0" in cmds
    _, cmds = run(tmp_path, fx, "up")
    assert "kubectl -n tools scale deployment zero-extra --replicas=1" in cmds
    assert "kubectl -n tools scale deployment zero --replicas=0" in cmds


def test_unmatched_workload_after_suspension_is_scaled_then_fails(tmp_path):
    fx = fixture(tmp_path, {"foo": (False, False, 1, True)})
    data = json.loads((fx / "wl.json").read_text())
    data["items"].append({"kind": "Deployment", "metadata": {"name": "stray"}, "spec": {"replicas": 1}})
    (fx / "wl_now.json").write_text(json.dumps(data))
    r, cmds = run(tmp_path, fx, "down", check=False)
    assert r.returncode == 1 and "stray" in r.stderr
    assert "kubectl -n tools scale deployment stray --replicas=0" in cmds


def test_second_down_resumes_from_the_snapshot_without_overwriting_it(tmp_path):
    fx = fixture(tmp_path, {"live": (False, False, 1, True)})
    run(tmp_path, fx, "down")
    tsv = tmp_path / "state" / "tools.tsv"
    before = tsv.read_text()
    r, cmds = run(tmp_path, fx, "down")
    assert "resuming" in r.stdout and tsv.read_text() == before
    assert "kubectl -n tools scale deployment live --replicas=0" in cmds


def test_interrupted_down_is_resumed_to_a_dark_end_state_and_up_restores(tmp_path):
    fx = fixture(tmp_path, {"a": (False, False, 1, True), "b": (False, True, 3, True), "c": (False, False, 0, True)})
    c = Cluster(fx)
    for failing in ("suspend helmrelease a", "scale deployment b", "delete httproute"):
        (tmp_path / "failed").unlink(missing_ok=True)
        shutil.rmtree(tmp_path / "state", ignore_errors=True)
        c = Cluster(fx)
        r, cmds = run(tmp_path, fx, "down", check=False, fail_once=failing)
        assert r.returncode != 0
        c.apply(cmds)
        tsv = tmp_path / "state" / "tools.tsv"
        snapshot = tsv.read_text()
        _, cmds = run(tmp_path, fx, "down")  # the retry
        c.apply(cmds)
        assert tsv.read_text() == snapshot
        assert c.routes == set() and all(v == 0 for v in c.rep.values()) and all(c.hr.values())
        _, cmds = run(tmp_path, fx, "up")
        c.apply(cmds)
        assert c.rep == {"a": 1, "b": 3, "c": 0} and c.routes == {"a", "b", "c"}
        assert c.hr == {"a": False, "b": True, "c": False}


def test_new_workload_is_recorded_before_any_scale(tmp_path):
    fx = fixture(tmp_path, {"zero": (False, False, 0, True)})
    data = json.loads((fx / "wl.json").read_text())
    data["items"].append(helm_owned("zero-extra", "zero", "Deployment", {"replicas": 4}))
    (fx / "wl_now.json").write_text(json.dumps(data))
    r, _ = run(tmp_path, fx, "down", check=False, fail_once="scale deployment zero ")
    assert r.returncode != 0
    assert "work\ttools-zero\tdeployment\tzero-extra\t4" in (tmp_path / "state" / "tools.tsv").read_text()
    run(tmp_path, fx, "down")
    _, cmds = run(tmp_path, fx, "up")
    assert "kubectl -n tools scale deployment zero-extra --replicas=4" in cmds


def test_up_waits_for_reconcile_before_enforcing_the_snapshot(tmp_path):
    """The chart resets replicas when it reconciles; scaling before that wait would be undone (Cluster's delayed reconcile)."""
    fx = fixture(tmp_path, {"zero": (False, False, 0, True), "live": (False, False, 1, True)})
    _, c, cmds = down_up(tmp_path, fx)
    assert c.rep == {"zero": 0, "live": 1} and c.routes == {"zero", "live"}
    first_scale = min(i for i, x in enumerate(cmds) if " scale " in x)
    assert max(i for i, x in enumerate(cmds) if x.startswith("flux reconcile")) < first_scale


@pytest.mark.parametrize("damage", ["missing", "corrupt", "no-items", "bad-row"])
def test_up_validates_all_state_before_any_command(tmp_path, damage):
    fx = fixture(tmp_path, {"a": (False, False, 1, True), "b": (False, False, 1, True)})
    run(tmp_path, fx, "down")
    state = tmp_path / "state"
    if damage == "missing":
        (state / "routes" / "tools-b.json").unlink()
    elif damage == "corrupt":
        (state / "routes" / "tools-b.json").write_text("{nope")
    elif damage == "no-items":
        (state / "routes" / "tools-b.json").write_text("{}")
    else:
        (state / "tools.tsv").write_text((state / "tools.tsv").read_text() + "work\tx\tdeployment\tfoo\tmany\n")
    r, cmds = run(tmp_path, fx, "up", check=False)
    assert r.returncode == 1 and cmds == [] and (state / "tools.tsv").exists()
    r, cmds = run(tmp_path, fx, "down", check=False)  # a resume validates too
    assert r.returncode == 1 and cmds == []


def test_up_without_state_fails(tmp_path):
    assert run(tmp_path, fixture(tmp_path, {}), "up", check=False)[0].returncode == 1


def test_dry_run_writes_nothing(tmp_path):
    fx = fixture(tmp_path, {"live": (False, False, 1, True)})
    _, cmds = run(tmp_path, fx, "down", "--dry-run")
    assert cmds == [] and not (tmp_path / "state").exists()


def test_hold_matches_any_name_and_rejects_unknown(tmp_path):
    fx = fixture(tmp_path, {"foo": (False, False, 1, True)})
    for name in ("tools-foo", "foo"):
        r, _ = run(tmp_path, fx, "down", "--hold", name, "--dry-run")
        assert "\theld" in r.stdout
    r, _ = run(tmp_path, fx, "down", "--hold", "nope", "--dry-run", check=False)
    assert r.returncode == 2 and "no such tool" in r.stderr
