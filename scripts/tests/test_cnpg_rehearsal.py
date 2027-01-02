"""Stub tests for the Turvis CNPG rollback: the rehearsal's safety rails and the runbook's stop checks.

The rehearsal itself (scripts/cnpg-rollback-rehearsal.sh, in kind) proves the happy path and the failed recovery.
These run without a cluster, against fake_kube.py as kubectl, flux, helm and kind:

- the rehearsal pins every cluster client to the kind kubeconfig, past a mise shim that points at the live one, and
  stops before its first change on any other context; it never deletes a kind cluster it did not create;
- run_script fails on a block's non-zero exit or timeout (start-turvis with every kubectl failing);
- the runbook's blocks stop on a failed read (pods, connections, archive_status), a backup history file in the WAL
  listing, stale evidence from an earlier backup attempt, a Cluster that is not gone, an unlabelled public route to
  Keycloak, remediation retries, and keep first_bad across shells.
"""

import json
import os
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "cnpg-rollback-rehearsal.sh"
LIB = ROOT / "scripts" / "lib" / "cnpg-rehearsal.sh"
RUNBOOK = ROOT / "docs" / "runbooks" / "turvis-cnpg-rollback.md"
FAKE = pathlib.Path(__file__).resolve().parent / "fake_kube.py"
NS = "self-hosted"


def block(name, path=RUNBOOK):
    """The body of the fence "```sh rehearse=NAME", as the rehearsal's awk extracts it."""
    out, pad = None, 0
    for line in path.read_text().splitlines():
        words = line.split()
        if out is None:
            if words[:2] == ["```sh", f"rehearse={name}"]:
                out, pad = [], len(line) - len(line.lstrip(" "))
        elif words[:1] == ["```"]:
            return "\n".join(out) + "\n"
        else:
            out.append(line[pad:])
    raise AssertionError(f"no block rehearse={name}")


def fakebin(tmp_path, tools=("kubectl", "flux", "helm"), name="fakebin"):
    d = tmp_path / name
    d.mkdir(exist_ok=True)
    for t in tools:
        (d / t).symlink_to(FAKE)
    return d


def noop_sleep(d):
    (d / "sleep").write_text("#!/bin/sh\nexit 0\n")
    (d / "sleep").chmod(0o755)


