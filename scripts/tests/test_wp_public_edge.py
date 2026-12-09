"""Exercise scripts/wp-public-edge against a fake curl (no network). Hostnames are example.com."""

import json
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "wp-public-edge"
HOSTS = "wptest-a.example.com wptest-b.example.com"

FAKE_CURL = r'''#!/usr/bin/env python3
import json, os, sys
cfg = json.load(open(os.environ["FAKE_CFG"]))
st_path = os.environ["FAKE_CFG"] + ".state"
st = json.load(open(st_path)) if os.path.exists(st_path) else {}
a = sys.argv[1:]
method, out, hdr, wfmt, data, url = "GET", None, None, None, None, ""
i = 0
while i < len(a):
    x = a[i]
    if x in ("-X",): method = a[i + 1]; i += 1
    elif x == "-o": out = a[i + 1]; i += 1
    elif x == "-D": hdr = a[i + 1]; i += 1
    elif x == "-w": wfmt = a[i + 1]; i += 1
    elif x == "--data": data = a[i + 1]; i += 1
    elif x in ("-H", "--max-time"): i += 1
    elif x.startswith("https://"): url = x
    i += 1
if data and method == "GET": method = "POST"
if "api.cloudflare.com" in url:
    key = method + " " + url.split("/zones/")[1].split("/", 1)[1]
    if method == "PUT":
        open(cfg["put_log"], "a").write(json.dumps(json.loads(data)) + "\n")
else:
    key = method + " /" + url.split("/", 3)[3]
seq = cfg["routes"].get(key)
if seq is None: seq = cfg["routes"].get("default", [[404, ""]])
skey = key + "@" + url.split("/")[2]
n = st.get(skey, 0); st[skey] = n + 1
json.dump(st, open(st_path, "w"))
code, body = seq[min(n, len(seq) - 1)][:2]
cf = cfg.get("cf", True) and "api.cloudflare.com" not in url
if hdr: open(hdr, "w").write("HTTP/2 %d\r\n%s" % (code, "cf-ray: abc\r\n" if cf else ""))
if out and out != "/dev/null": open(out, "w").write(body)
elif not out: sys.stdout.write(body)
if wfmt: sys.stdout.write(wfmt.replace("\\n", "\n").replace("%{http_code}", str(code)))
'''


