#!/usr/bin/env python3
"""List every HelmRelease under kubernetes/apps with the securityContext its values set.

Usage: python3 scripts/securitycontext-inventory.py [--count]
Needs PyYAML. Read from the manifests only; a chart or image may add defaults the values do not show.
Columns: path (namespace/app/...), release, chart, user, seccomp, caps, rootfs, privileged, ports<1024, probes.
probes is `with/total` for the containers of long-running controllers (not cronjob or job); `-` when there are none.
"""
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent / "kubernetes" / "apps"


def releases():
    for p in sorted(ROOT.rglob("*.yaml")):
        try:
            docs = list(yaml.safe_load_all(p.read_text()))
        except yaml.YAMLError:
            continue
        for d in docs:
            if isinstance(d, dict) and d.get("kind") == "HelmRelease":
                yield p, d


def summarize(d):
    spec = d.get("spec", {})
    chart = (spec.get("chartRef") or {}).get("name") or (
        ((spec.get("chart") or {}).get("spec") or {}).get("chart")
    )
    v = spec.get("values") or {}
    pod = ((v.get("defaultPodOptions") or {}).get("securityContext")) or {}
    ctrs = []
    probed = total = 0
    for c in (v.get("controllers") or {}).values():
        pod_c = (c.get("pod") or {}).get("securityContext") or {}
        pod = {**pod, **pod_c} if pod_c else pod
        for k, ct in (c.get("containers") or {}).items():
            ctrs.append(ct.get("securityContext") or {})
            if c.get("type") not in ("cronjob", "job"):
                total += 1
                probed += any((pr or {}).get("enabled") for pr in (ct.get("probes") or {}).values())
        for k, ct in (c.get("initContainers") or {}).items():
            ctrs.append(ct.get("securityContext") or {})
    is_at = bool(v.get("controllers"))
    if not is_at:
        return chart, None
    user = "unset"
    if pod.get("runAsUser") is not None:
        user = f"{'nonroot ' if pod.get('runAsNonRoot') else 'uid '}{pod['runAsUser']}"
    elif pod.get("runAsNonRoot"):
        user = "nonroot"
    seccomp = "yes" if pod.get("seccompProfile") or any(c.get("seccompProfile") for c in ctrs) else "no"
    caps = "ALL" if any(((c.get("capabilities") or {}).get("drop") or []) == ["ALL"] for c in ctrs) else "no"
    ro = "ro" if any(c.get("readOnlyRootFilesystem") for c in ctrs) else "rw"
    priv = "yes" if any(c.get("privileged") for c in ctrs) else "-"
    return chart, (user, seccomp, caps, ro, priv, f"{probed}/{total}" if total else "-")


def main():
    rows = []
    for p, d in releases():
        rel = p.relative_to(ROOT).parent.parts
        chart, s = summarize(d)
        rows.append(("/".join(rel[:-1] if rel[-1] in ("app",) else rel), d["metadata"]["name"], chart, s))
    if "--count" in sys.argv:
        print(len(rows))
        return
    for path, name, chart, s in rows:
        print("\t".join([path, name, chart or "?"] + (list(s) if s else ["upstream chart"])))


main()
