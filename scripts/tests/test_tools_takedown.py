"""Exercise scripts/tools-takedown against a fake cluster (no cluster). Hostnames are example.com.

One test per row of docs/tools-takedown-state-table.md, named as the table names it. The fake is
scripts/tests/fake_flux_cluster.py: kubectl and flux stubs that read and write one JSON cluster file, so the script's
re-reads see what its commands did, and that log every call.
"""

import copy
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "tools-takedown"
REPO = HERE.parents[1]
spec = importlib.util.spec_from_file_location("fake_flux_cluster", HERE / "fake_flux_cluster.py")
fake = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fake)

KS_NAME = "kustomize.toolkit.fluxcd.io/name"
KS_NS = "kustomize.toolkit.fluxcd.io/namespace"
HR_NAME = "helm.toolkit.fluxcd.io/name"
HR_NS = "helm.toolkit.fluxcd.io/namespace"
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
RUNBOOK = "docs/tools-hosting.md"

STUB = """#!{python} -IS
import sys
sys.path.insert(0, {here!r})
import fake_flux_cluster
fake_flux_cluster.main({tool!r})
"""


def script_module():
    """scripts/tools-takedown imported as a module (it has no .py suffix)."""
    loader = importlib.machinery.SourceFileLoader("tools_takedown", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


# Objects, shaped like the API returns them


def owner_labels(hr=None, ks=None):
    if hr:
        return {HR_NAME: hr, HR_NS: "tools", "app.kubernetes.io/managed-by": "Helm"}
    if ks:
        return {KS_NAME: ks, KS_NS: "flux-system"}
    return {}


def ks_obj(name, suspend=False, target="tools", ns="flux-system"):
    spec = {"interval": "1h", "path": f"./kubernetes/apps/tools/{name}/app", "prune": True, "wait": False,
            "targetNamespace": target, "sourceRef": {"kind": "GitRepository", "name": "flux-system"}}
    if target is None:
        del spec["targetNamespace"]
    if suspend:
        spec["suspend"] = True
    return {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization",
            "metadata": {"name": name, "namespace": ns, "labels": owner_labels(ks="cluster-apps")},
            "spec": spec, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}


def hr_obj(name, owner, suspend=None):
    spec = {"interval": "1h", "chartRef": {"kind": "OCIRepository", "name": name}, "values": {}}
    if suspend:
        spec["suspend"] = True
    obj = {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease",
           "metadata": {"name": name, "namespace": "tools", "labels": owner_labels(ks=owner)},
           "spec": spec, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
    return obj


def workload_obj(name, replicas=1, hr=None, ks=None, kind="Deployment"):
    api = {"CronJob": "batch/v1", "Job": "batch/v1"}.get(kind, "apps/v1")
    obj = {"apiVersion": api, "kind": kind,
           "metadata": {"name": name, "namespace": "tools", "labels": owner_labels(hr, ks)},
           "spec": {"replicas": replicas}, "status": {"replicas": replicas}}
    if kind not in fake.WORKLOADS:
        obj["spec"], obj["status"] = {}, {}
    return obj


def route_obj(name, hr=None, ks=None, kind="HTTPRoute"):
    meta = {"name": name, "namespace": "tools", "labels": owner_labels(hr, ks),
            "annotations": {LAST_APPLIED: "{}"},
            "uid": f"uid-{name}", "resourceVersion": "123", "generation": 1,
            "creationTimestamp": "2026-12-01T00:00:00Z", "managedFields": [{"manager": "helm"}],
            "ownerReferences": []}
    if hr:
        meta["annotations"].update({"meta.helm.sh/release-name": hr, "meta.helm.sh/release-namespace": "tools"})
    return {"apiVersion": "gateway.networking.k8s.io/v1", "kind": kind, "metadata": meta,
            "spec": {"hostnames": [f"{name}.example.com"],
                     "parentRefs": [{"name": "external", "namespace": "kube-system", "sectionName": "https-tools"}],
                     "rules": [{"backendRefs": [{"name": name, "port": 8080}]}]},
            "status": {"parents": [{"conditions": [{"type": "Accepted", "status": "True"}]}]}}


def plain_obj(kind, name, api, labels=None, owners=None):
    meta = {"name": name, "namespace": "tools", "labels": labels or {}}
    if owners is not None:
        meta["ownerReferences"] = owners
    return {"apiVersion": api, "kind": kind, "metadata": meta, "spec": {}}


def ks_name_of(tool):
    return tool if tool == "tools-site" else f"tools-{tool}"


def add_tool(c, name, ks_name=None, ks_suspend=False, hr_suspend=False, replicas=1, route=True,
             chart_replicas=1, chart_route=True):
    """A tool as the repo builds it: Kustomization tools-<name>, HelmRelease, Deployment and HTTPRoute <name>."""
    ks_name = ks_name or ks_name_of(name)
    c["objects"] += [ks_obj(ks_name, suspend=ks_suspend), hr_obj(name, ks_name, suspend=hr_suspend),
                     workload_obj(name, replicas, hr=name)]
    if route:
        c["objects"].append(route_obj(name, hr=name))
    c["git"][ks_name] = {"objects": [hr_obj(name, ks_name)]}
    c["charts"][name] = [workload_obj(name, chart_replicas, hr=name)] + (
        [route_obj(name, hr=name)] if chart_route else [])


def base():
    c = {"objects": [], "git": {}, "charts": {}, "upgrade": [], "pending": [], "fail_once": [], "triggers": []}
    c["objects"].append(ks_obj("tools-platform"))
    add_tool(c, "tools-site")
    add_tool(c, "live")
    add_tool(c, "other")
    c["objects"].append(plain_obj("Pod", "live-5d9c-abcde", "v1", owner_labels(hr="live"),
                                  [{"apiVersion": "apps/v1", "kind": "ReplicaSet", "name": "live-5d9c"}]))
    return c


def mixed():
    """The "Mixed states" table: every prior state a tool can be in."""
    c = base()
    add_tool(c, "zero", replicas=0)
    add_tool(c, "hrsusp", hr_suspend=True)
    add_tool(c, "kssusp", ks_suspend=True)
    add_tool(c, "allsusp", ks_suspend=True, hr_suspend=True, replicas=0, route=False)
    add_tool(c, "routeless", route=False)
    add_tool(c, "investigated")
    # Worst case: every reconcile that runs is a Helm upgrade (chart replicas 1, chart route).
    c["upgrade"] = ["tools-site", "live", "other", "zero", "hrsusp", "kssusp", "allsusp", "routeless"]
    return c


class Env:
    def __init__(self, root, cluster):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        self.cluster_file = root / "cluster.json"
        self.log = root / "log.jsonl"
        self.state = root / "state"
        self.save(cluster)
        for tool in ("kubectl", "flux"):
            path = self.bin / tool
            path.write_text(STUB.format(python=sys.executable, here=str(HERE), tool=tool))
            path.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("TOOLS_TAKEDOWN", "FAKE_"))}
        self.env.update({"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "FAKE_CLUSTER": str(self.cluster_file),
                         "FAKE_LOG": str(self.log), "TOOLS_TAKEDOWN_STATE": str(self.state),
                         "TOOLS_TAKEDOWN_TIMEOUT": "3", "TOOLS_TAKEDOWN_POLL": "0.02"})

    def run(self, *args, check=None):
        p = subprocess.run([sys.executable, str(SCRIPT), *args], env=self.env, cwd=self.root,
                           capture_output=True, text=True, timeout=120)
        print(f"$ tools-takedown {' '.join(args)} -> {p.returncode}\n{p.stdout}{p.stderr}")
        if check is not None:
            assert p.returncode == check, p.stdout + p.stderr
        return p

    def cluster(self):
        return json.loads(self.cluster_file.read_text())

    def save(self, c):
        self.cluster_file.write_text(json.dumps(c))

    def edit(self, fn):
        c = self.cluster()
        fn(c)
        self.save(c)

    def run_pending(self):
        self.edit(fake.run_pending)

    def entries(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def writes(self):
        return [e for e in self.entries() if e["write"]]

    def lines(self):
        """Every write command, as one line."""
        return [" ".join([e["tool"]] + e["args"]) for e in self.writes()]

    def clear_log(self):
        if self.log.exists():
            self.log.unlink()

    def obj(self, kind, name, ns="tools"):
        return fake.find(self.cluster(), kind, ns, name)

    def tool_state(self, tool):
        c = self.cluster()

        def susp(o):
            return None if o is None else bool(o["spec"].get("suspend", False))

        dep = fake.find(c, "Deployment", "tools", tool)
        return {"ks": susp(fake.find(c, "Kustomization", "flux-system", ks_name_of(tool))),
                "hr": susp(fake.find(c, "HelmRelease", "tools", tool)),
                "replicas": None if dep is None else dep["spec"]["replicas"],
                "running": None if dep is None else dep["status"]["replicas"],
                "route": fake.find(c, "HTTPRoute", "tools", tool) is not None}

    def snapshot_files(self):
        return sorted(p.name for p in self.state.glob("*.json")) if self.state.exists() else []

    def snap(self, ks):
        return json.loads((self.state / f"{ks}.json").read_text())

    def archived(self):
        d = self.state / "restored"
        return sorted(p.name for p in d.glob("*.json")) if d.exists() else []


def assert_dark(env, tool):
    assert env.tool_state(tool) == {"ks": True, "hr": True, "replicas": 0, "running": 0, "route": False}, tool


def states(env, tools):
    return {t: env.tool_state(t) for t in tools}


def assert_nothing_changed(env, cluster_before, files_before=()):
    assert env.writes() == []
    assert env.snapshot_files() == sorted(files_before)
    assert env.cluster()["objects"] == cluster_before["objects"]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path, base())


