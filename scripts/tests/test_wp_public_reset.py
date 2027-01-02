"""Exercise scripts/wp-public-reset against a fake kubectl (no cluster). Hostnames are example.com."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "wp-public-reset"
HOSTS = "wptest-a.example.com wptest-b.example.com"
SECRET_URL = "https://fixtures.example.com/db.sql.gz?token=SUPERSECRET"

FAKE_KUBECTL = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
log = os.environ["FAKE_LOG"]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()

def unexpected():
    open(log, "a").write(json.dumps({"args": a, "stdin": stdin, "unexpected": True}) + "\n")
    sys.stderr.write("unexpected kubectl call: " + repr(a) + "\n")
    sys.exit(3)

if a[:2] == ["-n", "wp-public"]:
    a = a[2:]
    if not a or a[0] == "proxy" or any(arg == "--namespace" or arg.startswith(("-n", "--namespace=")) for arg in a):
        unexpected()
elif a != ["proxy", "--port=0"]:
    unexpected()
open(log, "a").write(json.dumps({"args": a, "stdin": stdin}) + "\n")
verb = a[0]
state = os.environ["FAKE_STATE"]
lockfile = os.path.join(state, "lock.json")
fail = os.environ.get("FAKE_JOB_STATE", "ok")
def load_lock():
    return json.load(open(lockfile)) if os.path.exists(lockfile) else None
secretfile = os.path.join(state, "secret.json")
def kind_of(text):
    try:
        return json.loads(text).get("kind")
    except ValueError:
        return None
if verb == "create" and a[:2] == ["create", "-f"] and kind_of(stdin) == "Secret":
    if os.environ.get("FAKE_SECRET_EXISTS"):
        # A Secret of that name is there already (not ours): create must fail and leave it alone.
        open(secretfile, "w").write(json.dumps({"name": "theirs", "uid": "uid-secret-theirs", "data": "theirs"}))
        sys.stderr.write("AlreadyExists\n")
        sys.exit(1)
    if os.environ.get("FAKE_SECRET_FAIL"):
        sys.stderr.write("Forbidden\n")
        sys.exit(1)
    obj = json.loads(stdin)
    if os.environ.get("FAKE_SECRET_NOUID"):
        # The API answers without a UID, and the name now belongs to a replacement.
        open(secretfile, "w").write(json.dumps({"name": obj["metadata"]["name"], "uid": "uid-secret-replacement", "data": "replacement"}))
        print(json.dumps(obj))
        sys.exit(0)
    obj["metadata"]["uid"] = "uid-secret-mine"
    open(secretfile, "w").write(json.dumps({"name": obj["metadata"]["name"], "uid": "uid-secret-mine", "data": "mine"}))
    if os.environ.get("FAKE_SECRET_SWAP"):
        # Someone replaces the Secret after this run created it, before cleanup.
        open(secretfile, "w").write(json.dumps({"name": obj["metadata"]["name"], "uid": "uid-secret-replacement", "data": "replacement"}))
    print(json.dumps(obj))
elif verb == "proxy" and os.environ.get("FAKE_REAL_KUBECTL"):
    os.execv(os.environ["FAKE_REAL_KUBECTL"], ["kubectl", "proxy", "--port=0"])
elif verb == "proxy":
    # Like `kubectl proxy --port=0`: serve on a free loopback port, and enforce the UID precondition of a DELETE body.
    import http.server
    class H(http.server.BaseHTTPRequestHandler):
        def do_DELETE(self):
            if not self.path.startswith("/api/v1/namespaces/wp-public/secrets/"):
                open(log, "a").write(json.dumps({"args": ["DELETE", self.path], "unexpected": True}) + "\n")
                self.send_response(404)
                self.end_headers()
                return
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            open(log, "a").write(json.dumps({"args": ["DELETE", self.path], "stdin": body}) + "\n")
            cur = json.load(open(secretfile)) if os.path.exists(secretfile) else None
            try:
                want = json.loads(body).get("preconditions", {}).get("uid")
            except ValueError:
                want = None
            code = 404 if cur is None else 409 if cur["uid"] != want else 200
            if code == 200:
                os.remove(secretfile)
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()
        def log_message(self, *x):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    print("Starting to serve on 127.0.0.1:%d" % srv.server_address[1], flush=True)
    srv.serve_forever()
elif verb == "delete" and a[1] == "secret":
    if os.path.exists(secretfile):
        os.remove(secretfile)
elif verb == "create" and a[:2] == ["create", "-f"] and '"ConfigMap"' in stdin:
    if os.path.exists(lockfile):
        sys.stderr.write("AlreadyExists\n")
        sys.exit(1)
    obj = json.loads(stdin)
    obj["metadata"].update(uid="uid-mine", resourceVersion="1")
    open(lockfile, "w").write(json.dumps(obj))
    print(json.dumps(obj))
elif verb == "get" and a[1] == "configmap":
    cur = load_lock()
    if cur is None:
        sys.exit(1)
    print(json.dumps(cur))
    if os.environ.get("FAKE_SWAP_LOCK") and cur["metadata"]["uid"] == "uid-mine" and cur["data"]["state"] == "held":
        # Another run replaces the lock right after this read (the window between check and release).
        open(lockfile, "w").write(json.dumps({"metadata": {"name": "x", "uid": "uid-theirs", "resourceVersion": "9"},
                                              "data": {"owner": "other-run", "state": "held"}}))
elif verb == "replace":
    cur, obj = load_lock(), json.loads(stdin)
    if cur is None or obj["metadata"].get("uid") != cur["metadata"]["uid"] or obj["metadata"].get("resourceVersion") != cur["metadata"]["resourceVersion"]:
        sys.stderr.write("Conflict\n")
        sys.exit(1)
    obj["metadata"]["resourceVersion"] = str(int(cur["metadata"]["resourceVersion"]) + 1)
    open(lockfile, "w").write(json.dumps(obj))
    print(json.dumps(obj))
elif verb == "delete" and a[1] == "configmap":
    sys.stderr.write("the script must not delete the lock\n")
    sys.exit(3)
elif verb == "get" and a[1] == "job":
    if "-o" not in a:
        sys.exit(1) if not os.environ.get("FAKE_OLD_JOB") else None
        sys.exit(0)
    if os.environ.get("FAKE_OLD_JOB") == "running":
        print(json.dumps({"status": {}}))  # created, no pod yet: active is not set
    else:
        c = [{"type": "Complete" if fail == "ok" else "Failed", "status": "True"}]
        print(json.dumps({"status": {"succeeded": 1, "conditions": c} if fail == "ok" else {"failed": 1, "conditions": c}}))
elif verb == "get" and a[1] == "deployment" and "-o" in a:
    claim = os.environ.get("FAKE_CLAIM", a[2].replace("-wordpress", "-html"))
    print(json.dumps({"spec": {"selector": {"matchLabels": {"app": "x"}},
                               "template": {"spec": {"volumes": [{"persistentVolumeClaim": {"claimName": claim}}]}}}}))
elif verb == "get" and a[1] == "pods" and a[-2:] == ["-o", "name"]:
    sys.exit(1 if os.environ.get("FAKE_POD_LIST_FAIL") else 0)
elif verb == "get" and a[1] == "pods" and a[-1].startswith("jsonpath="):
    print("wptest-a-reset-pod")
elif verb == "logs" and len(a) == 2 and a[1] in {"job/wptest-a-reset", "job/wptest-b-reset"}:
    print("[1s] done")
elif verb == "get" and len(a) == 3 and a[1:] in [
    [kind, site + suffix] for site in ("wptest-a", "wptest-b")
    for kind, suffix in (("deployment", "-wordpress"), ("statefulset", "-db"))
]:
    pass
elif verb == "scale" and len(a) == 4 and a[1] == "deployment" and a[2] in {"wptest-a-wordpress", "wptest-b-wordpress"} and a[3].startswith("--replicas="):
    pass
elif verb == "wait" and (a[1:5] == ["--for=delete", "pod", "-l", "app=x"] or a[1:3] == ["--for=condition=Ready", "pod/wptest-a-reset-pod"]):
    pass
elif verb == "rollout" and len(a) == 5 and a[1] == "status" and a[2:4] in [
    [kind, site + suffix] for site in ("wptest-a", "wptest-b")
    for kind, suffix in (("deployment", "-wordpress"), ("statefulset", "-db"))
]:
    pass
elif a == ["create", "-f", "-"] and "kind: Job" in stdin and "namespace: wp-public" in stdin:
    pass
elif verb == "delete" and a[1:] in [
    ["job", job, *flags] for job in ("wptest-a-reset", "wptest-b-reset")
    for flags in (["--wait=true"], ["--ignore-not-found", "--wait=false"])
]:
    pass
elif verb == "exec" and a[1:] in [
    ["-i", "wptest-a-reset-pod", "--", "sh", "-c", "[ -p /scratch/db ] && cat >/scratch/db"],
    ["-i", "wptest-a-reset-pod", "--", "sh", "-c", "[ -p /scratch/content ] && cat >/scratch/content"],
    ["wptest-a-reset-pod", "--", "mv", "/scratch/plugin.zip.part", "/scratch/plugin.zip"],
]:
    pass
elif verb == "cp" and len(a) == 4 and a[1] == "--" and a[3] == "wptest-a-reset-pod:/scratch/plugin.zip.part":
    pass
else:
    unexpected()
"""


