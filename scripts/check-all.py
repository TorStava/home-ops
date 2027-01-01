#!/usr/bin/env python3
"""Run the repository checks CI runs, one PASS, FAIL or SKIP line per check.

Usage: check-all.py [--strict] [--verbose] [CHECK ...]

Every check runs, even after one fails. A failed check prints its output under its FAIL line.
A check whose tool is missing (Docker for promtool and flux-local, kubeconform, node) is
skipped with the reason; `--strict` counts a skip as a failure. A missing Python module (PyYAML,
pytest) is a failure, never a skip, so a bare setup cannot pass. Name checks to run only those.

Exit status: 0 when nothing failed, 1 when a check failed, 2 for a usage error.
Not covered: Flux Local (run it as CLAUDE.md shows), the YAML/shell lint workflow and the CNPG
rollback rehearsal (kind, about 20 minutes: scripts/cnpg-rollback-rehearsal.sh).
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
# The image .github/workflows/kubeconform.yaml renders with; keep the two in step.
FLUX_LOCAL = "ghcr.io/allenporter/flux-local:v8.4.0"


@dataclass
class Check:
    name: str
    commands: list[list[str]]
    tools: list[str] = field(default_factory=list)
    modules: list[str] = field(default_factory=lambda: ["yaml"])
    run: object = None  # A callable that replaces `commands`, for multi-step checks.


def kubeconform(log):
    """Render a scratch copy with flux-local and validate it, as the Kubeconform workflow does."""
    with tempfile.TemporaryDirectory(prefix="check-kubeconform-") as tmp:
        copy = Path(tmp) / "repo"
        files = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT, capture_output=True, check=True,
        ).stdout.decode().split("\0")
        for name in filter(None, files):
            source = ROOT / name
            if source.is_file():  # A file deleted in the working tree is still in the index.
                (copy / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, copy / name, follow_symlinks=False)
        steps = [
            ["git", "init", "-q"],
            ["git", "add", "-A"],
            ["git", "-c", "user.name=check", "-c", "user.email=check@example.com",
             "-c", "commit.gpgsign=false", "commit", "-qm", "scratch", "--no-verify"],
            [PY, "scripts/check-kubeconform.py", "fixture"],
            ["docker", "run", "--rm", "--user", f"{os.getuid()}", "-e", "HOME=/tmp",
             "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory",
             "-e", "GIT_CONFIG_VALUE_0=/w", "-v", f"{copy}:/w", "-w", "/w", FLUX_LOCAL,
             "build", "all", "/w/kubernetes/flux/cluster", "--enable-helm",
             "--output-file", "/w/rendered.yaml"],
            [PY, "scripts/check-kubeconform.py", "check", "rendered.yaml"],
        ]
        for step in steps:
            if not execute(step, copy, log):
                return False
    return True


CHECKS = [
    Check("authentik-blueprints", [[PY, "scripts/check-authentik-blueprints.py"]]),
    Check("external-routes", [[PY, "scripts/check-external-routes.py"]]),
    Check("markdown-links", [[PY, "scripts/check-markdown-links.py"]], modules=[]),
    Check("adr-numbers", [[PY, "scripts/check-adr-numbers.py"]], modules=[]),
    Check("cluster-secret-keys", [[PY, "scripts/check-cluster-secret-keys.py"]], tools=["kubectl"]),
    Check("wp-public-zone-safety", [[PY, "scripts/check-wp-public-zone-safety.py"]], tools=["jq", "curl"]),
    Check("app-inventory", [[PY, "scripts/gen-app-inventory.py", "--check"],
                          [PY, "scripts/gen-app-inventory.py", "--gaps"]]),
    Check("tools-site", [[PY, "scripts/render-tools-site.py", "--check"]]),
    Check("alert-rules", [[PY, "scripts/test-alert-rules.py"]], tools=["docker"]),
    Check("kubeconform", [], tools=["docker", "kubeconform", "git"], run=kubeconform),
    Check("script-tests", [[PY, "-m", "pytest", "-q", "scripts/tests"]],
          tools=["kubectl", "jq", "curl", "openssl"], modules=["yaml", "pytest"]),
    Check("runner-cache", [["node", "--test", "scripts/tests/runner-cache.mjs"]],
          tools=["node"], modules=[]),
]


def execute(command, cwd, log):
    result = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True)
    log.append(result.stdout)
    return result.returncode == 0


def docker_running():
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def missing(check):
    """Why the check cannot run here, or None."""
    for tool in check.tools:
        if shutil.which(tool) is None:
            return f"{tool} not found"
        if tool == "docker" and not docker_running():
            return "the Docker daemon is not reachable"
    return None


def missing_module(check):
    """The first Python module the check needs that is not installed, or None."""
    for module in check.modules:
        if importlib.util.find_spec(module) is None:
            return module
    return None


def main(argv):
    names = [arg for arg in argv if not arg.startswith("-")]
    flags = [arg for arg in argv if arg.startswith("-")]
    known = {check.name for check in CHECKS}
    unknown = [arg for arg in flags if arg not in ("--strict", "--verbose", "-h", "--help")]
    unknown += [name for name in names if name not in known]
    if unknown or "-h" in flags or "--help" in flags:
        print(__doc__.strip(), file=sys.stderr)
        print("\nChecks: " + ", ".join(check.name for check in CHECKS), file=sys.stderr)
        if unknown:
            print("Unknown: " + ", ".join(unknown), file=sys.stderr)
        return 2 if unknown else 0
    strict, verbose = "--strict" in flags, "--verbose" in flags

    failed, skipped = [], []
    for check in CHECKS:
        if names and check.name not in names:
            continue
        reason = missing(check)
        if reason:
            print(f"SKIP {check.name}: {reason}", flush=True)
            skipped.append(check.name)
            continue
        log = []
        module = missing_module(check)
        if module:
            log.append(f"Python module {module} not installed (pip install pyyaml pytest)")
            ok = False
        else:
            try:
                ok = check.run(log) if check.run else all(execute(c, ROOT, log) for c in check.commands)
            except (subprocess.CalledProcessError, OSError) as error:
                log.append(f"{type(error).__name__}: {error}")
                ok = False
        print(f"{'PASS' if ok else 'FAIL'} {check.name}", flush=True)
        output = "".join(log).rstrip()
        if output and (verbose or not ok):
            print("    " + output.replace("\n", "\n    "), flush=True)
        if not ok:
            failed.append(check.name)

    if strict:
        failed += skipped
    if failed:
        print(f"\n{len(failed)} failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    if skipped:
        print(f"\nSkipped: {', '.join(skipped)} (--strict fails on a skip)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