BASE_TOOLS = ["tools-site", "live", "other"]


# Usage and help


def test_help_says_snapshot_wins_and_merges_are_held(env):
    out = env.run("--help", check=0).stdout
    assert "kubernetes/apps/tools/" in out and "held" in out
    assert "snapshot" in out.lower()
    assert env.entries() == []


@pytest.mark.parametrize("args", [[], ["down"], ["down", "--zone", "live"], ["up"], ["up", "--zone"],
                                  ["up", "--all", "live"], ["status", "live"], ["down", "live", "--hold", "x"],
                                  ["sideways", "live"]])
def test_usage_errors_refused_before_reads(env, args):
    assert "usage:" in env.run(*args, check=2).stderr
    assert env.entries() == []
    assert env.snapshot_files() == []


# Row 1: snapshot before the first change


def test_snapshot_written_before_first_change(env):
    env.run("down", "--zone", check=0)
    first = env.writes()[0]
    assert sorted(first["snapshots"]) == ["tools-live.json", "tools-other.json", "tools-site.json"]
    s = json.loads(first["snapshots"]["tools-live.json"])
    assert s["version"] == 1 and s["tool"] == "tools-live" and s["phase"] == "recorded" and s["scope"] == "zone"
    assert s["kustomization"] == {"name": "tools-live", "suspended": False}
    assert s["helmreleases"] == [{"name": "live", "suspended": False}]
    assert s["workloads"] == [{"kind": "Deployment", "name": "live", "replicas": 1, "found": "snapshot"}]
    assert [r["metadata"]["name"] for r in s["routes"]] == ["live"]


def test_snapshot_route_keeps_helm_ownership(env):
    env.run("down", "live", check=0)
    r = env.snap("tools-live")["routes"][0]
    assert r["metadata"]["labels"][HR_NAME] == "live"
    assert r["metadata"]["annotations"]["meta.helm.sh/release-name"] == "live"
    assert LAST_APPLIED not in r["metadata"]["annotations"]
    for field in ("uid", "resourceVersion", "generation", "creationTimestamp", "managedFields", "ownerReferences"):
        assert field not in r["metadata"]
    assert "status" not in r
    assert r["spec"]["hostnames"] == ["live.example.com"]


# Row 2: every snapshot is validated before any change


def _drop_kustomization(s):
    s.pop("kustomization")


def _wrong_version(s):
    s["version"] = 2


def _bad_replicas(s):
    s["workloads"][0]["replicas"] = -1


def _route_outside_tools(s):
    s["routes"][0]["metadata"]["namespace"] = "default"


def _name_mismatch(s):
    s["tool"] = "tools-other"


def _bad_complete(s):
    s["complete"] = "yes"


INVALID = {"missing": _drop_kustomization, "corrupt": None, "wrong-version": _wrong_version,
           "bad-replicas": _bad_replicas, "route-outside-tools": _route_outside_tools,
           "name-mismatch": _name_mismatch, "bad-complete": _bad_complete}


@pytest.mark.parametrize("command", [["down", "live"], ["down", "--zone"], ["up", "live"]], ids=lambda c: "-".join(c))
@pytest.mark.parametrize("case", INVALID)
def test_invalid_snapshot_refused_before_any_change(env, case, command):
    env.run("down", "live", check=0)
    path = env.state / "tools-live.json"
    if INVALID[case] is None:
        path.write_text(path.read_text()[:-20])
    else:
        s = json.loads(path.read_text())
        INVALID[case](s)
        path.write_text(json.dumps(s))
    data, before = path.read_bytes(), env.cluster()
    env.clear_log()
    p = env.run(*command, check=2)
    assert "tools-live.json" in p.stderr
    assert_nothing_changed(env, before, ["tools-live.json"])
    assert path.read_bytes() == data


def test_cluster_read_failure_exits_1_before_any_change(env):
    """Exit codes: a read that fails before any change is exit 1 (not 2), with nothing changed."""
    (env.bin / "kubectl").write_text("#!/bin/sh\necho 'Unable to connect to the server' >&2\nexit 1\n")
    before = env.cluster()
    for args in (["down", "--zone"], ["up", "--all"], ["status"]):
        p = env.run(*args, check=1)
        assert "Unable to connect" in p.stderr
    assert_nothing_changed(env, before)


# Row 3: an unknown or ambiguous name


def test_unknown_tool_name_refused(env):
    before = env.cluster()
    for args in (["down", "nosuch"], ["down", "live", "nosuch"], ["up", "nosuch"]):
        p = env.run(*args, check=2)
        assert "nosuch" in p.stderr
    assert_nothing_changed(env, before)