def run(tmp, args, env=None, job_state="ok"):
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    k = bindir / "kubectl"
    k.write_text(FAKE_KUBECTL)
    k.chmod(0o755)
    log = tmp / "log"
    state = tmp / "state"
    state.mkdir(exist_ok=True)
    e = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "FAKE_LOG": str(log),
        "FAKE_JOB_STATE": job_state,
        "FAKE_STATE": str(state),
        "WP_PUBLIC_HOSTS": HOSTS,
        **(env or {}),
    }
    p = subprocess.run([str(SCRIPT), *args], env=e, capture_output=True, text=True, timeout=60)
    calls = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    assert not any(c.get("unexpected") for c in calls), calls
    return p, calls


def lock_free(tmp):
    f = tmp / "state" / "lock.json"
    return not f.exists() or json.loads(f.read_text())["data"]["state"] == "released"


def verbs(calls):
    return [" ".join(c["args"][:3]) for c in calls]


@pytest.mark.parametrize("args", [
    ["get", "deployment", "wptest-a-wordpress"],
    ["-n", "default", "get", "deployment", "wptest-a-wordpress"],
    ["-n", "wp-public", "unsupported"],
    ["-n", "wp-public", "get", "deployment", "wptest-a-wordpress", "--namespace=default", "-o", "json"],
    ["-n", "wp-public", "get", "deployment", "wptest-a-wordpress", "-n=default", "-o", "json"],
    ["-n", "wp-public", "get", "deployment", "wptest-a-wordpress", "-ndefault", "-o", "json"],
    ["-n", "wp-public", "delete", "job", "wptest-a-reset", "other-job", "--wait=false"],
    ["-n", "wp-public", "delete", "job", "wptest-a-reset", "--ignore-not-found", "--wait=false", "other-job"],
])
def test_fake_kubectl_rejects_unexpected_calls(tmp_path, args):
    fake = tmp_path / "kubectl"
    fake.write_text(FAKE_KUBECTL)
    log = tmp_path / "log"
    p = subprocess.run(["python3", str(fake), *args], input="", capture_output=True, text=True,
                       env={**os.environ, "FAKE_LOG": str(log), "FAKE_STATE": str(tmp_path)})
    assert p.returncode == 3
    assert json.loads(log.read_text().splitlines()[-1])["unexpected"]