def run(tmp, args, routes=None, env=None, cf=True):
    tmp = Path(tmp)
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "curl").write_text(FAKE_CURL)
    (bindir / "curl").chmod(0o755)
    cfg = tmp / "cfg.json"
    cfg.write_text(json.dumps({"routes": routes or {}, "cf": cf, "put_log": str(tmp / "puts")}))
    e = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_CFG": str(cfg)}
    for k in ("WP_PUBLIC_HOSTS", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ZONE_ID"):
        e.pop(k, None)
    e.update(env or {})
    return subprocess.run([str(SCRIPT), *args], env=e, capture_output=True, text=True)


API = {"CLOUDFLARE_API_TOKEN": "t", "CLOUDFLARE_ZONE_ID": "z", "WP_PUBLIC_HOSTS": HOSTS}
GET_C = "GET rulesets/phases/http_request_firewall_custom/entrypoint"
GET_R = "GET rulesets/phases/http_ratelimit/entrypoint"
PUT_C = "PUT rulesets/phases/http_request_firewall_custom/entrypoint"
PUT_R = "PUT rulesets/phases/http_ratelimit/entrypoint"


def ruleset(*refs):
    return json.dumps({"success": True, "result": {"rules": [{"ref": r, "id": r, "version": "1", "action": "block"} for r in refs]}})


def put_ok(n):
    return [[200, json.dumps({"success": True, "result": {"rules": [{}] * n}})]]


# --- apply ------------------------------------------------------------------

def test_apply_aborts_on_read_error_without_put(tmp_path):
    for status in (401, 403, 429, 500):
        r = run(tmp_path, ["apply"], {GET_C: [[status, '{"success":false}']], PUT_C: put_ok(1)}, API)
        assert r.returncode != 0, status
        assert "nothing was changed" in r.stderr
        assert not (tmp_path / "puts").exists()


def test_apply_aborts_on_200_that_is_not_a_ruleset(tmp_path):
    r = run(tmp_path, ["apply"], {GET_C: [[200, '{"success":false,"errors":[{"code":1}]}']]}, API)
    assert r.returncode != 0
    assert not (tmp_path / "puts").exists()


def test_apply_creates_when_entrypoint_missing(tmp_path):
    routes = {GET_C: [[404, '{"success":false}']], GET_R: [[404, '{"success":false}']], PUT_C: put_ok(1), PUT_R: put_ok(1)}
    r = run(tmp_path, ["apply"], routes, API)
    assert r.returncode == 0, r.stderr
    assert len((tmp_path / "puts").read_text().splitlines()) == 2


def test_apply_keeps_unrelated_rules_and_replaces_own(tmp_path):
    routes = {
        GET_C: [[200, ruleset("other-one", "wp-public-block-xmlrpc")]],
        GET_R: [[200, ruleset("other-two")]],
        PUT_C: put_ok(2),
        PUT_R: put_ok(2),
    }
    r = run(tmp_path, ["apply"], routes, API)
    assert r.returncode == 0, r.stderr
    first, second = [json.loads(x) for x in (tmp_path / "puts").read_text().splitlines()]
    assert [x["ref"] for x in first["rules"]] == ["other-one", "wp-public-block-xmlrpc"]
    assert [x["ref"] for x in second["rules"]] == ["other-two", "wp-public-login-limit"]
    assert "version" not in first["rules"][0]


def test_apply_fails_when_put_fails(tmp_path):
    routes = {GET_C: [[404, ""]], PUT_C: [[400, '{"success":false}']]}
    assert run(tmp_path, ["apply"], routes, API).returncode != 0


# --- hosts ------------------------------------------------------------------

def test_hosts_validation_for_every_command(tmp_path):
    bad = ["", "wptest-a.example.com", "wptest-a.example.com wptest-b.example.com extra",
           "wptest-a.example.com wptest-a.example.com", "wptest-b.example.com wptest-a.example.com",
           "wptest-a.example.com wptest-b.example.org", "wptest-a.example.com other.example.com",
           "wptest-a.example.com wptest-b.example.com;x", "wptest-a wptest-b"]
    for cmd in ("plan", "apply", "verify"):
        for hosts in bad:
            r = run(tmp_path, [cmd], {}, {**API, "WP_PUBLIC_HOSTS": hosts})
            assert r.returncode != 0, (cmd, hosts)
            assert "WP_PUBLIC_HOSTS" in r.stderr or "host" in r.stderr
    env = {k: v for k, v in API.items() if k != "WP_PUBLIC_HOSTS"}
    assert run(tmp_path, ["verify"], {}, env).returncode != 0


def test_plan_accepts_the_two_names(tmp_path):
    r = run(tmp_path, ["plan"], {}, {"WP_PUBLIC_HOSTS": HOSTS})
    assert r.returncode == 0, r.stderr
    assert "wptest-a.example.com" in r.stdout and "wptest-b.example.com" in r.stdout


# --- verify -----------------------------------------------------------------

def site(trip_at=3, ajax=200, xmlrpc=403, admin=429, login_after=429):
    """Routes for the verify probes; the fake counts per host, so both hosts see the same sequence."""
    return {
        "GET /wp-login.php": [[200, ""]],
        "POST /wp-login.php": [[200, ""]] * (trip_at - 1) + [[login_after, ""]],
        "GET /wp-admin/": [[admin, ""]],
        "GET /wp-admin/admin-ajax.php": [[200, ""]] if ajax == 200 else [[200, ""], [ajax, ""]],
        "GET /xmlrpc.php": [[xmlrpc, ""]],
    }


def verify(tmp_path, routes, **kw):
    return run(tmp_path, ["verify"], routes, {"WP_PUBLIC_HOSTS": HOSTS}, **kw)


def test_verify_passes_on_a_correct_edge(tmp_path):
    r = verify(tmp_path, site())
    out = r.stdout
    assert r.returncode == 0, out
    assert out.count("== wptest-") == 2 and "FAIL" not in out
    assert "baseline /wp-login.php" in out
    assert out.count("rate limited after 3 requests") == 2
    assert out.count("admin-ajax.php not limited (200)") == 2


def test_verify_fails_when_unreachable_baseline(tmp_path):
    r = verify(tmp_path, {"GET /wp-login.php": [[404, ""]]})
    assert r.returncode == 1
    assert "baseline" in r.stdout and "is the route published" in r.stdout


def test_verify_bare_403_is_not_rate_limiting(tmp_path):
    routes = site(login_after=403)
    r = verify(tmp_path, routes)
    assert r.returncode == 1
    assert "not a Cloudflare rate-limit 429" in r.stdout
    assert "rate limited after" not in r.stdout


def test_verify_origin_429_without_cloudflare_is_not_a_trip(tmp_path):
    r = verify(tmp_path, site(), cf=False)
    assert r.returncode == 1
    assert "baseline" in r.stdout


def test_verify_admin_ajax_404_is_a_failure(tmp_path):
    r = verify(tmp_path, site(ajax=404))
    assert r.returncode == 1
    assert "admin-ajax.php returned 404" in r.stdout


def test_verify_admin_ajax_blocked_is_a_failure(tmp_path):
    r = verify(tmp_path, site(ajax=429))
    assert r.returncode == 1
    assert "admin-ajax.php returned 429" in r.stdout


def test_verify_baseline_admin_ajax_404_stops(tmp_path):
    routes = site()
    routes["GET /wp-admin/admin-ajax.php"] = [[404, ""]]
    r = verify(tmp_path, routes)
    assert r.returncode == 1
    assert "baseline admin-ajax.php returned 404" in r.stdout


def test_verify_never_limited_fails(tmp_path):
    routes = site()
    routes["POST /wp-login.php"] = [[200, ""]]
    r = verify(tmp_path, routes)
    assert r.returncode == 1
    assert "never limited" in r.stdout


def test_verify_wp_admin_not_limited_fails(tmp_path):
    r = verify(tmp_path, site(admin=403))
    assert r.returncode == 1
    assert "/wp-admin/ returned 403" in r.stdout


def test_verify_xmlrpc_not_blocked_fails(tmp_path):
    r = verify(tmp_path, site(xmlrpc=200))
    assert r.returncode == 1
    assert "/xmlrpc.php returned 200" in r.stdout