def test_ambiguous_name_refused(env):
    # HelmRelease `tools-other` of tool tools-baz, next to the Kustomization tools-other of tool `other`.
    env.edit(lambda c: add_tool(c, "tools-other", ks_name="tools-baz"))
    before = env.cluster()
    p = env.run("down", "tools-other", check=2)
    assert "ambiguous" in p.stderr.lower() and "tools-baz" in p.stderr
    assert_nothing_changed(env, before)


# Row 4: strict refusal on any unmatched resource in tools


UNMATCHED = {
    "hr-no-owner": hr_obj("stray", owner=None),
    "workload-no-owner": workload_obj("stray"),
    "route-no-owner": route_obj("stray"),
    "ks-not-tools-prefix": ks_obj("stray"),
    "daemonset": workload_obj("stray", hr="live", kind="DaemonSet"),
    "cronjob": workload_obj("stray", hr="live", kind="CronJob"),
    "bare-pod": plain_obj("Pod", "stray", "v1", owners=[]),
    "hpa": plain_obj("HorizontalPodAutoscaler", "stray", "autoscaling/v2", owner_labels(hr="live")),
    "scaledobject": plain_obj("ScaledObject", "stray", "keda.sh/v1alpha1", owner_labels(hr="live")),
}


@pytest.mark.parametrize("args", [["down", "live"], ["down", "--zone"]], ids=["one-tool", "zone"])
@pytest.mark.parametrize("case", UNMATCHED)
def test_unmatched_resource_refused(env, case, args):
    env.edit(lambda c: c["objects"].append(copy.deepcopy(UNMATCHED[case])))
    before = env.cluster()
    p = env.run(*args, check=2)
    assert "stray" in p.stderr and RUNBOOK in p.stderr
    assert_nothing_changed(env, before)


# Row 5: tools-platform stays up


def test_zone_down_never_touches_platform(env):
    env.run("down", "--zone", check=0)
    env.run("up", "--all", check=0)
    assert not any("tools-platform" in line for line in env.lines())
    assert not env.obj("Kustomization", "tools-platform", "flux-system")["spec"].get("suspend")
    assert not (env.state / "tools-platform.json").exists()


def test_platform_name_refused(env):
    before = env.cluster()
    for args in (["down", "tools-platform"], ["down", "live", "tools-platform"], ["up", "tools-platform"]):
        p = env.run(*args, check=2)
        assert "tools-platform" in p.stderr
    assert_nothing_changed(env, before)


# Row 6: names come from the owner labels


def test_names_follow_owner_labels(env):
    env.edit(lambda c: c["objects"].append(workload_obj("live-worker", 2, hr="live")))
    for name in ("live", "tools-live"):
        env.clear_log()
        env.run("down", name, check=0)
        assert "flux suspend kustomization tools-live -n flux-system" in env.lines()
        assert "flux suspend helmrelease live -n tools" in env.lines()
        assert_dark(env, "live")
        assert env.obj("Deployment", "live-worker")["spec"]["replicas"] == 0
        env.run("up", name, check=0)
        assert env.obj("Deployment", "live-worker")["spec"]["replicas"] == 2
    env.clear_log()
    env.run("down", "tools-site", check=0)
    assert "flux suspend kustomization tools-site -n flux-system" in env.lines()
    assert "flux suspend helmrelease tools-site -n tools" in env.lines()
    assert_dark(env, "tools-site")


def test_fixture_names_match_repo_manifests():
    """Row 6: the fixture's names are the repo's. The manifests are on main, so a missing one is a failure."""
    tools = Path(os.environ.get("TOOLS_TAKEDOWN_APPS") or REPO / "kubernetes" / "apps" / "tools")
    assert (tools / "kustomization.yaml").exists(), tools
    import yaml
    found, no_target, ks_docs = {}, {}, []
    for ks_file in tools.glob("*/ks.yaml"):
        for doc in yaml.safe_load_all(ks_file.read_text()):
            if doc and doc.get("kind") == "Kustomization":
                ks_docs.append(doc)
                hrs = []
                for hr_file in (ks_file.parent / "app").glob("helmrelease.yaml"):
                    hrs += [d["metadata"]["name"] for d in yaml.safe_load_all(hr_file.read_text())
                            if d and d.get("kind") == "HelmRelease"]
                target = (doc.get("spec") or {}).get("targetNamespace")
                if target is None:
                    no_target[doc["metadata"]["name"]] = hrs  # not a tool: the script never reads it
                else:
                    assert target == "tools", ks_file
                    found[doc["metadata"]["name"]] = hrs
    # tools-edge (DNS record and certificate) is the one Kustomization without targetNamespace, with no HelmRelease.
    assert no_target == {"tools-edge": []}
    assert found.get("tools-platform") == []
    assert found.get("tools-site") == ["tools-site"]
    for ks, hrs in found.items():
        assert ks.startswith("tools-"), ks
        if ks not in ("tools-platform", "tools-site"):
            assert hrs == [ks.removeprefix("tools-")], ks
    # The script's own reading of these Kustomizations leaves tools-edge and tools-platform out.
    model = script_module().Model(ks_docs, [])
    assert set(model.tools) == set(found) - {"tools-platform"}
    assert "tools-edge" not in model.tools and "tools-platform" not in model.tools and not model.unmatched


def test_zone_down_leaves_tools_edge_alone(env):
    """tools-edge has no targetNamespace and no HelmRelease: it is not a tool, and DNS and the certificate stay up."""
    def setup(c):
        c["objects"].append(ks_obj("tools-edge", target=None))
        c["objects"].append(plain_obj("DNSEndpoint", "tools", "externaldns.k8s.io/v1alpha1",
                                      owner_labels(ks="tools-edge")))
    env.edit(setup)
    env.run("down", "--zone", check=0)
    out = env.run("status", check=0).stdout
    env.run("up", "--all", check=0)
    assert not any("tools-edge" in line for line in env.lines())
    assert "tools-edge" not in out
    assert not env.obj("Kustomization", "tools-edge", "flux-system")["spec"].get("suspend")
    assert env.obj("DNSEndpoint", "tools") is not None
    assert not (env.state / "tools-edge.json").exists()
    assert not any(n.startswith("tools-edge") for n in env.archived())
    env.run("down", "tools-edge", check=2)


# Row 7: suspend Flux first


def test_suspend_precedes_every_scale_and_delete(env):
    env.edit(lambda c: fake.find(c, "HelmRelease", "tools", "other")["spec"].update(suspend=True))
    env.run("down", "--zone", check=0)
    lines = env.lines()
    ks = [i for i, line in enumerate(lines) if line.startswith("flux suspend kustomization")]
    hr = [i for i, line in enumerate(lines) if line.startswith("flux suspend helmrelease")]
    changes = [i for i, line in enumerate(lines) if line.startswith(("kubectl scale", "kubectl delete"))]
    assert len(ks) == 3 and len(hr) == 3 and changes
    assert max(ks) < min(hr) and max(hr) < min(changes)
    assert "flux suspend helmrelease other -n tools" in lines  # already suspended: suspended again