def test_refuses_unknown_site_and_bad_source_before_any_call(tmp_path):
    for args in (
        ["other", "--db", SECRET_URL, "--content", SECRET_URL],
        ["wptest-a wptest-b", "--db", SECRET_URL, "--content", SECRET_URL],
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
    assert "wptest-b-" not in p.stdout and "wptest-b." not in p.stdout
    assert 'TO_URL, value: "https://wptest-a.example.com"' in p.stdout


def test_order_secret_and_no_url_in_output(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL])
    assert p.returncode == 0, p.stderr
    assert "SUPERSECRET" not in p.stdout + p.stderr
    v = verbs(calls)
    down = next(i for i, x in enumerate(v) if x.startswith("scale deployment wptest-a-wordpress") and "--replicas=0" in calls[i]["args"])
    create = next(i for i, x in enumerate(v) if x.startswith("create -f") and "kind: Job" in calls[i]["stdin"])
    up = next(i for i, x in enumerate(v) if x.startswith("scale deployment") and "--replicas=1" in calls[i]["args"])
    assert down < create < up
    # The URL is only in the Secret that is created on stdin; every argument list is free of it.
    assert all("SUPERSECRET" not in " ".join(c["args"]) for c in calls)
    assert any("SUPERSECRET" in c["stdin"] for c in calls if secret_create(c))
    assert not any("SUPERSECRET" in c["stdin"] for c in calls if c["args"][:2] == ["create", "-f"] and not secret_create(c))
    assert not any(c["args"][:1] == ["apply"] for c in calls)
    # Nothing outside wptest-a is touched, and the Secret is removed at the end.
    assert not any("wptest-b" in " ".join(c["args"]) for c in calls)
    assert any(c["args"][:1] == ["DELETE"] for c in calls)
    # The lock is taken before the Secret, the scale and the Job, and released at the end.
    first = next(i for i, c in enumerate(calls) if c["args"][:2] == ["create", "-f"])
    assert '"ConfigMap"' in calls[first]["stdin"]
    assert first < down
    assert first < next(i for i, c in enumerate(calls) if secret_create(c))
    assert lock_free(tmp_path)


def test_failure_leaves_site_scaled_down(tmp_path):
    p, calls = run(tmp_path, ["wptest-b", "--db", SECRET_URL, "--content", SECRET_URL], job_state="failed")
    assert p.returncode != 0
    assert "stays at 0" in p.stderr
    assert not any("--replicas=1" in c["args"] for c in calls)
    assert any(c["args"][:1] == ["DELETE"] for c in calls)


def test_pod_list_failure_prevents_reset(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL],
                   env={"FAKE_POD_LIST_FAIL": "1"})
    assert p.returncode != 0
    assert "could not verify" in p.stderr
    assert not any("kind: Job" in c["stdin"] or "--replicas=1" in c["args"] for c in calls)


def test_local_uploads_wait_for_pipes_and_publish_complete_plugin(tmp_path):
    for name in ("fixture.sql", "content.tgz", "plugin.zip"):
        (tmp_path / name).write_text(name)
    p, calls = run(tmp_path, ["wptest-a", "--db", str(tmp_path / "fixture.sql"),
                            "--content", str(tmp_path / "content.tgz"), "--plugin", str(tmp_path / "plugin.zip")])
    assert p.returncode == 0, p.stderr
    ready = next(i for i, c in enumerate(calls) if "pod/wptest-a-reset-pod" in c["args"])
    db, content, copy, publish = calls[ready + 1:ready + 5]
    assert "-p /scratch/db" in db["args"][-1] and db["stdin"] == "fixture.sql"
    assert "-p /scratch/content" in content["args"][-1] and content["stdin"] == "content.tgz"
    assert copy["args"][0] == "cp" and copy["args"][-1] == "wptest-a-reset-pod:/scratch/plugin.zip.part"
    assert publish["args"][-3:] == ["mv", "/scratch/plugin.zip.part", "/scratch/plugin.zip"]


