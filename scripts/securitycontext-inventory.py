#!/usr/bin/env python3
"""List every HelmRelease under kubernetes/apps with the securityContext its values set.

Usage: python3 scripts/securitycontext-inventory.py [--count] [--no-probes]
Needs PyYAML. Read from the manifests only; a chart or image may add defaults the values do not show.
Columns: path (namespace/app/...), release, chart, user, seccomp, caps, rootfs, privileged, probes.
probes counts the long-running containers (not in a job or cronjob controller) with at least one enabled
liveness, readiness or startup probe: `yes` (all), `none`, `k/n` (some), `-` (only jobs and cronjobs),
`chart` (a chart other than app-template that sets its own probe defaults).
--no-probes lists only the app-template releases whose probes column is `none` or `k/n`.
"""
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent / "kubernetes" / "apps"
JOB_TYPES = ("cronjob", "job")


def releases(root=ROOT):
    for p in sorted(root.rglob("*.yaml")):
        try:
            docs = list(yaml.safe_load_all(p.read_text()))
        except yaml.YAMLError:
            continue
        for d in docs:
            if isinstance(d, dict) and d.get("kind") == "HelmRelease":
                yield p, d


def probes(values):
    """Probe coverage of the long-running containers of app-template values (see the module docstring)."""
    total = probed = 0
    for c in (values.get("controllers") or {}).values():
        if (c.get("type") or "deployment") in JOB_TYPES:
            continue
        for ct in (c.get("containers") or {}).values():
            total += 1
            if any((p or {}).get("enabled") for p in ((ct or {}).get("probes") or {}).values()):
                probed += 1
    if not total:
        return "-"
    if probed == total:
        return "yes"
    return "none" if not probed else f"{probed}/{total}"


def summarize(d):
    spec = d.get("spec", {})
    chart = (spec.get("chartRef") or {}).get("name") or (
        ((spec.get("chart") or {}).get("spec") or {}).get("chart")
    )
    v = spec.get("values") or {}
    pod = ((v.get("defaultPodOptions") or {}).get("securityContext")) or {}
    ctrs = []
    for c in (v.get("controllers") or {}).values():
        pod_c = (c.get("pod") or {}).get("securityContext") or {}
        pod = {**pod, **pod_c} if pod_c else pod
        for k, ct in (c.get("containers") or {}).items():
            ctrs.append(ct.get("securityContext") or {})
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
    # Other charts built on the same library (immich) ship their own probe defaults.
    return chart, (user, seccomp, caps, ro, priv, probes(v) if chart == "app-template" else "chart")


def rows(root=ROOT, no_probes=False):
    out = []
    for p, d in releases(root):
        rel = p.relative_to(root).parent.parts
        chart, s = summarize(d)
        if no_probes and not (s and s[-1] not in ("yes", "-", "chart")):
            continue
        out.append(("/".join(rel[:-1] if rel[-1] in ("app",) else rel), d["metadata"]["name"], chart, s))
    return out


def main(argv):
    unknown = [a for a in argv if a not in ("--count", "--no-probes")]
    if unknown:
        sys.exit(f"unknown argument: {' '.join(unknown)}")
    rows_ = rows(no_probes="--no-probes" in argv)
    if "--count" in argv:
        print(len(rows_))
        return
    for path, name, chart, s in rows_:
        print("\t".join([path, name, chart or "?"] + (list(s) if s else ["upstream chart"])))


if __name__ == "__main__":
    main(sys.argv[1:])
