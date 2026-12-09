"""Exercise scripts/wp-public-reset against a fake kubectl (no cluster). Hostnames are example.com."""

import json
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "wp-public-reset"
HOSTS = "wptest-a.example.com wptest-b.example.com"
SECRET_URL = "https://fixtures.example.com/db.sql.gz?token=SUPERSECRET"

FAKE_KUBECTL = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if a[:2] == ["-n", "wp-public"]:
    a = a[2:]
log = os.environ["FAKE_LOG"]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
open(log, "a").write(json.dumps({"args": a, "stdin": stdin}) + "\n")
verb = a[0]
fail = os.environ.get("FAKE_JOB_STATE", "ok")
if verb == "get" and a[1] == "job":
    if "-o" not in a:
        sys.exit(1)  # no old job
    print(json.dumps({"status": {"succeeded": 1} if fail == "ok" else {"failed": 1}}))
elif verb == "get" and a[1] == "deployment" and "-o" in a:
    print(json.dumps({"spec": {"selector": {"matchLabels": {"app": "x"}}}}))
elif verb == "get" and a[1] == "pods" and "-o" in a and "name" in a[-1]:
    pass  # no pods left
elif verb == "logs":
    print("[1s] done")
"""


def run(tmp, args, env=None, job_state="ok"):
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    k = bindir / "kubectl"
    k.write_text(FAKE_KUBECTL)
    k.chmod(0o755)
    log = tmp / "log"
    e = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "FAKE_LOG": str(log),
        "FAKE_JOB_STATE": job_state,
        "WP_PUBLIC_HOSTS": HOSTS,
        **(env or {}),
    }
    p = subprocess.run([str(SCRIPT), *args], env=e, capture_output=True, text=True, timeout=60)
    calls = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return p, calls


def verbs(calls):
    return [" ".join(c["args"][:3]) for c in calls]


def test_refuses_unknown_site_and_bad_source_before_any_call(tmp_path):
    for args in (
        ["other", "--db", SECRET_URL, "--content", SECRET_URL],
        ["wptest-a", "--db", "http://x.example.com/a", "--content", SECRET_URL],
        ["wptest-a", "--db", "/nonexistent", "--content", SECRET_URL],
        ["wptest-a", "--db", SECRET_URL],
    ):
        p, calls = run(tmp_path, args)
        assert p.returncode != 0
        assert calls == []


def test_print_job_has_no_secret_and_targets_one_site(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL, "--print-job"])
    assert p.returncode == 0, p.stderr
    assert calls == []
    assert "SUPERSECRET" not in p.stdout
    assert "name: wptest-a-reset" in p.stdout
    assert "wptest-b" not in p.stdout
    assert 'TO_URL, value: "https://wptest-a.example.com"' in p.stdout


def test_order_secret_and_no_url_in_output(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL])
    assert p.returncode == 0, p.stderr
    assert "SUPERSECRET" not in p.stdout + p.stderr
    v = verbs(calls)
    down = next(i for i, x in enumerate(v) if x.startswith("scale deployment wptest-a-wordpress") and "--replicas=0" in calls[i]["args"])
    create = next(i for i, x in enumerate(v) if x.startswith("create -f"))
    up = next(i for i, x in enumerate(v) if x.startswith("scale deployment") and "--replicas=1" in calls[i]["args"])
    assert down < create < up
    # The URL is only in the Secret that is applied on stdin; every argument list is free of it.
    assert all("SUPERSECRET" not in " ".join(c["args"]) for c in calls)
    assert any("SUPERSECRET" in c["stdin"] for c in calls if c["args"][:1] == ["apply"])
    assert not any("SUPERSECRET" in c["stdin"] for c in calls if c["args"][:1] == ["create"])
    # Nothing outside wptest-a is touched, and the Secret is removed at the end.
    assert not any("wptest-b" in " ".join(c["args"]) for c in calls)
    assert any(c["args"][:2] == ["delete", "secret"] for c in calls)


def test_failure_leaves_site_scaled_down(tmp_path):
    p, calls = run(tmp_path, ["wptest-b", "--db", SECRET_URL, "--content", SECRET_URL], job_state="failed")
    assert p.returncode != 0
    assert "stays at 0" in p.stderr
    assert not any("--replicas=1" in c["args"] for c in calls)
    assert any(c["args"][:2] == ["delete", "secret"] for c in calls)