def test_failure_releases_lock(tmp_path):
    p, calls = run(tmp_path, ["wptest-b", "--db", SECRET_URL, "--content", SECRET_URL], job_state="failed")
    assert p.returncode != 0 and "stays at 0" in p.stderr
    assert (tmp_path / "state" / "lock.json").exists()
    assert lock_free(tmp_path)


def held_lock(tmp_path, owner="someone-else", uid="uid-theirs", state="held"):
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "lock.json").write_text(
        json.dumps({"metadata": {"name": "wptest-a-reset-lock", "uid": uid, "resourceVersion": "5"},
                    "data": {"owner": owner, "state": state}})
    )


def test_second_run_is_refused_and_touches_nothing(tmp_path):
    held_lock(tmp_path)
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL])
    assert p.returncode != 0
    assert "holds the lock" in p.stderr
    # No Secret written or deleted, no scale, no Job, and the other run's lock is still there.
    assert not any(c["args"][:1] in (["apply"], ["scale"]) for c in calls)
    assert not any(c["args"][:2] == ["delete", "secret"] for c in calls)
    assert not lock_free(tmp_path)
    assert json.loads((tmp_path / "state" / "lock.json").read_text())["data"]["owner"] == "someone-else"


def test_released_lock_is_taken_over_and_released_again(tmp_path):
    held_lock(tmp_path, state="released")
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL])
    assert p.returncode == 0, p.stderr
    assert lock_free(tmp_path)
    assert not any(c["args"][:2] == ["delete", "configmap"] for c in calls)


def test_lock_replaced_between_check_and_release_is_left_alone(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_SWAP_LOCK": "1"})
    lock = json.loads((tmp_path / "state" / "lock.json").read_text())
    # The other run's lock is untouched: still theirs and still held, though this run's release was refused.
    assert lock["metadata"]["uid"] == "uid-theirs"
    assert lock["data"] == {"owner": "other-run", "state": "held"}
    assert any(c["args"][:1] == ["replace"] for c in calls)
    assert not any(c["args"][:2] == ["delete", "configmap"] for c in calls)


def test_second_run_never_deletes_the_secret_it_did_not_make(tmp_path):
    held_lock(tmp_path)
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL])
    assert p.returncode != 0
    assert not any(c["args"][:1] == ["delete"] for c in calls)


def secret_create(call):
    return call["args"][:2] == ["create", "-f"] and '"kind": "Secret"' in call["stdin"]


def secret_deletes(calls):
    return [c for c in calls if c["args"][:1] == ["DELETE"] or c["args"][:2] == ["delete", "secret"]]


def test_secret_is_named_per_run_created_only_and_deleted_by_uid(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL])
    assert p.returncode == 0, p.stderr
    made = next(c for c in calls if secret_create(c))
    name = json.loads(made["stdin"])["metadata"]["name"]
    assert name.startswith("wptest-a-reset-") and name != "wptest-a-reset-fixture"
    assert "-o" in made["args"] and "json" in made["args"]
    (gone,) = secret_deletes(calls)
    assert gone["args"] == ["DELETE", f"/api/v1/namespaces/wp-public/secrets/{name}"]
    assert json.loads(gone["stdin"])["preconditions"] == {"uid": "uid-secret-mine"}
    assert not (tmp_path / "state" / "secret.json").exists()
    job = next(c for c in calls if c["args"][:2] == ["create", "-f"] and "kind: Job" in c["stdin"])
    assert f'name: "{name}"' in job["stdin"]


def test_secret_name_collision_leaves_the_existing_secret_untouched(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_SECRET_EXISTS": "1"})
    assert p.returncode != 0
    assert "could not create secret" in p.stderr
    assert secret_deletes(calls) == []
    assert json.loads((tmp_path / "state" / "secret.json").read_text())["data"] == "theirs"
    assert not any(c["args"][:1] == ["scale"] for c in calls)  # stopped before WordPress is touched
    assert lock_free(tmp_path)


def test_failed_secret_creation_deletes_nothing(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_SECRET_FAIL": "1"})
    assert p.returncode != 0
    assert secret_deletes(calls) == []
    assert lock_free(tmp_path)


def test_secret_replaced_before_cleanup_is_left_alone(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_SECRET_SWAP": "1"})
    assert p.returncode == 0, p.stderr
    (attempt,) = secret_deletes(calls)
    assert json.loads(attempt["stdin"])["preconditions"] == {"uid": "uid-secret-mine"}
    # The API refused (precondition on the UID), so the replacement is still there, with its data.
    assert json.loads((tmp_path / "state" / "secret.json").read_text())["data"] == "replacement"


def test_unfinished_job_without_pod_is_refused(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_OLD_JOB": "running"})
    assert p.returncode != 0
    assert "has not finished" in p.stderr
    assert not any(c["args"][:1] in (["apply"], ["scale"], ["delete"]) for c in calls)  # the old Job stays untouched
    assert lock_free(tmp_path)  # our own lock is released


def test_volume_must_belong_to_the_site(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"WP_PUBLIC_HTML_PVC": "wptest-b-html"})
    assert p.returncode != 0
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_CLAIM": "something-else"})
    assert p.returncode != 0
    assert "does not mount" in p.stderr
    assert not any(c["args"][:1] in (["apply"], ["scale"]) for c in calls)


def test_volume_override_is_only_the_sites_own_claim(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"WP_PUBLIC_HTML_PVC": "wptest-a-other"})
    assert p.returncode != 0 and calls == []


def test_namespace_site_and_image_are_pinned(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL, "--print-job"],
                   env={"WP_PUBLIC_NAMESPACE": "kube-system", "WP_PUBLIC_SITES": "other wptest-a"})
    assert p.returncode == 0, p.stderr
    assert "namespace: wp-public" in p.stdout
    assert calls == []
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL],
                   env={"WP_PUBLIC_NAMESPACE": "kube-system", "WP_PUBLIC_SITES": "other wptest-a"})
    assert p.returncode == 0, p.stderr
    assert any(c["args"][:2] == ["scale", "deployment"] for c in calls)
    (tmp_path / "other").mkdir()
    p, calls = run(tmp_path / "other", ["other", "--db", SECRET_URL, "--content", SECRET_URL], env={"WP_PUBLIC_SITES": "other"})
    assert p.returncode != 0 and calls == []
    p, calls = run(tmp_path / "other", ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"WP_PUBLIC_RESET_IMAGE": "evil/image:1"})
    assert p.returncode != 0 and calls == []


