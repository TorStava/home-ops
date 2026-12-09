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
state = os.environ["FAKE_STATE"]
lockfile = os.path.join(state, "lock.json")
fail = os.environ.get("FAKE_JOB_STATE", "ok")
if verb == "create" and a[:2] == ["create", "-f"] and '"ConfigMap"' in stdin:
    if os.path.exists(lockfile):
        sys.stderr.write("AlreadyExists\n")
        sys.exit(1)
    obj = json.loads(stdin)
    obj["metadata"]["uid"] = "uid-mine"
    open(lockfile, "w").write(json.dumps(obj))
    print(json.dumps(obj))
elif verb == "get" and a[1] == "configmap":
    if not os.path.exists(lockfile):
        sys.exit(1)
    print(open(lockfile).read())
elif verb == "delete" and a[1] == "configmap":
    if os.path.exists(lockfile):
        os.remove(lockfile)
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
    # The URL is only in the Secret that is applied on stdin; every argument list is free of it.
    assert all("SUPERSECRET" not in " ".join(c["args"]) for c in calls)
    assert any("SUPERSECRET" in c["stdin"] for c in calls if c["args"][:1] == ["apply"])
    assert not any("SUPERSECRET" in c["stdin"] for c in calls if c["args"][:1] == ["create"])
    # Nothing outside wptest-a is touched, and the Secret is removed at the end.
    assert not any("wptest-b" in " ".join(c["args"]) for c in calls)
    assert any(c["args"][:2] == ["delete", "secret"] for c in calls)
    # The lock is taken before the Secret, the scale and the Job, and released at the end.
    first = next(i for i, c in enumerate(calls) if c["args"][:2] == ["create", "-f"])
    assert '"ConfigMap"' in calls[first]["stdin"]
    assert first < down
    assert first < next(i for i, c in enumerate(calls) if c["args"][:1] == ["apply"])
    assert not (tmp_path / "state" / "lock.json").exists()


def test_failure_leaves_site_scaled_down(tmp_path):
    p, calls = run(tmp_path, ["wptest-b", "--db", SECRET_URL, "--content", SECRET_URL], job_state="failed")
    assert p.returncode != 0
    assert "stays at 0" in p.stderr
    assert not any("--replicas=1" in c["args"] for c in calls)
    assert any(c["args"][:2] == ["delete", "secret"] for c in calls)


def test_failure_releases_lock(tmp_path):
    run(tmp_path, ["wptest-b", "--db", SECRET_URL, "--content", SECRET_URL], job_state="failed")
    assert not (tmp_path / "state" / "lock.json").exists()


def held_lock(tmp_path, owner="someone-else", uid="uid-theirs"):
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "lock.json").write_text(
        json.dumps({"metadata": {"name": "wptest-a-reset-lock", "uid": uid}, "data": {"owner": owner}})
    )


def test_second_run_is_refused_and_touches_nothing(tmp_path):
    held_lock(tmp_path)
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL])
    assert p.returncode != 0
    assert "holds the lock" in p.stderr
    # No Secret written or deleted, no scale, no Job, and the other run's lock is still there.
    assert not any(c["args"][:1] in (["apply"], ["scale"]) for c in calls)
    assert not any(c["args"][:2] == ["delete", "secret"] for c in calls)
    assert (tmp_path / "state" / "lock.json").exists()


def test_unfinished_job_without_pod_is_refused(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_OLD_JOB": "running"})
    assert p.returncode != 0
    assert "has not finished" in p.stderr
    assert not any(c["args"][:1] in (["apply"], ["scale"]) for c in calls)
    assert not (tmp_path / "state" / "lock.json").exists()  # our own lock is released


def test_volume_must_belong_to_the_site(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"WP_PUBLIC_HTML_PVC": "wptest-b-html"})
    assert p.returncode != 0
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"FAKE_CLAIM": "something-else"})
    assert p.returncode != 0
    assert "does not mount" in p.stderr
    assert not any(c["args"][:1] in (["apply"], ["scale"]) for c in calls)


def test_namespace_site_and_image_are_pinned(tmp_path):
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL, "--print-job"],
                   env={"WP_PUBLIC_NAMESPACE": "kube-system", "WP_PUBLIC_SITES": "other wptest-a"})
    assert "namespace: wp-public" in p.stdout
    p, calls = run(tmp_path, ["other", "--db", SECRET_URL, "--content", SECRET_URL], env={"WP_PUBLIC_SITES": "other"})
    assert p.returncode != 0 and calls == []
    p, calls = run(tmp_path, ["wptest-a", "--db", SECRET_URL, "--content", SECRET_URL], env={"WP_PUBLIC_RESET_IMAGE": "evil/image:1"})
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


def guard(tmp_path, dump):
    script = tmp_path / "guard.sh"
    script.write_text(snippet("sql-guard") + "sql_guard\n")
    return subprocess.run(["sh", str(script)], input=dump, capture_output=True, text=True, cwd=tmp_path)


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
    for pin in ('"$POD_NS" = wp-public', "wptest-a | wptest-b", '"$SITE"-?*', '"$DB_HOST" = "$SITE-db"'):
        assert pin in t