# Row 8: wait out a reconcile in flight


def test_waits_out_inflight_reconcile(env):
    env.edit(lambda c: c["triggers"].append(
        {"on": "flux suspend", "reads": 3, "object": ["Kustomization", "flux-system", "tools-live"],
         "creates": [workload_obj("live-late", 2, hr="live")]}))
    env.run("down", "--zone", check=0)
    assert env.obj("Deployment", "live-late")["spec"]["replicas"] == 0
    workloads = {w["name"]: w for w in env.snap("tools-live")["workloads"]}
    assert workloads["live-late"] == {"kind": "Deployment", "name": "live-late", "replicas": 2,
                                      "found": "after-suspend"}


# Row 32: a failing tool goes dark

FAILING = [{"type": "Ready", "status": "False", "reason": "InstallFailed"},
           {"type": "Reconciling", "status": "True", "reason": "ProgressingWithRetry"}]


@pytest.mark.parametrize("kind,args", [("HelmRelease", ["down", "live"]), ("Kustomization", ["down", "--zone"])],
                         ids=["helmrelease", "kustomization-zone"])
def test_failing_tool_goes_dark(env, kind, args):
    """A failed reconcile leaves Reconciling=True/ProgressingWithRetry, and a suspended object keeps it."""
    def setup(c):
        obj = fake.find(c, kind, "tools" if kind == "HelmRelease" else "flux-system",
                        "live" if kind == "HelmRelease" else "tools-live")
        obj["status"]["conditions"] = copy.deepcopy(FAILING)
    env.edit(setup)
    before = states(env, BASE_TOOLS)
    p = env.run(*args, "--timeout", "30", check=0)
    assert "still reconciling" not in p.stderr  # not a reconcile in flight: no wait at all (row 8)
    for tool in (BASE_TOOLS if "--zone" in args else ["live"]):
        assert_dark(env, tool)
    env.run("up", "--all", check=0)
    assert states(env, BASE_TOOLS) == before


def test_inflight_reconcile_past_the_timeout_still_goes_dark(env):
    """A reconcile still running (reason Progressing) at the timeout: down scales and deletes anyway, and the dark
    check decides the exit code."""
    env.edit(lambda c: fake.find(c, "HelmRelease", "tools", "live")["status"]["conditions"].append(
        {"type": "Reconciling", "status": "True", "reason": "Progressing"}))
    p = env.run("down", "live", "--timeout", "1", check=0)
    assert "HelmRelease live" in p.stderr and "reconciling" in p.stderr.lower()
    assert_dark(env, "live")


# Row 9: re-read after suspension


def _late_objects(c):
    c["triggers"].append({"on": "flux suspend", "reads": 0,
                          "creates": [workload_obj("live-late", 2, hr="live"), route_obj("live-late", hr="live")]})


def test_workload_created_before_suspend_is_stopped_and_restored(env):
    env.edit(_late_objects)
    env.run("down", "live", check=0)
    assert env.obj("Deployment", "live-late")["spec"]["replicas"] == 0
    assert env.obj("HTTPRoute", "live-late") is None
    s = env.snap("tools-live")
    assert {"kind": "Deployment", "name": "live-late", "replicas": 2, "found": "after-suspend"} in s["workloads"]
    assert "live-late" in [r["metadata"]["name"] for r in s["routes"]]
    env.run("up", "live", check=0)
    assert env.obj("Deployment", "live-late")["spec"]["replicas"] == 2
    assert env.obj("HTTPRoute", "live-late") is not None


def test_new_workload_recorded_before_any_scale(env):
    env.edit(_late_objects)
    env.run("down", "live", check=0)
    for e in env.writes():
        line = " ".join(e["args"])
        if "live-late" in line:
            s = json.loads(e["snapshots"]["tools-live.json"])
            assert "live-late" in [w["name"] for w in s["workloads"]], line
            assert "live-late" in [r["metadata"]["name"] for r in s["routes"]], line
    assert any("live-late" in line and "scale" in line for line in env.lines())


# Row 10: scale every workload to 0


def test_scales_every_workload_including_recorded_zero(env):
    def setup(c):
        add_tool(c, "zero", replicas=0)
        # A Helm upgrade in flight puts the chart's replica back after the snapshot read.
        c["triggers"].append({"on": "flux suspend", "reads": 0,
                              "sets": [{"kind": "Deployment", "name": "zero", "field": "replicas", "value": 1}]})
    env.edit(setup)
    env.run("down", "--zone", check=0)
    assert "kubectl scale -n tools deployment.apps/zero --replicas=0" in env.lines()
    assert_dark(env, "zero")
    assert env.snap("tools-zero")["workloads"][0]["replicas"] == 0
    env.run("up", "--all", check=0)
    assert env.tool_state("zero")["replicas"] == 0


@pytest.mark.parametrize("args,stray_replicas", [(["down", "--zone"], 0), (["down", "live"], 1)],
                         ids=["zone", "one-tool"])
def test_unmatched_after_suspend_darkened_then_fails(env, args, stray_replicas):
    env.edit(lambda c: c["triggers"].append({"on": "flux suspend", "reads": 0, "creates": [workload_obj("stray")]}))
    p = env.run(*args, check=1)
    assert "stray" in p.stderr
    assert env.obj("Deployment", "stray")["spec"]["replicas"] == stray_replicas
    assert_dark(env, "live")


# Rows 11 and 30: one tool leaves the rest alone


def test_single_tool_down_leaves_others_serving(env):
    before = states(env, ["other", "tools-site"])
    env.run("down", "live", check=0)
    assert_dark(env, "live")
    assert states(env, ["other", "tools-site"]) == before
    assert not env.obj("Kustomization", "tools-platform", "flux-system")["spec"].get("suspend")
    assert not any("--all" in line for line in env.lines())
    assert all("live" in line for line in env.lines())
    assert env.snapshot_files() == ["tools-live.json"]
    assert env.snap("tools-live")["scope"] == "tools"


# Row 12: verify dark


def test_down_end_state_is_dark(env):
    env.run("down", "--zone", check=0)
    for tool in BASE_TOOLS:
        assert_dark(env, tool)
        s = env.snap(ks_name_of(tool))
        assert s["phase"] == "dark" and s["scope"] == "zone"


# Row 13: retry after a partial down


@pytest.mark.parametrize("pattern", ["flux suspend helmrelease", "kubectl scale", "kubectl delete"],
                         ids=["fail-at-suspend-hr", "fail-at-scale", "fail-at-delete"])
def test_partial_down_retried_to_dark(env, pattern):
    before = states(env, BASE_TOOLS)
    env.edit(lambda c: c["fail_once"].append(pattern))
    env.run("down", "--zone", check=1)
    assert env.snapshot_files() == ["tools-live.json", "tools-other.json", "tools-site.json"]
    assert all(env.snap(ks_name_of(t))["phase"] == "recorded" for t in BASE_TOOLS)
    env.run("down", "--zone", check=0)
    for tool in BASE_TOOLS:
        assert_dark(env, tool)
    env.run("up", "--all", check=0)
    assert states(env, BASE_TOOLS) == before