# --- the Job's in-pod guards, run for real from the template -------------------------------------------------

TEMPLATE = Path(__file__).resolve().parents[2] / "kubernetes/templates-wp-public/reset-job.yaml"


def snippet(name):
    out, on = [], False
    for line in TEMPLATE.read_text().splitlines():
        if f"wpr:{name} end" in line:
            break
        if on:
            out.append(line[14:])
        if f"wpr:{name} begin" in line:
            on = True
    assert out, name
    return "\n".join(out) + "\n"


PHP_IMAGE = "wordpress:cli-php8.3"  # the image of the Job; used for php when the host has none


def php_path(tmp_path):
    """PATH with a php: the host's, or a shim that runs the Job image's php through docker."""
    if shutil.which("php"):
        return os.environ["PATH"]
    if not shutil.which("docker"):
        pytest.skip("needs php or docker")
    shim = tmp_path / "phpbin" / "php"
    shim.parent.mkdir(exist_ok=True)
    shim.write_text(
        "#!/usr/bin/env python3\nimport os, shlex, sys\n"
        f"cmd = shlex.join(['docker', 'run', '--rm', '-i', '{PHP_IMAGE}', 'php'] + sys.argv[1:])\n"
        "os.execvp('sg', ['sg', 'docker', '-c', cmd]) if os.system('docker info >/dev/null 2>&1') else os.execvp('sh', ['sh', '-c', cmd])\n"
    )
    shim.chmod(0o755)
    return f"{shim.parent}:{os.environ['PATH']}"


def guard(tmp_path, dump, path=None):
    script = tmp_path / "guard.sh"
    script.write_text(snippet("sql-guard") + "sql_guard\n")
    env = {**os.environ, "PATH": path or php_path(tmp_path)}
    return subprocess.run(["/bin/sh", str(script)], input=dump, capture_output=True, text=True, cwd=tmp_path, env=env, timeout=120)


GOOD = """-- MySQL dump
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
DROP TABLE IF EXISTS `wp_posts`;
CREATE TABLE `wp_posts` (
  `ID` bigint NOT NULL,
  `post_content` longtext,
  PRIMARY KEY (`ID`)
) ENGINE=InnoDB;
LOCK TABLES `wp_posts` WRITE;
INSERT INTO `wp_posts` VALUES (1,'see use x; and db.table and DROP DATABASE wordpress');
UNLOCK TABLES;
/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`%`*/ /*!50003 TRIGGER t BEFORE INSERT ON `wp_posts` FOR EACH ROW SET NEW.ID = 1 */;
"""


def test_guard_passes_a_plain_dump_unchanged(tmp_path):
    p = guard(tmp_path, GOOD)
    assert p.returncode == 0, p.stderr
    assert p.stdout == GOOD


def test_guard_refuses_destructive_statements(tmp_path):
    bad = [
        "USE mysql;",
        "use `other`;",
        "/*!50001 USE mysql */;",
        "DROP DATABASE wordpress;",
        "drop schema if exists mysql;",
        "CREATE DATABASE /*!32312 IF NOT EXISTS*/ `other`;",
        "DROP TABLE IF EXISTS `mysql`.`user`;",
        "INSERT INTO `mysql`.`user` VALUES (1);",
        "INSERT INTO mysql.user VALUES (1);",
        "LOCK TABLES `other`.`wp_posts` WRITE;",
        "CREATE TABLE `other`.`t` (id int);",
        "ALTER TABLE other.t ADD x int;",
        "UPDATE mysql.user SET authentication_string='';",
        "DELETE FROM `mysql`.`user`;",
        "TRUNCATE TABLE `mysql`.`user`;",
        "  `x` int REFERENCES `other`.`t` (`id`),",
        "GRANT ALL ON *.* TO 'x'@'%';",
        "CREATE USER 'x'@'%';",
        "ALTER USER root@localhost IDENTIFIED BY 'x';",
        "SET PASSWORD FOR root@localhost = 'x';",
        "SET GLOBAL general_log = 1;",
        "\\! rm -rf /",
        "source /etc/passwd",
        "SHUTDOWN;",
        "LOAD DATA INFILE '/etc/passwd' INTO TABLE t;",
    ]
    for line in bad:
        p = guard(tmp_path, GOOD + line + "\n" + "SELECT 1;\n")
        assert p.returncode == 1, line
        assert "sql guard" in p.stderr, line
        assert "SELECT 1" not in p.stdout, line  # the stream stops at the bad line