class Shell:
    """The operator's shell for runbook blocks: HOME, the state file and the fake cluster clients."""

    def __init__(self, tmp_path):
        if not shutil.which("jq"):
            pytest.skip("jq is not installed")
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.bin = fakebin(tmp_path)
        noop_sleep(self.bin)
        self.log = tmp_path / "calls.jsonl"
        self.log.touch()
        self.state = self.home / "turvis-rollback" / "state.env"

    def write_state(self, text):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(text)

    def run(self, name, rules, overrides=""):
        script = f"{block('vars')}\n{overrides}\n{block(name)}"
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", HOME=str(self.home),
                   FAKE_RULES=json.dumps(rules), FAKE_LOG=str(self.log))
        env.pop("KUBECONFIG", None)
        r = subprocess.run(["bash", "-c", script], cwd=self.tmp, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=120)
        return r.stdout + r.stderr

    def calls(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def called(self, pattern):
        import re
        return [c for c in self.calls() if "args" in c and re.search(pattern, " ".join(c["args"]))]


def stops(out):
    return [x for x in out.splitlines() if x.startswith("!!")]


def rule(match, out="", rc=0, tool="kubectl"):
    return {"tool": tool, "match": match, "out": out, "rc": rc}


PRIMARY = rule(r"get clusters\.postgresql\.cnpg\.io postgres-turvis -o jsonpath=\{\.status\.currentPrimary\}", "postgres-turvis-1")
BACKUP_DONE = {"spec": {"cluster": {"name": "postgres-turvis"}}, "status": {"phase": "completed", "backupId": "20270101T000000"}}
FULL_STATE = "orig_tli=1\nbackup=b-new\nbackup_id=20270101T000000\nwal_ok=b-new\naccess_ok=b-new\n"


# --- Step 3: scale-down -------------------------------------------------------------------------------------------

def test_scale_down_failed_reads_are_not_no_connections(tmp_path):
    sh = Shell(tmp_path)
    out = sh.run("scale-down", [rule(r"^-n self-hosted scale "), PRIMARY])  # pod list and psql fail
    assert "no client connections" not in out
    assert any("could not be listed" in x for x in stops(out))
    assert any("could not be read" in x for x in stops(out))


def test_scale_down_clean(tmp_path):
    sh = Shell(tmp_path)
    out = sh.run("scale-down", [rule(r"scale "), rule(r"wait "), rule(r"get pods "), PRIMARY, rule(r"exec .* psql")])
    assert stops(out) == [] and "no pods and no client connections" in out


# --- Step 6: fresh backup, WAL, delete ----------------------------------------------------------------------------

WAL_SEG = "000000010000000000000003"
STORE = {"spec": {"configuration": {"destinationPath": "s3://turvis-postgres/", "endpointURL": "http://s3",
                                    "wal": {"compression": "bzip2"},
                                    "s3Credentials": {"accessKeyId": {"name": "k", "key": "a"},
                                                      "secretAccessKey": {"name": "k", "key": "s"}}}}}


def wal_rules(listing, archive_status_rc=0, pod_phase="Succeeded"):
    return [
        rule(r"get backups\.postgresql\.cnpg\.io b-new -o jsonpath", "completed"),
        PRIMARY,
        rule(r"exec .*pg_switch_wal", WAL_SEG + "\n"),
        rule(r"exec .* ls -1 .*archive_status", "" if archive_status_rc == 0 else "", archive_status_rc),
        rule(r"get objectstores\.barmancloud\.cnpg\.io postgres-turvis -o json", json.dumps(STORE)),
        rule(r"get clusters\.postgresql\.cnpg\.io postgres-turvis -o jsonpath=\{\.spec\.plugins", "postgres-turvis"),
        rule(r"create -o jsonpath=\{\.metadata\.name\} -f -", "wal-check-abc"),
        rule(r"get pod wal-check-abc", pod_phase),
        rule(r"logs wal-check-abc", listing),
        rule(r"delete pod wal-check-abc"),
    ]


def test_wal_failed_archive_status_read_is_a_stop(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state("backup=b-new\n")
    out = sh.run("wal", wal_rules(WAL_SEG + ".bz2\n", archive_status_rc=1))
    assert any("still waiting" in x for x in stops(out)) and any("not in the archive" in x for x in stops(out))
    assert "wal_ok=b-new" not in sh.state.read_text()


def test_wal_backup_history_file_is_not_the_segment(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state("backup=b-new\n")
    out = sh.run("wal", wal_rules(WAL_SEG + ".00000028.backup\n"))
    assert any("not in the archive" in x for x in stops(out))
    assert "wal_ok=b-new" not in sh.state.read_text()


def test_wal_failed_list_pod_is_a_stop(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state("backup=b-new\n")
    out = sh.run("wal", wal_rules(WAL_SEG + ".bz2\n", pod_phase="Failed"))
    assert any("list pod: Failed" in x for x in stops(out))


def test_wal_exact_segment_passes_and_binds_to_the_backup(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state("backup=b-new\n")
    out = sh.run("wal", wal_rules(WAL_SEG + ".00000028.backup\n" + WAL_SEG + ".bz2\n"))
    assert stops(out) == [] and f"segment {WAL_SEG}.bz2 is in the archive" in out
    assert sh.state.read_text().splitlines()[-1] == "wal_ok=b-new"


def test_failed_fresh_backup_voids_the_earlier_attempt(tmp_path):
    sh = Shell(tmp_path)
    # A first attempt that passed every check (old format too: wal_ok=yes), then a new attempt whose backup fails.
    sh.write_state("orig_tli=1\nbackup=b-old\nbackup_id=20261231T000000\nwal_ok=b-old\nwal_ok=yes\naccess_ok=b-old\n")
    out = sh.run("fresh-backup", [
        rule(r"conditions\[\?\(@\.type==\"Ready\"\)\]\.status", "True"),
        rule(r"jsonpath=\{\.status\.timelineID\}", "2"),
        rule(r"create -o jsonpath=\{\.metadata\.name\} -f -", "b-new"),
        rule(r"get backups\.postgresql\.cnpg\.io b-new -o jsonpath=\{\.status\.phase\}", "failed"),
    ])
    assert any("is 'failed'" in x for x in stops(out))
    old = {"spec": {"cluster": {"name": "postgres-turvis"}}, "status": {"phase": "completed", "backupId": "20261231T000000"}}
    out = sh.run("delete", [rule(r"get backups\.postgresql\.cnpg\.io b-old -o jsonpath=\{\.status\.phase\}", "completed"),
                            rule(r"get backups\.postgresql\.cnpg\.io \S+ -o json$", json.dumps(old)), rule(r"delete ")])
    assert any("nothing deleted" in x for x in stops(out))
    assert sh.called(r"^-n self-hosted delete ") == []


def test_fresh_backup_refuses_without_a_ready_cluster(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state(FULL_STATE)
    out = sh.run("fresh-backup", [rule(r"jsonpath=\{\.status\.conditions", "", 1), rule(r"timelineID", "", 1)])
    assert any("not Ready" in x for x in stops(out))
    assert sh.state.read_text() == FULL_STATE  # what section 7 needs stays


def delete_rules(cluster_delete_rc=0, still_there=""):
    return [
        rule(r"get backups\.postgresql\.cnpg\.io b-new -o json", json.dumps(BACKUP_DONE)),
        rule(r"delete clusters\.postgresql\.cnpg\.io postgres-turvis", "", cluster_delete_rc),
        rule(r"wait --for=delete"),
        rule(r"get clusters\.postgresql\.cnpg\.io postgres-turvis --ignore-not-found -o name", still_there),
        rule(r"delete pvc "),
        rule(r"get pvc "),
        rule(r"get job "),
    ]


@pytest.mark.parametrize("name", ["delete", "failed-delete"])
@pytest.mark.parametrize("cluster_delete_rc,still_there", [(1, ""), (0, "cluster.postgresql.cnpg.io/postgres-turvis")])
def test_pvcs_stay_while_the_cluster_is_not_gone(tmp_path, name, cluster_delete_rc, still_there):
    sh = Shell(tmp_path)
    sh.write_state(FULL_STATE)
    out = sh.run(name, delete_rules(cluster_delete_rc, still_there))
    assert any("not confirmed gone" in x for x in stops(out))
    assert sh.called(r"delete pvc") == []


def test_delete_goes_through_with_current_evidence(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state(FULL_STATE)
    out = sh.run("delete", delete_rules())
    assert stops(out) == [] and len(sh.called(r"delete pvc -l cnpg.io/cluster=postgres-turvis")) == 1


def test_delete_needs_the_access_export_of_this_backup(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state(FULL_STATE + "access_ok=\n")
    out = sh.run("delete", delete_rules())
    assert any("nothing deleted" in x for x in stops(out)) and sh.called(r"delete ") == []


# --- Step 1: first_bad across shells ------------------------------------------------------------------------------

def test_first_bad_is_saved_with_the_target(tmp_path):
    sh = Shell(tmp_path)
    out = sh.run("target", [PRIMARY, rule(r"exec postgres-turvis-1 .*LIMIT 5", "0005 x\n"),
                            rule(r"exec -i postgres-turvis-1", "2027-01-01T10:00:00Z\n")],
                 overrides="first_bad=0004_one_way.sql")
    assert stops(out) == [] and "target=2027-01-01T10:00:00Z" in out
    # A new terminal: the vars block alone must bring back both.
    script = block("vars") + 'echo "first_bad=$first_bad target=$target"\n'
    env = dict(os.environ, HOME=str(sh.home))
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert "first_bad=0004_one_way.sql target=2027-01-01T10:00:00Z" in r.stdout


# --- Step 9: resume-keycloak and access-check -----------------------------------------------------------------------

def hr(retries=0):
    return {"spec": {"upgrade": {"remediation": {"retries": retries}},
                     "values": {"route": {"app": {"enabled": False}},
                                "controllers": {"turvis-keycloak": {"replicas": 0}}}}}


def route(name, gateway, labels=None, backend="turvis-keycloak"):
    return {"metadata": {"name": name, "namespace": NS, "labels": labels or {}},
            "spec": {"parentRefs": [{"name": gateway, "namespace": "kube-system"}],
                     "rules": [{"backendRefs": [{"name": backend, "port": 8080}]}]}}


def keycloak_rules(routes, retries=0):
    labelled = [r for r in routes if r["metadata"]["labels"]]
    return [
        rule(r"resume ", tool="flux"), rule(r"reconcile ", tool="flux"),
        rule(r"get helmreleases\.helm\.toolkit\.fluxcd\.io turvis-keycloak -o json", json.dumps(hr(retries))),
        rule(r"get httproutes\.gateway\.networking\.k8s\.io .*-l ", json.dumps({"items": labelled})),
        rule(r"get httproutes\.gateway\.networking\.k8s\.io", json.dumps({"items": routes})),
        rule(r"scale deploy turvis-keycloak"), rule(r"rollout status"),
        rule(r"get deploy turvis-keycloak -o jsonpath", "0"),
    ]


ADMIN = route("turvis-keycloak-admin", "internal", {"helm.toolkit.fluxcd.io/name": "turvis-keycloak"})


def test_resume_keycloak_finds_an_unlabelled_public_route(tmp_path):
    sh = Shell(tmp_path)
    out = sh.run("resume-keycloak", keycloak_rules([ADMIN, route("keycloak-by-hand", "external"),
                                                    route("other-app", "external", backend="other")]))
    assert "!! a route to Keycloak on a public gateway: self-hosted/keycloak-by-hand" in out
    assert "other-app" not in out
    assert sh.called(r"scale deploy turvis-keycloak") == []


def test_resume_keycloak_refuses_remediation_retries(tmp_path):
    sh = Shell(tmp_path)
    out = sh.run("resume-keycloak", keycloak_rules([ADMIN], retries=1))
    assert any("left suspended" in x for x in stops(out))
    assert sh.called(r"resume helmrelease") == [] and sh.called(r"scale deploy") == []


def test_resume_keycloak_starts_with_only_the_admin_route(tmp_path):
    sh = Shell(tmp_path)
    out = sh.run("resume-keycloak", keycloak_rules([ADMIN]))
    assert stops(out) == [] and len(sh.called(r"scale deploy turvis-keycloak --replicas=1")) == 1


def test_access_check_names_access_that_came_back(tmp_path):
    sh = Shell(tmp_path)
    work = sh.home / "turvis-rollback"
    work.mkdir(parents=True)
    (work / "access.sql").write_text("-- the export query\n")
    (work / "access-b.txt").write_text("\n".join([
        "time 2000", "user a true user-a", "user b false user-b", "user n true user-new",
        "cred c2 a 1500 password", "client w true hash2 turvis-web"]) + "\n")
    sh.write_state(f"backup=b\naccess_file={work / 'access-b.txt'}\n")
    restored = "\n".join([
        "time 900", "user a true user-a", "user b true user-b", "user x true user-deleted-later",
        "cred c1 a 100 password", "cred c3 a 3000 password", "role a role-admin", "client w true hash1 turvis-web"]) + "\n"
    out = sh.run("access-check", [PRIMARY, rule(r"exec -i postgres-turvis-1 .* psql -d keycloak", restored)])
    bad = stops(out)
    assert any("user user-b (b) was disabled" in x for x in bad)
    assert any("user user-deleted-later (x) was deleted" in x for x in bad)
    assert any("credential c1 " in x for x in bad) and not any("c3" in x for x in bad)  # c3: made after the export
    assert any("role role-admin of user a" in x for x in bad)
    assert any("client turvis-web (w)" in x for x in bad)
    assert "!! 5 access record(s)" in out
    assert "lost: user user-new (n)" in out and "lost: credential c2 of user a" in out


def test_access_check_read_failure_keeps_sign_in_closed(tmp_path):
    sh = Shell(tmp_path)
    sh.write_state("backup=b\naccess_file=/nonexistent\n")
    out = sh.run("access-check", [PRIMARY])
    assert any("could not be read" in x for x in stops(out))


# --- The rehearsal: run_script, kind ownership, the pinned kubeconfig -----------------------------------------------

def lib_shell(tmp_path, body, env_extra=None):
    """Source the rehearsal lib with its caller variables and run BODY."""
    logs = tmp_path / "logs"
    for d in (logs, tmp_path / "src", tmp_path / "home"):
        d.mkdir(exist_ok=True)
    script = (f"set -Eeuo pipefail\nlogs={logs} src={tmp_path / 'src'} home={tmp_path / 'home'} runbook={RUNBOOK}\n"
              f". {LIB}\ntrap 'die \"line $LINENO\"' ERR\n{body}\necho REACHED-END\n")
    env = dict(os.environ, **(env_extra or {}))
    env.pop("GITHUB_ACTIONS", None)
    return subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=120)


def test_run_script_fails_on_a_non_zero_exit(tmp_path):
    r = lib_shell(tmp_path, "run_script bad '' 'echo fine; exit 3'")
    assert r.returncode == 1 and "block bad exited 3, expected 0" in r.stderr and "REACHED-END" not in r.stdout


def test_run_script_fails_on_a_timeout(tmp_path):
    r = lib_shell(tmp_path, "BLOCK_TIMEOUT=1 run_script slow '' 'sleep 5'")
    assert r.returncode == 1 and "block slow timed out" in r.stderr


def test_run_script_interactive_status_counts(tmp_path):
    r = lib_shell(tmp_path, "INTERACTIVE=1 run_script last-fails '' 'echo one\nfalse'")
    assert r.returncode == 1 and "exited 1" in r.stderr


def test_run_script_passes_and_honours_expect_rc(tmp_path):
    r = lib_shell(tmp_path, "run_script ok '' 'echo fine'\nEXPECT_RC=2 run_script two '' 'exit 2'")
    assert r.returncode == 0 and "REACHED-END" in r.stdout, r.stderr


def test_start_turvis_with_failing_kubectl_fails_the_rehearsal(tmp_path):
    d = fakebin(tmp_path)  # no rules: every kubectl call fails
    log = tmp_path / "calls.jsonl"
    r = lib_shell(tmp_path, "run start-turvis", {"PATH": f"{d}:{os.environ['PATH']}", "FAKE_LOG": str(log)})
    assert r.returncode == 1 and "block start-turvis exited 1" in r.stderr


def preflight(tmp_path, existing="", context=None, only_shims=False, kind_name="cnpg-test"):
    """Run the rehearsal to its preflight with fakes: a mise shim dir that forces KUBECONFIG to the live file."""
    real = fakebin(tmp_path, ("kubectl", "flux", "helm", "kind"), "realbin")
    for t, body in (("yq", 'echo "v1.0.0"'), ("openssl", 'echo 00')):
        (real / t).write_text(f"#!/bin/sh\n{body}\n")
        (real / t).chmod(0o755)
    live = tmp_path / "live-kubeconfig"
    live.write_text("current-context: live\n")
    shims = tmp_path / "mise" / "shims"
    shims.mkdir(parents=True)
    for t in ("kubectl", "flux", "helm"):
        (shims / t).write_text(f"#!/bin/sh\nKUBECONFIG={live} exec {real / t} \"$@\"\n")
        (shims / t).chmod(0o755)
    log = tmp_path / "calls.jsonl"
    log.touch()
    # The host's PATH without any real cluster client (a CI runner has kubectl and helm in /usr/local/bin): every
    # other command, linked into one folder.
    system = tmp_path / "systembin"
    system.mkdir()
    for d in os.environ["PATH"].split(":"):
        if not os.path.isdir(d):
            continue
        for t in os.listdir(d):
            f = pathlib.Path(d) / t
            if t in ("kubectl", "flux", "helm", "kind", "yq", "openssl") or (system / t).exists():
                continue
            if f.is_file() and os.access(f, os.X_OK):
                (system / t).symlink_to(f)
    path = f"{shims}:{real}:{system}"
    if only_shims:  # kind, yq and openssl still come from realbin, the clients only through the shims
        other = tmp_path / "otherbin"
        other.mkdir()
        for t in ("kind", "yq", "openssl"):
            (other / t).symlink_to(real / t)
        path = f"{shims}:{other}:{system}"
    rules = [
        rule(r"config current-context", (context or f"kind-{kind_name}") + "\n"),
        rule(r"config view --minify", "https://127.0.0.1:40000"),
        rule(rf"get node {kind_name}-control-plane", f"node/{kind_name}-control-plane"),
    ]
    env = dict(os.environ, PATH=path, KUBECONFIG=str(live), KIND_NAME=kind_name, PREFLIGHT_ONLY="1",
               REHEARSAL_LOGS=str(tmp_path / "logs"), FAKE_LOG=str(log), FAKE_RULES=json.dumps(rules),
               FAKE_KIND_EXISTING=existing, TMPDIR=str(tmp_path))
    env.pop("GITHUB_ACTIONS", None)
    if context:
        env["FAKE_KIND_CONTEXT"] = context
    # The script sends its stderr to its log and stdout: read r.stdout for its messages.
    r = subprocess.run(["bash", str(SCRIPT)], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=120)
    calls = [json.loads(x) for x in log.read_text().splitlines()]
    return r, calls


def kind_config(calls):
    created = [c for c in calls if c.get("tool") == "kind" and c["args"][:2] == ["create", "cluster"]]
    return created[0]["args"][created[0]["args"].index("--kubeconfig") + 1] if created else None


@pytest.mark.parametrize("only_shims", [False, True])
def test_preflight_pins_clients_past_a_mise_shim(tmp_path, only_shims):
    r, calls = preflight(tmp_path, only_shims=only_shims)
    assert r.returncode == 0 and "preflight ok" in r.stdout, r.stdout + r.stderr
    cfg = kind_config(calls)  # every cluster client call must carry the kubeconfig kind created
    clients = [c for c in calls if c.get("tool") in ("kubectl", "flux", "helm")]
    assert clients and all(c["kubeconfig"] == cfg for c in clients), clients
    assert not any(str(tmp_path / "live-kubeconfig") == c.get("kubeconfig") for c in clients)
    assert [c["args"][:2] for c in calls if c.get("tool") == "kind"][-1] == ["delete", "cluster"]  # its own


def test_preflight_stops_on_another_context(tmp_path):
    r, calls = preflight(tmp_path, context="live")
    assert r.returncode == 1 and "not kind-cnpg-test: refusing to change anything" in r.stdout + r.stderr
    assert not [c for c in calls if c.get("tool") == "kubectl" and c["args"][:1] != ["--kubeconfig"]]
    assert not [c for c in calls if "apply" in c.get("args", [])]


def test_existing_kind_cluster_is_neither_used_nor_deleted(tmp_path):
    r, calls = preflight(tmp_path, existing="other\ncnpg-test")
    assert r.returncode == 1 and "already exists" in r.stdout + r.stderr
    kind_calls = [c["args"][:2] for c in calls if c.get("tool") == "kind"]
    assert ["create", "cluster"] not in kind_calls and ["delete", "cluster"] not in kind_calls


# --- The initial fixture: initdb whatever the PR under test carries -------------------------------------------------

def test_initial_ks_starts_from_initdb_on_a_pr2_tree(tmp_path):
    if not shutil.which("yq"):
        pytest.skip("yq is not installed")
    ks = ROOT / "kubernetes" / "apps" / "self-hosted" / "turvis" / "ks.yaml"
    pr2 = tmp_path / "ks.pr2.yaml"
    # PR 2 as the runbook describes it: the restore component, the recovery patch instead of initdb.
    subprocess.run(["yq", '(select(.metadata.name == "postgres-turvis") | .spec.components) = ["../../../../components/cnpg/restore"]'
                    ' | (select(.metadata.name == "postgres-turvis") | .spec.patches[] | select(.patch | test("initdb:")) | .patch)'
                    ' = "spec:\\n  bootstrap:\\n    recovery:\\n      database: turvis\\n"', str(ks)],
                   check=True, stdout=pr2.open("w"))
    for src in (ks, pr2):
        out = tmp_path / f"out.{src.name}"
        r = lib_shell(tmp_path, f"initial_ks {src} {out}")
        assert r.returncode == 0, r.stdout + r.stderr
        got = subprocess.run(["yq", 'select(.metadata.name == "postgres-turvis") | [(.spec.components | join(",")),'
                              ' ([.spec.patches[].patch | select(test("initdb:"))] | length),'
                              ' ([.spec.patches[].patch | select(test("recovery:"))] | length)] | join(" ")', str(out)],
                             check=True, capture_output=True, text=True).stdout.split()
        assert got == ["../../../../components/cnpg/backup", "1", "0"], (src.name, got)