def test_retry_keeps_snapshot_bytes(env):
    env.edit(lambda c: c["fail_once"].extend(["kubectl scale", "kubectl scale"]))
    env.run("down", "--zone", check=1)
    first = {n: (env.state / n).read_bytes() for n in env.snapshot_files()}
    env.run("down", "--zone", check=1)  # fails at the same step: the files are untouched
    assert {n: (env.state / n).read_bytes() for n in env.snapshot_files()} == first
    env.run("down", "--zone", check=0)  # only the phase changes
    for name, data in first.items():
        old, new = json.loads(data), json.loads((env.state / name).read_text())
        assert old.pop("phase") == "recorded" and new.pop("phase") == "dark"
        assert old.pop("complete") is False and new.pop("complete") is True
        assert old == new


def test_down_after_interrupted_up(env):
    before = states(env, BASE_TOOLS)
    env.run("down", "--zone", check=0)
    env.edit(lambda c: c["fail_once"].append("flux reconcile helmrelease"))
    env.run("up", "--all", check=1)
    assert env.snapshot_files() == ["tools-live.json"]  # the others are restored and archived (row 34)
    assert env.snap("tools-live")["phase"] == "restoring"
    env.run("down", "--zone", check=0)
    for tool in BASE_TOOLS:
        assert_dark(env, tool)
        assert env.snap(ks_name_of(tool))["phase"] == "dark"
    env.run("up", "--all", check=0)
    assert states(env, BASE_TOOLS) == before


def test_down_after_interrupted_up_records_nothing_the_restore_created(env):
    """Row 33: a route Helm recreated during an interrupted up is taken down, not recorded as prior state. A
    Deployment the same upgrade added is recorded with its live replicas: up only scales what is recorded, and a
    later reconcile with no new chart is no Helm upgrade, so nothing else would bring it back."""
    def setup(c):
        add_tool(c, "routeless", route=False)
        c["upgrade"] = ["routeless"]
    env.edit(setup)
    env.run("down", "routeless", check=0)
    assert env.snap("tools-routeless")["complete"] is True

    def bump(c):  # a chart bump while dark adds a worker
        c["charts"]["routeless"].append(workload_obj("routeless-worker", 2, hr="routeless"))
        c["fail_once"].append("kubectl delete")
    env.edit(bump)
    env.run("up", "routeless", check=1)
    assert env.obj("HTTPRoute", "routeless") is not None  # the reconcile's Helm upgrade recreated it
    assert env.obj("Deployment", "routeless-worker")["spec"]["replicas"] == 2
    env.edit(lambda c: c.__setitem__("upgrade", []))  # the upgrade has happened
    p = env.run("down", "routeless", check=0)
    assert "added to the snapshot with their live values: Deployment routeless-worker" in p.stdout
    assert "not recorded" in p.stdout and "HTTPRoute routeless" in p.stdout
    assert_dark(env, "routeless")
    assert env.obj("Deployment", "routeless-worker")["spec"]["replicas"] == 0
    s = env.snap("tools-routeless")
    assert s["routes"] == []
    assert {"kind": "Deployment", "name": "routeless-worker", "replicas": 2, "found": "after-suspend"} in s["workloads"]
    env.run("up", "routeless", check=0)
    assert env.tool_state("routeless") == {"ks": False, "hr": False, "replicas": 1, "running": 1, "route": False}
    assert env.obj("Deployment", "routeless-worker")["spec"]["replicas"] == 2


def test_workload_created_after_verified_dark_is_recorded_and_restored(env):
    """Row 33, case C: a late reconcile adds a Deployment after the tool was verified dark; down again records it."""
    env.run("down", "live", check=0)
    env.edit(lambda c: c["objects"].append(workload_obj("live-worker", 2, hr="live")))
    p = env.run("down", "live", check=0)
    assert "added to the snapshot with their live values: Deployment live-worker" in p.stdout
    assert_dark(env, "live")
    assert env.obj("Deployment", "live-worker")["spec"]["replicas"] == 0
    s = env.snap("tools-live")
    assert {"kind": "Deployment", "name": "live-worker", "replicas": 2, "found": "after-suspend"} in s["workloads"]
    env.run("up", "live", check=0)
    assert env.obj("Deployment", "live-worker")["spec"]["replicas"] == 2


def _suspend_recorded_first(env, hr):
    """The log entry of `flux suspend helmrelease <hr>`, and the HelmRelease as the snapshot held it then."""
    for e in env.writes():
        if e["args"][:3] == ["suspend", "helmrelease", hr]:
            snap = json.loads(e["snapshots"]["tools-live.json"])
            return [h for h in snap["helmreleases"] if h["name"] == hr]
    raise AssertionError(f"no suspend of {hr}")


def test_helmrelease_created_by_an_interrupted_up_is_recorded_and_resumed(env):
    """Row 33, case D: the up's Kustomization reconcile created a second HelmRelease; down records it live."""
    env.run("down", "live", check=0)

    def merge(c):
        c["git"]["tools-live"]["objects"].append(hr_obj("live2", "tools-live"))
        c["fail_once"].append("flux reconcile helmrelease live -n")
    env.edit(merge)
    env.run("up", "live", check=1)
    env.edit(lambda c: c["objects"].append(workload_obj("live2", 1, hr="live2")))  # helm-controller installs it
    env.clear_log()
    env.run("down", "live", check=0)
    assert _suspend_recorded_first(env, "live2") == [{"name": "live2", "suspended": False}]
    assert env.obj("HelmRelease", "live2")["spec"]["suspend"] is True
    assert env.obj("Deployment", "live2")["spec"]["replicas"] == 0
    env.run("up", "live", check=0)
    assert not env.obj("HelmRelease", "live2")["spec"].get("suspend")
    assert env.obj("Deployment", "live2")["spec"]["replicas"] == 1
    assert env.snapshot_files() == []


def test_unrecorded_helmrelease_at_the_start_is_recorded_before_its_suspend(env):
    """Case E: a resumed snapshot lacks a HelmRelease that exists when down starts: it is recorded as it is live,
    not with the suspend this run is about to set."""
    env.edit(lambda c: c["fail_once"].append("flux suspend kustomization"))
    env.run("down", "live", check=1)
    assert env.snap("tools-live")["complete"] is False

    def new_hr(c):
        c["objects"] += [hr_obj("live2", "tools-live"), workload_obj("live2", 1, hr="live2")]
        c["git"]["tools-live"]["objects"].append(hr_obj("live2", "tools-live"))
    env.edit(new_hr)
    env.clear_log()
    env.run("down", "live", check=0)
    assert _suspend_recorded_first(env, "live2") == [{"name": "live2", "suspended": False}]
    env.run("up", "live", check=0)
    assert not env.obj("HelmRelease", "live2")["spec"].get("suspend")
    assert env.obj("Deployment", "live2")["spec"]["replicas"] == 1