def test_stage_check_refuses_unsafe_archives(tmp_path):
    script = tmp_path / "check.sh"
    script.write_text(snippet("stage-check") + 'stage_check "$1"\n')

    def check(build):
        d = tmp_path / f"s{len(list(tmp_path.glob('s*')))}"
        (d / "wp-content/plugins").mkdir(parents=True)
        (d / "wp-content/plugins/a.php").write_text("x")
        build(d)
        return subprocess.run(["sh", str(script), str(d)], capture_output=True, text=True)

    assert check(lambda d: None).returncode == 0
    assert check(lambda d: (d / "wp-content/link").symlink_to("/etc")).returncode != 0
    assert check(lambda d: (d / "wp-content/mu").symlink_to("../..")).returncode != 0
    assert check(lambda d: (d / "index.php").write_text("x")).returncode != 0
    assert check(lambda d: os.link(d / "wp-content/plugins/a.php", d / "wp-content/b.php")).returncode != 0
    assert check(lambda d: os.mkfifo(d / "wp-content/pipe")).returncode != 0
    assert check(lambda d: (d / "wp-content/.wpr-stage").mkdir()).returncode != 0
    assert check(lambda d: (d / "wp-content").rename(d / "other")).returncode != 0


def test_template_pins_namespace_and_checks_site_in_pod():
    t = TEMPLATE.read_text()
    assert "namespace: wp-public" in t
    assert "-uroot" not in t and "-u root" not in t
    assert "tar -xzf - -C \"$stage\" wp-content" in t
    for pin in ('"$POD_NS" = wp-public', "wptest-a | wptest-b", '"$PVC" = "$SITE-html"', '"$DB_HOST" = "$SITE-db"'):
        assert pin in t


def test_pod_pins_refuse_an_unrelated_claim_with_the_same_prefix(tmp_path):
    script = tmp_path / "pin.sh"
    script.write_text(snippet("target-pin"))
    ok = {"POD_NS": "wp-public", "SITE": "wptest-a", "PVC": "wptest-a-html", "DB_HOST": "wptest-a-db"}

    def pin(**over):
        return subprocess.run(["sh", str(script)], env={**os.environ, **ok, **over}, capture_output=True, text=True)

    assert pin().returncode == 0
    for over in (
        {"PVC": "wptest-a-other"},  # same prefix, not the site's claim
        {"PVC": "wptest-a-html-2"},
        {"PVC": "wptest-b-html"},
        {"SITE": "wptest-b"},  # claim and database of site a, but site b
        {"SITE": "other", "PVC": "other-html", "DB_HOST": "other-db"},
        {"POD_NS": "kube-system"},
        {"DB_HOST": "wptest-b-db"},
    ):
        assert pin(**over).returncode == 1, over


BYPASS = [
    "SELECT 1; USE mysql;",
    "SELECT 1;USE mysql;",
    "SELECT 1;\tUSE\tmysql;",
    "SELECT 1; use`mysql`;",
    "SELECT 1\n;\nUSE mysql;",
    "SELECT 1; /*!50001 USE mysql */;",
    "SELECT 1; /*!99999 USE mysql */;",
    "SELECT 1; /*M!100100 DROP DATABASE wordpress */;",
    "/*!50001 SELECT 1 */; /*!50001 USE mysql */",
    "SELECT 1 /* c */ ; USE mysql",
    "SELECT 'it\\'s'; USE mysql;",
    "SELECT 'a''b'; USE mysql;",
    "SELECT 1; -- note\nUSE mysql;",
    "SELECT 1; # note\nUSE mysql;",
    "SELECT 1; /* multi\nline */ USE mysql;",
    "DROP/**/DATABASE wordpress;",
    "DROP/*!50000 DATABASE*/ wordpress;",
    "SELECT 1; DROP DATABASE wordpress; SELECT 2;",
    "INSERT INTO t VALUES ('a;b'); INSERT INTO mysql.user VALUES (1);",
    'INSERT INTO "mysql"."user" VALUES (1);',
    "INSERT INTO `mysql`\n.\n`user` VALUES (1);",
    "SELECT 1; GRANT ALL ON *.* TO x;",
    "DELIMITER //\nSELECT 1//\nUSE mysql//\nDELIMITER ;",
    "DELIMITER ;;\nSELECT 1;;\nUSE mysql;;\nDELIMITER ;",
    "DELIMITER xx\nSELECT 1;",
    "SELECT 1; \\u mysql",
    "SET sql_mode='NO_BACKSLASH_ESCAPES'; SELECT 1;",
    "SELECT 1;\nUSE mysql",  # last statement without a terminator still runs at end of input
    "SELECT 1;\nuse mysql",
    "SELECT 1; /*!50001 USE mysql",  # unterminated versioned comment
    # A quote inside a comment or a quoted name must not pair with a later quote and hide a statement.
    "SELECT 1 /* ' */ ; USE mysql; /* ' */",
    "SELECT 'a' ; /* ' */ USE mysql ; /* ' */",
    "SELECT `a'` ; USE mysql; `b'`",
    "INSERT INTO t VALUES ('a'); -- it's\nUSE mysql;",
    "SELECT 'a';USE mysql; 'b'",
    "SELECT 'x; USE mysql",  # unterminated string
]


