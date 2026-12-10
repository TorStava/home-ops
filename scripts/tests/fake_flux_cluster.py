"""A fake Kubernetes API with Flux controllers, for the scripts/tools-takedown tests (no cluster).

`kubectl` and `flux` are stubs that call main() here. Every call reads and writes one JSON cluster file, so the
script's own re-reads see the effect of its commands. The file holds:

- objects: the live objects, as the API returns them.
- git: per Kustomization, the objects its path renders (`objects`) and whether it prunes (`prune`, default true).
  A Kustomization reconcile applies them and prunes the objects that carry its labels and are not rendered.
- charts: per HelmRelease, the objects its chart renders. A HelmRelease reconcile is a Helm upgrade only when the
  release is listed in `upgrade`: it then recreates missing chart objects and resets replicas to the chart value.
  Otherwise a reconcile changes nothing, as with no new chart or values and no drift detection.
- pending: `flux resume` clears suspend and leaves the reconcile pending; `flux reconcile` runs it. A test runs what
  is still pending after the script exits with run_pending() (a delayed reconcile).
- fail_once: substrings of a write command line; the first write that matches fails and the entry is dropped.
- triggers: a reconcile in flight. On the first write that matches `on`, the trigger arms and marks `object`
  Reconciling=True with reason Progressing (a reconcile running now). After `reads` more reads of Kustomizations or HelmReleases it fires: `creates` are added or
  replaced, `sets` change one field, and Reconciling clears. `reads: 0` fires before the matching write is applied.

Every call is appended to the log file with its arguments, stdin, whether it writes, and for writes a copy of
the snapshot files in $TOOLS_TAKEDOWN_STATE at that moment.
"""

import copy
import json
import os
import sys

KINDS = {
    "kustomization": "Kustomization",
    "ks": "Kustomization",
    "helmrelease": "HelmRelease",
    "hr": "HelmRelease",
    "deployment": "Deployment",
    "statefulset": "StatefulSet",
    "daemonset": "DaemonSet",
    "cronjob": "CronJob",
    "job": "Job",
    "pod": "Pod",
    "horizontalpodautoscaler": "HorizontalPodAutoscaler",
    "scaledobject": "ScaledObject",
    "httproute": "HTTPRoute",
    "grpcroute": "GRPCRoute",
}
WORKLOADS = ("Deployment", "StatefulSet")
KS_NAME = "kustomize.toolkit.fluxcd.io/name"


def kind_of(resource):
    word = resource.split(".", 1)[0].lower()
    if word not in KINDS and word.endswith("s"):
        word = word[:-1]
    if word not in KINDS:
        raise SystemExit(f"error: the server doesn't have a resource type \"{resource}\"")
    return KINDS[word]


def load(path):
    with open(path) as f:
        return json.load(f)


def save(path, cluster):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cluster, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def key(obj):
    m = obj["metadata"]
    return obj["kind"], m.get("namespace"), m["name"]


def find(cluster, kind, ns, name):
    for obj in cluster["objects"]:
        if key(obj) == (kind, ns, name):
            return obj
    return None


def remove(cluster, kind, ns, name):
    cluster["objects"] = [o for o in cluster["objects"] if key(o) != (kind, ns, name)]


def set_replicas(obj, n):
    obj.setdefault("spec", {})["replicas"] = n
    obj.setdefault("status", {})["replicas"] = n


def set_condition(obj, ctype, status, reason=None):
    conds = obj.setdefault("status", {}).setdefault("conditions", [])
    conds[:] = [c for c in conds if c.get("type") != ctype]
    conds.append({"type": ctype, "status": status, **({"reason": reason} if reason else {})})


def upsert(cluster, obj):
    obj = copy.deepcopy(obj)
    remove(cluster, *key(obj))
    cluster["objects"].append(obj)