def test_helmrelease_appearing_after_the_snapshot_is_complete_is_recorded_and_suspended(env):
    """Rows 9 and 33: a HelmRelease that a reconcile in flight creates during a later down is recorded with its live
    suspend, then suspended, and its workload scaled to 0; up resumes it."""
    env.run("down", "live", check=0)
    assert env.snap("tools-live")["complete"] is True
    def merged(c):  # a merge adds live2; the reconcile already running creates it as down starts
        c["git"]["tools-live"]["objects"].append(hr_obj("live2", "tools-live"))
        c["triggers"].append({"on": "flux suspend kustomization tools-live", "reads": 0,
                              "creates": [hr_obj("live2", "tools-live"), workload_obj("live2", 1, hr="live2")]})
    env.edit(merged)
    env.clear_log()
    env.run("down", "live", check=0)
    assert _suspend_recorded_first(env, "live2") == [{"name": "live2", "suspended": False}]
    assert env.obj("HelmRelease", "live2")["spec"]["suspend"] is True
    assert env.obj("Deployment", "live2")["spec"]["replicas"] == 0
    env.run("up", "live", check=0)
    assert not env.obj("HelmRelease", "live2")["spec"].get("suspend")
    assert env.obj("Deployment", "live2")["spec"]["replicas"] == 1


def test_snapshot_complete_only_once_dark_or_up_started(env):
    env.edit(lambda c: c["fail_once"].append("kubectl scale"))
    env.run("down", "live", check=1)
    assert env.snap("tools-live")["complete"] is False  # not yet verified dark: a re-run still records
    env.edit(_late_objects)
    env.run("down", "live", check=0)
    s = env.snap("tools-live")
    assert s["complete"] is True and "live-late" in [w["name"] for w in s["workloads"]]


def test_up_started_completes_a_snapshot_never_verified_dark(env):
    """Row 33: a down that never got dark, then an interrupted up: the route the up's reconcile made is not recorded."""
    def setup(c):
        add_tool(c, "routeless", route=False)
        c["upgrade"] = ["routeless"]
        c["fail_once"].append("kubectl scale")
    env.edit(setup)
    env.run("down", "routeless", check=1)
    assert env.snap("tools-routeless")["complete"] is False
    env.edit(lambda c: c["fail_once"].append("kubectl delete"))
    env.run("up", "routeless", check=1)
    assert env.snap("tools-routeless")["complete"] is True
    assert env.obj("HTTPRoute", "routeless") is not None
    env.run("down", "routeless", check=0)
    assert env.snap("tools-routeless")["routes"] == []
    env.run("up", "routeless", check=0)
    assert env.tool_state("routeless")["route"] is False


# Row 14: a tool merged while the zone is dark


def test_zone_down_rerun_darkens_new_tool(env):
    env.run("down", "--zone", check=0)
    old = {n: env.snap(n.removesuffix(".json")) for n in env.snapshot_files()}
    env.edit(lambda c: add_tool(c, "newtool"))
    env.run("down", "--zone", check=0)
    assert_dark(env, "newtool")
    assert env.snap("tools-newtool")["scope"] == "zone"
    assert {n: env.snap(n.removesuffix(".json")) for n in old} == old


def test_zone_down_rerun_resumes_recorded_and_refuses_only_new_tool(env):
    """Row 35: after a partial down, a new tool and an unmatched resource refuse the new tool, not the recorded."""
    env.edit(lambda c: c["fail_once"].append("kubectl scale"))
    env.run("down", "--zone", check=1)
    recorded = env.snapshot_files()
    data = {n: (env.state / n).read_bytes() for n in recorded}

    def setup(c):
        add_tool(c, "newtool")
        c["objects"].append(workload_obj("stray"))
    env.edit(setup)
    p = env.run("down", "--zone", check=1)
    assert "tools-newtool" in p.stderr and "stray" in p.stderr and RUNBOOK in p.stderr
    assert "scaled to 0 (not recorded: up will not restore them)" in p.stderr
    assert env.obj("Deployment", "stray")["spec"]["replicas"] == 0
    for tool in BASE_TOOLS:
        assert_dark(env, tool)
    assert env.tool_state("newtool") == {"ks": False, "hr": False, "replicas": 1, "running": 1, "route": True}
    assert not any("newtool" in line for line in env.lines())
    assert env.snapshot_files() == recorded
    for n in recorded:
        old, new = json.loads(data[n]), env.snap(n.removesuffix(".json"))
        assert (old.pop("phase"), old.pop("complete")) == ("recorded", False)
        assert (new.pop("phase"), new.pop("complete")) == ("dark", True)
        assert old == new


def test_down_new_tool_with_unmatched_still_refused_before_any_change(env):
    env.run("down", "live", check=0)
    env.edit(lambda c: c["objects"].append(workload_obj("stray")))
    before, files = env.cluster(), env.snapshot_files()
    env.clear_log()
    env.run("down", "other", check=2)
    assert_nothing_changed(env, before, files)


def test_status_flags_live_tool_under_zone_takedown(env):
    env.run("down", "--zone", check=0)
    env.edit(lambda c: add_tool(c, "newtool"))
    files, before = env.snapshot_files(), env.cluster()
    env.clear_log()
    out = env.run("status", check=0).stdout
    flagged = [line for line in out.splitlines() if "tools-newtool" in line]
    assert flagged and "zone" in flagged[0].lower()
    assert any("tools-live" in line and "dark" in line.lower() for line in out.splitlines())
    assert_nothing_changed(env, before, files)


# Rows 15 and 21: up needs a snapshot


def test_up_without_snapshot_refused(env):
    before = env.cluster()
    for args in (["up", "live"], ["up", "--all"]):
        p = env.run(*args, check=2)
        assert "snapshot" in p.stderr.lower()
    assert_nothing_changed(env, before)
    env.run("down", "live", check=0)
    before, data = env.cluster(), (env.state / "tools-live.json").read_bytes()
    env.clear_log()
    p = env.run("up", "live", "other", check=2)
    assert "tools-other" in p.stderr
    assert_nothing_changed(env, before, ["tools-live.json"])
    assert (env.state / "tools-live.json").read_bytes() == data


# Row 16: converge before resume


def test_up_converges_before_resume(env):
    env.run("down", "--zone", check=0)
    # A workload that appeared while dark, unrecorded and at 0: up leaves it at 0.
    env.edit(lambda c: c["objects"].append(workload_obj("live-extra", 0, hr="live")))
    env.clear_log()
    env.run("up", "--all", check=0)
    lines = env.lines()
    first_resume = min(i for i, line in enumerate(lines) if line.startswith("flux resume"))
    creates = [i for i, line in enumerate(lines) if line.startswith("kubectl create")]
    scales = [i for i, line in enumerate(lines) if line.startswith("kubectl scale")]
    assert len(creates) == 3 and max(creates) < first_resume
    assert len(scales) == 3 and max(scales) < first_resume
    assert env.obj("Deployment", "live-extra")["spec"]["replicas"] == 0
    for e in env.writes():
        if e["args"][0] == "create":
            meta = json.loads(e["stdin"])["metadata"]
            assert "uid" not in meta and "resourceVersion" not in meta


# Row 17: resume Flux last