def test_guard_refuses_statements_hidden_after_other_text(tmp_path):
    for dump in BYPASS:
        p = guard(tmp_path, GOOD + dump + "\n")
        assert p.returncode == 1, dump
        assert "sql guard" in p.stderr, dump
        # Nothing of the refused statement reaches mysql.
        assert not re.search(r"(?i)\b(use|drop|grant)\b|mysql|\\u", p.stdout.replace(GOOD, "")), dump


def test_guard_passes_dumps_with_routines_and_odd_text(tmp_path):
    ok = GOOD + """INSERT INTO `wp_options` VALUES (1,'multi
line, use mysql
and db.table','it\\'s -- not a comment, nor this');
INSERT INTO `wp_options` VALUES (2,"use mysql, -- x");
/*!40000 ALTER TABLE `wp_options` DISABLE KEYS */;
-- USE mysql;
# DROP DATABASE x;
/* USE mysql; */
DELIMITER ;;
/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`%`*/ /*!50003 TRIGGER t2 BEFORE INSERT ON `wp_posts` FOR EACH ROW BEGIN
  SET NEW.ID = 1;
END */;;
DELIMITER ;
/*!50001 CREATE ALGORITHM=UNDEFINED DEFINER=`root`@`%` SQL SECURITY DEFINER VIEW `v` AS select `wp_posts`.`ID` AS `ID` from `wp_posts` where (`wp_posts`.`ID` = 'a;b') */;
INSERT INTO `wp_options` VALUES (3,'ends with a backslash\\\\');
"""
    p = guard(tmp_path, ok)
    assert p.returncode == 0, p.stderr
    assert p.stdout == ok


def test_guard_is_conservative_about_statement_words_inside_strings(tmp_path):
    # The guard does not track quotes: text after a ; that reads as a forbidden statement is refused, in a string too.
    for text in ["line; USE mysql;", "x; DROP DATABASE x;", "x; GRANT ALL ON a TO b"]:
        p = guard(tmp_path, GOOD + f"INSERT INTO `wp_options` VALUES (1,'{text}');\n")
        assert p.returncode == 1, text
        assert "sql guard" in p.stderr
        assert p.stdout == ""


def test_guard_streams_long_lines_and_blocks_unchanged(tmp_path):
    row = "INSERT INTO `wp_posts` VALUES " + ",".join(f"({i},'it\\\\'s a post; ok')" for i in range(60000)) + ";\n"
    assert len(row) > 1_500_000  # longer than a block
    dump = GOOD + row * 3
    p = guard(tmp_path, dump)
    assert p.returncode == 0, p.stderr
    assert p.stdout == dump


def test_guard_refuses_a_bad_statement_in_a_later_block_without_forwarding_it(tmp_path):
    row = "INSERT INTO `wp_posts` VALUES (1,'" + "x" * 1_000_000 + "');\n"
    for bad in ["USE mysql;\n", "SELECT 1; USE mysql;\n", "DELIMITER //\n"]:
        p = guard(tmp_path, GOOD + row * 4 + bad + row)
        assert p.returncode == 1, bad
        assert "USE mysql" not in p.stdout and "DELIMITER" not in p.stdout
        assert "sql guard" in p.stderr