def apply_rendered(cluster, rendered):
    """Server-side apply of one rendered object: fields it does not set (such as suspend) stay as they are."""
    cur = find(cluster, *key(rendered))
    if cur is None:
        upsert(cluster, rendered)
        return
    spec = copy.deepcopy(rendered.get("spec", {}))
    if cur["kind"] in ("HelmRelease", "Kustomization") and "suspend" in cur.get("spec", {}):
        spec.setdefault("suspend", cur["spec"]["suspend"])
    cur["spec"] = {**cur.get("spec", {}), **spec}
    if cur["kind"] in WORKLOADS and "replicas" in spec:
        set_replicas(cur, spec["replicas"])


def reconcile(cluster, kind, ns, name):
    if kind == "Kustomization":
        git = cluster.get("git", {}).get(name)
        if git is None:
            return
        rendered = git.get("objects", [])
        for obj in rendered:
            apply_rendered(cluster, obj)
        if git.get("prune", True):
            keep = {key(o) for o in rendered}
            for obj in list(cluster["objects"]):
                labels = obj["metadata"].get("labels", {})
                if labels.get(KS_NAME) == name and key(obj) not in keep:
                    remove(cluster, *key(obj))
    elif kind == "HelmRelease" and name in cluster.get("upgrade", []):
        for obj in cluster.get("charts", {}).get(name, []):
            apply_rendered(cluster, obj)


def run_pending(cluster):
    for kind, ns, name in cluster.get("pending", []):
        obj = find(cluster, kind, ns, name)
        if obj is not None and not obj["spec"].get("suspend"):
            reconcile(cluster, kind, ns, name)
    cluster["pending"] = []


def fire(cluster, trigger):
    for obj in trigger.get("creates", []):
        upsert(cluster, obj)
    for s in trigger.get("sets", []):
        obj = find(cluster, s["kind"], s.get("namespace", "tools"), s["name"])
        if s["field"] == "replicas":
            set_replicas(obj, s["value"])
    if trigger.get("object"):
        obj = find(cluster, *trigger["object"])
        if obj is not None:
            set_condition(obj, "Reconciling", "False")
    trigger["done"] = True


def snapshots():
    state = os.environ.get("TOOLS_TAKEDOWN_STATE")
    out = {}
    if state and os.path.isdir(state):
        for name in sorted(os.listdir(state)):
            if name.endswith(".json"):
                with open(os.path.join(state, name)) as f:
                    out[name] = f.read()
    return out


def parse(args):
    pos, flags = [], {}
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-n", "--namespace", "-o", "-f"):
            flags[a.lstrip("-")[0]] = args[i + 1]
            i += 2
            continue
        if a == "-A":
            flags["A"] = True
        elif a.startswith("--"):
            name, _, value = a[2:].partition("=")
            flags[name] = value or True
        else:
            pos.append(a)
        i += 1
    return pos, flags


def target(pos):
    """`kind/name` or `kind name` after the verb."""
    if "/" in pos[1]:
        res, name = pos[1].split("/", 1)
    else:
        res, name = pos[1], pos[2]
    return kind_of(res), name


def fail(msg):
    sys.stderr.write(msg + "\n")
    return 1