def test_resumes_only_what_was_active(tmp_path):
    env = Env(tmp_path, mixed())
    env.run("down", "--zone", check=0)
    env.clear_log()
    env.run("up", "--all", check=0)
    lines = env.lines()
    resumed_ks = {line.split()[3] for line in lines if line.startswith("flux resume kustomization")}
    resumed_hr = {line.split()[3] for line in lines if line.startswith("flux resume helmrelease")}
    assert resumed_ks == {"tools-site", "tools-live", "tools-other", "tools-zero", "tools-hrsusp",
                          "tools-routeless", "tools-investigated"}
    assert resumed_hr == {"tools-site", "live", "other", "zero", "kssusp", "routeless", "investigated"}
    for i, line in enumerate(lines):
        if line.startswith("flux resume"):
            kind, name = line.split()[2:4]
            later = [j for j, other in enumerate(lines) if other.startswith(f"flux reconcile {kind} {name} ")]
            assert later and min(later) > i, line
    for tool in ("live", "zero", "routeless"):
        ks_done = lines.index(next(x for x in lines if x.startswith(f"flux reconcile kustomization tools-{tool} ")))
        hr_start = lines.index(next(x for x in lines if x.startswith(f"flux resume helmrelease {tool} ")))
        assert ks_done < hr_start, tool
    assert not any("--force" in line for line in lines)


def test_failed_reconcile_keeps_state(env):
    env.run("down", "--zone", check=0)
    env.edit(lambda c: c["fail_once"].append("flux reconcile kustomization tools-live"))
    p = env.run("up", "--all", check=1)
    assert "tools-live" in p.stderr
    assert "tools-live.json" in env.snapshot_files()
    assert env.snap("tools-live")["phase"] == "restoring"
    assert not any(name.startswith("tools-live-") for name in env.archived())


def test_up_all_restores_the_others_when_one_reconcile_fails(env):
    """Row 34: one tool's failed reconcile does not block the rest, on the first run or a re-run."""
    before = states(env, BASE_TOOLS)
    env.run("down", "--zone", check=0)
    env.edit(lambda c: c["fail_once"].extend(["flux reconcile helmrelease live"] * 2))
    for _ in range(2):
        p = env.run("up", "--all", check=1)
        assert "tools-live" in p.stderr and "kept" in p.stderr
        assert "tools-other" not in p.stderr and "tools-site" not in p.stderr
        assert states(env, ["other", "tools-site"]) == {t: before[t] for t in ("other", "tools-site")}
        assert env.snapshot_files() == ["tools-live.json"]
        assert env.snap("tools-live")["phase"] == "restoring"
    assert sorted(n.rsplit("-", 1)[0] for n in env.archived()) == ["tools-other", "tools-site"]
    env.run("up", "--all", check=0)
    assert states(env, BASE_TOOLS) == before
    assert env.snapshot_files() == []


def test_kustomization_reconcile_with_suspended_helmrelease_is_not_a_failure(env):
    def setup(c):
        add_tool(c, "hrsusp", hr_suspend=True)
        hr = fake.find(c, "HelmRelease", "tools", "hrsusp")
        hr["status"]["conditions"] = [{"type": "Ready", "status": "False", "reason": "ReconciliationFailed"}]
        c["upgrade"] = ["hrsusp"]
    env.edit(setup)
    env.run("down", "hrsusp", check=0)
    env.clear_log()
    env.run("up", "hrsusp", check=0)
    lines = env.lines()
    assert "flux resume kustomization tools-hrsusp -n flux-system" in lines
    assert any(line.startswith("flux reconcile kustomization tools-hrsusp ") for line in lines)
    assert not any("helmrelease hrsusp" in line for line in lines)
    assert env.tool_state("hrsusp") == {"ks": False, "hr": True, "replicas": 1, "running": 1, "route": True}
    assert env.snapshot_files() == []


# Row 18: converge after the reconcile


def test_recorded_zero_stays_zero_through_reconcile(env):
    def setup(c):
        add_tool(c, "zero", replicas=0)
        c["upgrade"] = ["zero"]
    env.edit(setup)
    env.run("down", "zero", check=0)
    env.clear_log()
    env.run("up", "zero", check=0)
    assert env.tool_state("zero") == {"ks": False, "hr": False, "replicas": 0, "running": 0, "route": True}
    lines = env.lines()
    reconcile = max(i for i, line in enumerate(lines) if line.startswith("flux reconcile helmrelease zero "))
    assert any(i > reconcile and line == "kubectl scale -n tools deployment.apps/zero --replicas=0"
               for i, line in enumerate(lines))


def test_routeless_tool_stays_routeless_through_reconcile(env):
    def setup(c):
        add_tool(c, "routeless", route=False)
        c["upgrade"] = ["routeless"]
    env.edit(setup)
    env.run("down", "routeless", check=0)
    env.run("up", "routeless", check=0)
    assert env.tool_state("routeless") == {"ks": False, "hr": False, "replicas": 1, "running": 1, "route": False}


def test_delayed_reconcile_cannot_undo_restore(env):
    def setup(c):
        add_tool(c, "zero", replicas=0)
        add_tool(c, "routeless", route=False)
        c["upgrade"] = ["zero", "routeless"]
    env.edit(setup)
    env.run("down", "zero", "routeless", check=0)
    env.run("up", "zero", "routeless", check=0)
    env.run_pending()  # whatever the resume left pending runs after the script has exited
    assert env.tool_state("zero")["replicas"] == 0
    assert env.tool_state("routeless")["route"] is False


def test_kustomization_prune_of_route_during_reconcile_is_converged(env):
    """Routes the Kustomization applies itself: its reconcile prunes or adds them, not a Helm upgrade."""
    def setup(c):
        # kprune: a route applied by the Kustomization, removed from git while dark: the reconcile prunes it.
        add_tool(c, "kprune", route=False)
        c["objects"].append(route_obj("kprune", ks="tools-kprune"))
        # kadd: no route when taken down; git now renders one: the reconcile creates it.
        add_tool(c, "kadd", route=False)
        c["git"]["tools-kadd"]["objects"].append(route_obj("kadd", ks="tools-kadd"))
    env.edit(setup)
    env.run("down", "kprune", "kadd", check=0)
    assert env.obj("HTTPRoute", "kprune") is None
    env.clear_log()
    env.run("up", "kprune", "kadd", check=0)
    lines = env.lines()
    reconcile = lines.index(next(x for x in lines if x.startswith("flux reconcile kustomization tools-kprune ")))
    creates = [i for i, line in enumerate(lines) if line.startswith("kubectl create")]
    assert len(creates) == 2 and creates[0] < reconcile < creates[1]  # recreated after the prune
    assert env.obj("HTTPRoute", "kprune")["metadata"]["labels"][KS_NAME] == "tools-kprune"
    assert env.obj("HTTPRoute", "kadd") is None
    assert "kubectl delete -n tools httproute.gateway.networking.k8s.io/kadd --ignore-not-found" in lines


# Row 19: verify restored