def test_guard_fails_loudly_when_php_is_missing(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    p = guard(tmp_path, GOOD, path=str(empty))
    assert p.returncode != 0
    assert p.stdout == ""


def test_uid_delete_sends_the_precondition_in_the_body_with_the_real_kubectl(tmp_path):
    """The real kubectl proxy and curl, against a local HTTP server as the API: the DELETE body carries the UID."""
    import http.server
    import threading

    real = shutil.which("kubectl", path=":".join(p for p in os.environ["PATH"].split(":") if "shims" not in p)) or shutil.which("kubectl")
    if not real or not shutil.which("curl"):
        pytest.skip("kubectl and curl are needed")
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_DELETE(self):
            seen.append((self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()))
            self.send_response(409 if len(seen) == 2 else 200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *x):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    kc = tmp_path / "kubeconfig"
    kc.write_text(
        f"""apiVersion: v1
kind: Config
clusters: [{{name: c, cluster: {{server: "http://127.0.0.1:{srv.server_address[1]}"}}}}]
contexts: [{{name: x, context: {{cluster: c, user: u}}}}]
users: [{{name: u, user: {{}}}}]
current-context: x
"""
    )
    text = SCRIPT.read_text()
    fn = text[text.index("# uid-delete:begin") : text.index("# uid-delete:end")]
    prog = fn + 'uid_delete /api/v1/namespaces/wp-public/secrets/s "$1"; echo "rc=$?"\nuid_delete /api/v1/namespaces/wp-public/secrets/s "$1"; echo "rc=$?"\n'
    env = {**os.environ, "KUBECONFIG": str(kc), "PATH": f"{Path(real).parent}:{os.environ['PATH']}"}
    try:
        p = subprocess.run(["bash", "-c", prog.replace("\\n", "\n"), "x", "uid-1"], env=env, capture_output=True, text=True, timeout=60)
    finally:
        srv.shutdown()
    assert p.stdout.split() == ["rc=0", "rc=1"], p.stderr  # 200 is success, a 409 is a failure
    assert [path for path, _ in seen] == ["/api/v1/namespaces/wp-public/secrets/s"] * 2
    for _, body in seen:
        assert json.loads(body)["preconditions"] == {"uid": "uid-1"}


def test_secret_without_uid_in_the_response_is_never_deleted(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_SECRET_NOUID": "1"})
    assert p.returncode != 0
    assert "could not read the UID of secret/" in p.stderr
    assert secret_deletes(calls) == []
    assert json.loads((tmp_path / "state" / "secret.json").read_text())["data"] == "replacement"
    assert not any(c["args"][:1] == ["scale"] for c in calls)
    assert lock_free(tmp_path)


def real_kubectl():
    real = shutil.which("kubectl", path=":".join(p for p in os.environ["PATH"].split(":") if "shims" not in p)) or shutil.which("kubectl")
    if not real or not shutil.which("curl"):
        pytest.skip("kubectl and curl are needed")
    return real


def stalled_api(tmp_path):
    """A server that accepts connections and never answers; returns (server socket, accepted list, kubeconfig path)."""
    import socket
    import threading

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    accepted = []

    def loop():
        while True:
            try:
                accepted.append(srv.accept()[0])
            except OSError:
                return

    threading.Thread(target=loop, daemon=True).start()
    kc = tmp_path / "kubeconfig"
    kc.write_text(
        f"""apiVersion: v1
kind: Config
clusters: [{{name: c, cluster: {{server: "http://127.0.0.1:{srv.getsockname()[1]}"}}}}]
contexts: [{{name: x, context: {{cluster: c, user: u}}}}]
users: [{{name: u, user: {{}}}}]
current-context: x
"""
    )
    return srv, accepted, kc


def marked_processes(mark):
    found = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if f"WPR_TEST_MARK={mark}".encode() in (d / "environ").read_bytes():
                    if "Z" not in (d / "stat").read_text().rsplit(")", 1)[1].split()[0]:
                        found.append((d.name, (d / "cmdline").read_bytes()))
            except OSError:
                pass
    return found


def stalled_env(tmp_path, kc, mark, max_time):
    return {"FAKE_REAL_KUBECTL": real_kubectl(), "KUBECONFIG": str(kc), "WPR_TEST_MARK": mark, "WPR_CURL_MAX_TIME": str(max_time)}


def test_stalled_api_server_is_bounded_and_leaves_no_proxy(tmp_path):
    import time
    import uuid

    srv, accepted, kc = stalled_api(tmp_path)
    mark = uuid.uuid4().hex
    t0 = time.time()
    try:
        p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env=stalled_env(tmp_path, kc, mark, 2))
    finally:
        srv.close()
    assert p.returncode == 0, p.stderr
    assert accepted, "the proxy never reached the API"
    assert time.time() - t0 < 30
    assert marked_processes(mark) == []
    assert lock_free(tmp_path)


@pytest.mark.parametrize("sig", ["TERM", "INT"])
def test_interrupt_during_delete_leaves_no_proxy_and_releases_the_lock(tmp_path, sig):
    import signal
    import time
    import uuid

    srv, accepted, kc = stalled_api(tmp_path)
    mark = uuid.uuid4().hex
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "kubectl").write_text(FAKE_KUBECTL)
    (bindir / "kubectl").chmod(0o755)
    (tmp_path / "state").mkdir(exist_ok=True)
    e = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_LOG": str(tmp_path / "log"), "FAKE_JOB_STATE": "ok",
         "FAKE_STATE": str(tmp_path / "state"), "WP_PUBLIC_HOSTS": HOSTS, **stalled_env(tmp_path, kc, mark, 60)}
    # A shell started with SIGINT ignored would ignore it for the script too: start it in its own session.
    proc = subprocess.Popen([str(SCRIPT), "wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env=e,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        deadline = time.time() + 30
        while not accepted and time.time() < deadline:
            time.sleep(0.1)
        assert accepted, "the delete never reached the stalled API"
        assert marked_processes(mark), "expected a running proxy"
        t0 = time.time()
        proc.send_signal(getattr(signal, "SIG" + sig))
        proc.wait(timeout=20)
        assert time.time() - t0 < 15  # well under the 60 s curl limit
    finally:
        if proc.poll() is None:
            proc.kill()
        srv.close()
    assert marked_processes(mark) == []
    assert lock_free(tmp_path)
