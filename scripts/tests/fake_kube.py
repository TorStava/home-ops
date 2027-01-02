#!/usr/bin/env python3
"""A fake kubectl, flux, helm or kind for test_cnpg_rehearsal.py (installed under those names).

FAKE_RULES is a JSON list of {"tool", "match" (a regex searched in the space-joined arguments), "out", "rc"}; the
first rule of this tool that matches answers, and a call no rule matches fails (exit 1), as a broken API would.
Every call is appended to FAKE_LOG as a JSON line with the tool, the arguments and the kubeconfig it would use
(--kubeconfig, else KUBECONFIG). With FAKE_KIND_KUBECONFIG set, a cluster client that would use another kubeconfig
logs a violation and exits 97. kind: `get clusters` prints FAKE_KIND_EXISTING, `create cluster --kubeconfig F`
writes F with the context in FAKE_KIND_CONTEXT, `delete cluster` is logged.
"""

import json
import os
import re
import sys

tool = os.path.basename(sys.argv[0])
args = sys.argv[1:]
line = " ".join(args)


def flag(name):
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


kubeconfig = flag("--kubeconfig") or os.environ.get("KUBECONFIG", "")
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"tool": tool, "args": args, "kubeconfig": kubeconfig}) + "\n")

if tool in ("kubectl", "flux", "helm"):
    want = os.environ.get("FAKE_KIND_KUBECONFIG")
    if want and kubeconfig != want:
        with open(os.environ["FAKE_LOG"], "a") as log:
            log.write(json.dumps({"violation": tool, "args": args, "kubeconfig": kubeconfig}) + "\n")
        sys.exit(97)
    if "-f" in args and args[args.index("-f") + 1 :][:1] == ["-"] or (tool == "kubectl" and "-i" in args):
        sys.stdin.read()

if tool == "kind":
    if args[:2] == ["get", "clusters"]:
        print(os.environ.get("FAKE_KIND_EXISTING", ""))
        sys.exit(0)
    if args[:2] == ["create", "cluster"]:
        with open(flag("--kubeconfig"), "w") as f:
            f.write("current-context: %s\n" % os.environ.get("FAKE_KIND_CONTEXT", "kind-" + (flag("--name") or "kind")))
        sys.exit(0)
    if args[:2] == ["delete", "cluster"]:
        sys.exit(0)

for rule in json.loads(os.environ.get("FAKE_RULES", "[]")):
    if rule.get("tool", "kubectl") == tool and re.search(rule["match"], line):
        sys.stdout.write(rule.get("out", ""))
        sys.exit(rule.get("rc", 0))
sys.stderr.write("fake %s: no rule for: %s\n" % (tool, line))
sys.exit(1)