def test_up_end_state_matches_snapshot(env):
    before = states(env, BASE_TOOLS)
    original = env.obj("HTTPRoute", "live")
    env.run("down", "--zone", check=0)
    env.run("up", "--all", check=0)
    assert states(env, BASE_TOOLS) == before
    route = env.obj("HTTPRoute", "live")
    assert route["spec"] == original["spec"]
    assert route["metadata"]["labels"] == original["metadata"]["labels"]
    assert env.snapshot_files() == []
    archived = env.archived()
    assert len(archived) == 3
    assert all(re.fullmatch(r"tools-(live|other|site)-\d{8}T\d{6}Z\.json", n) for n in archived), archived


# Row 20: retry after a partial up


@pytest.mark.parametrize("pattern", ["kubectl create", "flux resume", "flux reconcile"],
                         ids=["fail-at-create", "fail-at-resume", "fail-at-reconcile"])
def test_partial_up_retried(env, pattern):
    before = states(env, BASE_TOOLS)
    env.run("down", "--zone", check=0)
    env.edit(lambda c: c["fail_once"].append(pattern))
    env.run("up", "--all", check=1)
    assert env.snapshot_files() == ["tools-live.json"]  # the one that failed; the others are restored (row 34)
    env.run("up", "--all", check=0)
    assert states(env, BASE_TOOLS) == before
    assert env.snapshot_files() == []


# Row 22: tool removed from git while dark


def test_tool_removed_while_dark_is_archived_not_restored(env):
    env.run("down", "live", check=0)
    # The parent prunes the Kustomization; it was suspended, so its objects stay behind.
    env.edit(lambda c: fake.remove(c, "Kustomization", "flux-system", "tools-live"))
    env.clear_log()
    p = env.run("up", "live", check=0)
    assert "tools-live" in p.stdout + p.stderr and "notice" in (p.stdout + p.stderr).lower()
    assert env.writes() == []
    assert env.obj("HTTPRoute", "live") is None
    assert env.snapshot_files() == [] and len(env.archived()) == 1


# Row 23: recorded workload gone


def test_missing_workload_is_a_notice(env):
    env.run("down", "live", check=0)
    env.edit(lambda c: fake.remove(c, "Deployment", "tools", "live"))
    p = env.run("up", "live", check=0)
    assert "notice" in (p.stdout + p.stderr).lower()
    assert env.tool_state("live") == {"ks": False, "hr": False, "replicas": None, "running": None, "route": True}
    assert env.snapshot_files() == []


# Row 24: no reliance on Helm drift detection


def test_restore_without_any_helm_upgrade(env):
    assert env.cluster()["upgrade"] == []  # every reconcile here changes nothing
    before = states(env, BASE_TOOLS)
    env.run("down", "--zone", check=0)
    env.run("up", "--all", check=0)
    assert states(env, BASE_TOOLS) == before
    assert not any("--force" in line for line in env.lines())


# Row 25: mixed prior states


def test_mixed_states_down_then_up(tmp_path):
    env = Env(tmp_path, mixed())
    env.run("down", "investigated", check=0)
    env.run("down", "--zone", check=0)
    tools = BASE_TOOLS + ["zero", "hrsusp", "kssusp", "allsusp", "routeless", "investigated"]
    for tool in tools:
        assert_dark(env, tool)
    env.run("up", *[t for t in tools if t != "investigated"], check=0)
    expect = {
        "live": (False, False, 1, True),
        "zero": (False, False, 0, True),
        "hrsusp": (False, True, 1, True),
        "kssusp": (True, False, 1, True),
        "allsusp": (True, True, 0, False),
        "routeless": (False, False, 1, False),
    }
    for tool, (ks, hr, replicas, route) in expect.items():
        assert env.tool_state(tool) == {"ks": ks, "hr": hr, "replicas": replicas, "running": replicas,
                                        "route": route}, tool
    assert_dark(env, "investigated")
    assert env.snapshot_files() == ["tools-investigated.json"]
    assert env.snap("tools-investigated")["scope"] == "tools"


# Row 26: one run at a time


def test_second_run_refused_while_locked(env):
    env.state.mkdir(parents=True)
    with open(env.state / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for args in (["down", "--zone"], ["up", "--all"]):
            env.run(*args, check=3)
    assert env.entries() == []
    assert env.snapshot_files() == []


# Row 27: dry run


def test_dry_run_writes_nothing(env):
    env.run("down", "--zone", "--dry-run", check=0)
    assert env.writes() == []
    assert not env.state.exists() or list(env.state.iterdir()) == []
    env.run("down", "live", check=0)
    data = (env.state / "tools-live.json").read_bytes()
    env.clear_log()
    env.run("up", "live", "--dry-run", check=0)
    env.run("down", "--zone", "--dry-run", check=0)
    assert env.writes() == []
    assert (env.state / "tools-live.json").read_bytes() == data
    env.edit(lambda c: c["objects"].append(workload_obj("stray")))
    env.run("down", "other", "--dry-run", check=2)
    out = env.run("down", "--zone", "--dry-run", check=1).stdout  # row 35: live resumes, the new ones are refused
    assert "tools-other, tools-site would be left live" in out
    assert env.writes() == []
    assert (env.state / "tools-live.json").read_bytes() == data


def test_dry_run_prints_planned_commands(env):
    out = env.run("down", "--zone", "--dry-run", check=0).stdout
    for line in ("flux suspend kustomization tools-live -n flux-system", "flux suspend helmrelease live -n tools",
                 "kubectl scale -n tools deployment.apps/live --replicas=0",
                 "kubectl delete -n tools httproute.gateway.networking.k8s.io/live --ignore-not-found"):
        assert line in out
    env.run("down", "--zone", check=0)
    out = env.run("up", "--all", "--dry-run", check=0).stdout
    assert "kubectl create -n tools -f -" in out and "httproute/live" in out.lower()
    assert "flux resume kustomization tools-live -n flux-system" in out
    assert "flux reconcile helmrelease live -n tools" in out


# Row 28: state outside the repo


def test_state_inside_git_worktree_refused(env, tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    env.env["TOOLS_TAKEDOWN_STATE"] = str(repo / "state" / "deep")
    for args in (["down", "live"], ["down", "--zone", "--dry-run"], ["up", "--all"], ["status"]):
        p = env.run(*args, check=2)
        assert "git" in p.stderr
    assert env.entries() == []
    assert not (repo / "state").exists()


# Row 29: suspension survives a parent reconcile


def test_no_tools_manifest_sets_suspend():
    tools = REPO / "kubernetes" / "apps" / "tools"
    offenders = [str(p.relative_to(REPO)) for p in sorted(tools.rglob("*"))
                 if p.is_file() and p.suffix in (".yaml", ".yml", ".tmpl")
                 and re.search(r"^\s*suspend\s*:", p.read_text(), re.M)]
    assert offenders == []


# Row 31: up some, keep others dark


def test_up_one_keeps_rest_dark(env):
    before = env.tool_state("live")
    env.run("down", "--zone", check=0)
    env.clear_log()
    env.run("up", "live", check=0)
    assert env.tool_state("live") == before
    for tool in ("other", "tools-site"):
        assert_dark(env, tool)
        assert env.snap(ks_name_of(tool))["phase"] == "dark"
    assert not any(re.search(r"\b(other|tools-site)\b", line) for line in env.lines())