def kubectl(cluster, pos, flags, stdin):
    verb = pos[0]
    ns = flags.get("n", "default")
    if verb == "get":
        kinds = [kind_of(r) for r in pos[1].split(",")]
        if {"Kustomization", "HelmRelease"} & set(kinds):
            for trig in cluster.get("triggers", []):
                if trig.get("armed") and not trig.get("done"):
                    trig["reads"] -= 1
                    if trig["reads"] <= 0:
                        fire(cluster, trig)
        items = [
            copy.deepcopy(o)
            for o in cluster["objects"]
            if o["kind"] in kinds and (flags.get("A") or o["metadata"].get("namespace") == ns)
        ]
        print(json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))
        return 0
    if verb == "scale":
        kind, name = target(pos)
        obj = find(cluster, kind, ns, name)
        if obj is None:
            return fail(f'Error from server (NotFound): {kind} "{name}" not found')
        set_replicas(obj, int(flags["replicas"]))
        print(f"{kind.lower()}/{name} scaled")
        return 0
    if verb == "delete":
        kind, name = target(pos)
        if find(cluster, kind, ns, name) is None:
            return 0 if flags.get("ignore-not-found") else fail(f'Error from server (NotFound): "{name}" not found')
        remove(cluster, kind, ns, name)
        print(f"{kind.lower()}/{name} deleted")
        return 0
    if verb == "create" and flags.get("f") == "-":
        obj = json.loads(stdin)
        # Like kubectl's default strict field validation and the API server's create checks.
        unknown = sorted(set(obj) - {"apiVersion", "kind", "metadata", "spec"})
        if unknown:
            return fail(f'Error from server (BadRequest): strict decoding error: unknown field "{unknown[0]}"')
        if obj["metadata"].get("resourceVersion"):
            return fail("Error from server (BadRequest): resourceVersion should not be set on objects to be created")
        obj["metadata"].setdefault("namespace", ns)
        if obj["metadata"]["namespace"] != ns:
            return fail("error: the namespace from the provided object does not match")
        if find(cluster, *key(obj)) is not None:
            return fail(f'Error from server (AlreadyExists): "{obj["metadata"]["name"]}" already exists')
        obj["metadata"]["uid"] = "uid-recreated"
        upsert(cluster, obj)
        print(f"{obj['kind'].lower()}/{obj['metadata']['name']} created")
        return 0
    return fail(f"fake kubectl: unsupported {pos}")


def flux(cluster, pos, flags):
    verb, res, name = pos[0], pos[1], pos[2]
    kind = kind_of(res)
    ns = flags.get("n", "flux-system")
    obj = find(cluster, kind, ns, name)
    if obj is None:
        return fail(f"✗ {kind} object '{name}' not found in '{ns}' namespace")
    if verb == "suspend":
        obj["spec"]["suspend"] = True
        return 0
    if verb == "resume":
        obj["spec"]["suspend"] = False
        cluster.setdefault("pending", []).append([kind, ns, name])
        return 0
    if verb == "reconcile":
        if flags.get("force"):
            return fail("fake flux: --force is never expected")
        if obj["spec"].get("suspend"):
            return fail("✗ resource is suspended")
        reconcile(cluster, kind, ns, name)
        cluster["pending"] = [p for p in cluster.get("pending", []) if p != [kind, ns, name]]
        return 0
    return fail(f"fake flux: unsupported {pos}")


def main(tool):
    path = os.environ["FAKE_CLUSTER"]
    args = sys.argv[1:]
    pos, flags = parse(args)
    stdin = sys.stdin.read() if flags.get("f") == "-" else ""
    cluster = load(path)
    line = " ".join([tool] + args)
    writes = not (tool == "kubectl" and pos and pos[0] == "get")
    entry = {"tool": tool, "args": args, "stdin": stdin, "write": writes}
    if writes:
        entry["snapshots"] = snapshots()
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(json.dumps(entry) + "\n")
    if writes:
        for pattern in list(cluster.get("fail_once", [])):
            if pattern in line:
                cluster["fail_once"].remove(pattern)
                save(path, cluster)
                sys.exit(fail(f"fake: injected failure on {pattern!r}"))
        for trig in cluster.get("triggers", []):
            if not trig.get("armed") and trig["on"] in line:
                trig["armed"] = True
                if trig.get("object"):
                    obj = find(cluster, *trig["object"])
                    if obj is not None:
                        set_condition(obj, "Reconciling", "True", "Progressing")
                if trig.get("reads", 0) <= 0:
                    fire(cluster, trig)
    try:
        rc = kubectl(cluster, pos, flags, stdin) if tool == "kubectl" else flux(cluster, pos, flags)
    except SystemExit as e:
        sys.stderr.write(f"{e}\n")
        rc = 1
    save(path, cluster)
    sys.exit(rc)
