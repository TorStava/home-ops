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
    elif x == "--data-binary" and a[i + 1] == "@-": data = sys.stdin.read(); i += 1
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
edge = cfg.get("edge")
if edge is not None and "api.cloudflare.com" not in url:
    # One counter for both hosts (ip+colo): wp-login and wp-admin requests count, admin-ajax and xmlrpc do not.
    path = "/" + url.split("/", 3)[3]
    host = url.split("/")[2]
    log = st.setdefault("log", []); log.append(host + " " + method + " " + path)
    counted = path.startswith("/wp-login.php") or (path.startswith("/wp-admin") and "admin-ajax" not in path)
    code = 200
    if "admin-ajax" in path: code = edge.get("ajax", 200)
    elif path.startswith("/xmlrpc.php"): code = edge.get("xmlrpc", 403)
    elif counted:
        st["n"] = st.get("n", 0) + 1
        if st["n"] > edge.get("limit", 10) or st.get("tripped"):
            st["tripped"] = True; code = edge.get("limited", 429)
        elif edge.get("origin_429_after") and method == "POST" and st["n"] > edge["origin_429_after"]:
            code = 429
    json.dump(st, open(st_path, "w"))
    if hdr: open(hdr, "w").write("HTTP/2 %d\r\n%s" % (code, "cf-ray: abc\r\n" if edge.get("cf", True) else ""))
    if wfmt: sys.stdout.write(wfmt.replace("\\n", "\n").replace("%{http_code}", str(code)))
    sys.exit(0)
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


def run(tmp, args, routes=None, env=None, cf=True, edge=None, state=None):
    tmp = Path(tmp)
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "curl").write_text(FAKE_CURL)
    (bindir / "curl").chmod(0o755)
    cfg = tmp / "cfg.json"
    cfg.write_text(json.dumps({"routes": routes or {}, "cf": cf, "edge": edge, "put_log": str(tmp / "puts")}))
    if state is not None:
        (tmp / "cfg.json.state").write_text(json.dumps(state))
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


def large_rules():
    # Each phase alone exceeds Linux's per-argument limit (128 KiB).
    rules = [{"ref": f"other-{i}", "action": "block", "expression": 'http.request.uri.path eq "/' + "x" * 3600 + '"'}
             for i in range(36)]
    assert len(json.dumps(rules).encode()) > 128 * 1024
    return rules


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


def test_apply_aborts_on_malformed_success_without_put(tmp_path):
    for body in ('{"success":true}', '{"success":true,"result":{}}', '{"success":true,"result":null}',
                 '{"success":true,"result":{"rules":null}}', '{"success":true,"result":[]}', 'not json', ''):
        for get in (GET_C, GET_R):
            r = run(tmp_path, ["apply"], {GET_C: [[200, ruleset()]], GET_R: [[200, ruleset()]], get: [[200, body]],
                                          PUT_C: put_ok(1), PUT_R: put_ok(1)}, API)
            assert r.returncode != 0, (body, get)
            assert "not a ruleset" in r.stderr
            # the second phase is never reached when the first fails; the first PUT may only have happened for a healthy phase
            puts = (tmp_path / "puts").read_text().splitlines() if (tmp_path / "puts").exists() else []
            assert len(puts) == (0 if get == GET_C else 1), (body, get)
            if puts: assert json.loads(puts[0])["rules"][0]["ref"] == "wp-public-block-xmlrpc"
            for f in ("puts", "cfg.json.state"):
                (tmp_path / f).unlink(missing_ok=True)


def test_apply_accepts_a_real_empty_ruleset(tmp_path):
    empty = '{"success":true,"result":{"rules":[]}}'
    r = run(tmp_path, ["apply"], {GET_C: [[200, empty]], GET_R: [[200, empty]], PUT_C: put_ok(1), PUT_R: put_ok(1)}, API)
    assert r.returncode == 0, r.stderr
    assert len((tmp_path / "puts").read_text().splitlines()) == 2


def test_apply_creates_when_entrypoint_missing(tmp_path):
    routes = {GET_C: [[404, '{"success":false}']], GET_R: [[404, '{"success":false}']], PUT_C: put_ok(1), PUT_R: put_ok(1)}
    r = run(tmp_path, ["apply"], routes, API)
    assert r.returncode == 0, r.stderr
    assert len((tmp_path / "puts").read_text().splitlines()) == 2


def test_apply_keeps_unrelated_rules_and_replaces_own(tmp_path):
    skip = {"ref": "other-skip", "action": "skip", "expression": "true", "action_parameters": {"ruleset": "current"}}
    current = json.loads(ruleset("other-one", "wp-public-block-xmlrpc"))
    current["result"]["rules"].append(skip)
    routes = {
        GET_C: [[200, json.dumps(current)]],
        GET_R: [[200, ruleset("other-two")]],
        PUT_C: put_ok(3),
        PUT_R: put_ok(2),
    }
    r = run(tmp_path, ["apply"], routes, API)
    assert r.returncode == 0, r.stderr
    first, second = [json.loads(x) for x in (tmp_path / "puts").read_text().splitlines()]
    assert [x["ref"] for x in first["rules"]] == ["other-one", "wp-public-block-xmlrpc", "other-skip"]
    assert [x["ref"] for x in second["rules"]] == ["other-two", "wp-public-login-limit"]
    assert "version" not in first["rules"][0]
    assert first["rules"][1]["description"] == "wp-public: block xmlrpc"
    assert first["rules"][2] == skip


def test_apply_fails_when_put_fails(tmp_path):
    routes = {GET_C: [[404, ""]], PUT_C: [[400, '{"success":false}']]}
    assert run(tmp_path, ["apply"], routes, API).returncode != 0


def test_apply_large_rulesets(tmp_path):
    rules = large_rules()
    body = json.dumps({"success": True, "result": {"rules": rules}})
    routes = {GET_C: [[200, body]], GET_R: [[200, body]], PUT_C: put_ok(37), PUT_R: put_ok(37)}
    r = run(tmp_path, ["apply"], routes, API)
    assert r.returncode == 0, r.stderr
    first, second = [json.loads(line)["rules"] for line in (tmp_path / "puts").read_text().splitlines()]
    assert first[:-1] == second[:-1] == rules
    assert first[-1]["ref"] == "wp-public-block-xmlrpc"
    assert second[-1]["ref"] == "wp-public-login-limit"


# --- diff -------------------------------------------------------------------

def test_diff_lists_current_rules_and_previews_apply(tmp_path):
    token = "fake-api-token"
    current = [
        {"ref": "other-one", "action": "skip", "expression": "true", "id": "opaque", "description": token,
         "enabled": False, "action_parameters": {"ruleset": "current"}},
        {"ref": "other-block", "action": "block", "expression": "true"},
        {"ref": "wp-public-block-xmlrpc", "action": "block", "expression": "false", "version": "1"},
        {"ref": "other-skip", "action": "skip", "expression": "true"},
        {"ref": "other-last", "action": "block", "expression": "true"},
        {"ref": "other-off", "action": "skip", "expression": "true", "enabled": False},
        {"ref": "other-xskip", "action": "skip", "expression": "true", "action_parameters": {"phases": ["http_ratelimit"]}},
        {"ref": "other-xoff", "action": "skip", "expression": "true", "enabled": False,
         "action_parameters": {"phases": ["http_ratelimit"]}},
    ]
    old_limit = {"ref": "wp-public-login-limit", "action": "block", "expression": "true", "enabled": True,
                 "ratelimit": {"characteristics": ["ip.src"], "period": 60, "requests_per_period": 9999, "mitigation_timeout": 600}}
    rate = [{"ref": "other-log", "action": "log", "expression": "true"},
            {"ref": "other-two", "action": "block", "expression": "true", "ratelimit": {}}, old_limit]
    routes = {
        GET_C: [[200, json.dumps({"success": True, "result": {"rules": current}})]],
        GET_R: [[200, json.dumps({"success": True, "result": {"rules": rate}})]],
    }
    r = run(tmp_path, ["diff"], routes, {**API, "CLOUDFLARE_API_TOKEN": token})
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    custom, rate_out = out["http_request_firewall_custom"], out["http_ratelimit"]
    assert [x["ref"] for x in custom["rules"]] == [x["ref"] for x in current]
    # preview keeps enabled and action_parameters, drops ids, descriptions and versions
    assert custom["rules"][0] == {"ref": "other-one", "action": "skip", "expression": "true", "enabled": False,
                                  "action_parameters": {"ruleset": "current"}}
    assert custom["rules"][2] == {"ref": "wp-public-block-xmlrpc", "action": "block", "expression": "false"}
    assert custom["apply"] == {
        "ref": "wp-public-block-xmlrpc", "operation": "replace", "matches_plan": False, "other_rules_kept": 7,
        "current_position": 3, "resulting_position": 3,
        # disabled rules (positions 1 and 6) get no warning
        "warnings": ["Earlier rule at position 2 (block) may shadow the owned rule.",
                     "Skip rule at position 4 may affect rule evaluation. Review its scope before applying.",
                     "Skip rule at position 7 may affect rule evaluation. Review its scope before applying."]}
    # the preview keeps the ratelimit block of the current owned rule
    assert rate_out["rules"][2]["ratelimit"]["requests_per_period"] == 9999
    assert rate_out["apply"] == {
        "ref": "wp-public-login-limit", "operation": "replace", "matches_plan": False, "other_rules_kept": 2,
        "current_position": 3, "resulting_position": 3,
        # the log rule at position 1 gets no warning; the custom-phase skip for http_ratelimit does
        "warnings": ["Earlier rule at position 2 (block) may shadow the owned rule.",
                     "Skip rule at position 7 in the http_request_firewall_custom phase skips this phase. "
                     "Review its scope before applying."]}
    assert token not in r.stdout + r.stderr
    assert not (tmp_path / "puts").exists()
    assert json.loads((tmp_path / "cfg.json.state").read_text()) == {
        GET_C + "@api.cloudflare.com": 1, GET_R + "@api.cloudflare.com": 1,
    }


def test_diff_reports_matches_plan_when_owned_rules_equal_the_plan(tmp_path):
    plan = json.loads(run(tmp_path, ["plan"], {}, {"WP_PUBLIC_HOSTS": HOSTS}).stdout)
    extra = {"id": "opaque", "version": "3", "last_updated": "2026-12-01T00:00:00Z"}
    routes = {
        GET_C: [[200, json.dumps({"success": True, "result": {"rules": [{**plan["http_request_firewall_custom"], **extra}]}})]],
        GET_R: [[200, json.dumps({"success": True, "result": {"rules": [{**plan["http_ratelimit"], **extra}]}})]],
    }
    r = run(tmp_path, ["diff"], routes, API)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["http_request_firewall_custom"]["apply"]["matches_plan"] is True
    assert out["http_ratelimit"]["apply"]["matches_plan"] is True


def test_diff_matches_plan_ignores_characteristics_order_and_extra_nested_defaults(tmp_path):
    plan = json.loads(run(tmp_path, ["plan"], {}, {"WP_PUBLIC_HOSTS": HOSTS}).stdout)
    limit = plan["http_ratelimit"]
    live = {**limit, "ratelimit": {**limit["ratelimit"], "requests_to_origin": False,
                                   "characteristics": list(reversed(limit["ratelimit"]["characteristics"]))}}
    changed = {**live, "ratelimit": {**live["ratelimit"], "characteristics": ["ip.src"]}}
    missing = {**live, "ratelimit": {k: v for k, v in live["ratelimit"].items() if k != "period"}}
    for rule, want in ((live, True), (changed, False), (missing, False)):
        routes = {
            GET_C: [[200, ruleset()]],
            GET_R: [[200, json.dumps({"success": True, "result": {"rules": [rule]}})]],
        }
        r = run(tmp_path, ["diff"], routes, API)
        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout)["http_ratelimit"]["apply"]["matches_plan"] is want, rule
        (tmp_path / "cfg.json.state").unlink(missing_ok=True)

def test_diff_large_rulesets(tmp_path):
    rules = large_rules()
    body = json.dumps({"success": True, "result": {"rules": rules}})
    r = run(tmp_path, ["diff"], {GET_C: [[200, body]], GET_R: [[200, body]]}, API)
    assert r.returncode == 0, r.stderr
    for phase in json.loads(r.stdout).values():
        assert phase["rules"] == rules
        assert phase["apply"]["other_rules_kept"] == len(rules)
        assert phase["apply"]["resulting_position"] == len(rules) + 1
    assert not (tmp_path / "puts").exists()
    assert json.loads((tmp_path / "cfg.json.state").read_text()) == {
        GET_C + "@api.cloudflare.com": 1, GET_R + "@api.cloudflare.com": 1,
    }


def test_diff_handles_missing_and_empty_entrypoints(tmp_path):
    r = run(tmp_path, ["diff"], {GET_C: [[404, ""]], GET_R: [[200, ruleset()]]}, API)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {
        "http_request_firewall_custom": {
            "rules": [],
            "apply": {"ref": "wp-public-block-xmlrpc", "operation": "add", "matches_plan": False, "other_rules_kept": 0,
                      "current_position": None, "resulting_position": 1, "warnings": []},
        },
        "http_ratelimit": {
            "rules": [],
            "apply": {"ref": "wp-public-login-limit", "operation": "add", "matches_plan": False, "other_rules_kept": 0,
                      "current_position": None, "resulting_position": 1, "warnings": []},
        },
    }
    assert not (tmp_path / "puts").exists()


def test_diff_aborts_on_failed_reads(tmp_path):
    token = "fake-api-token"
    for phase in (GET_C, GET_R):
        for status in (200, 403, 429, 500):
            routes = {GET_C: [[200, ruleset()]], GET_R: [[200, ruleset()]],
                      phase: [[status, json.dumps({"success": False, "message": token})]]}
            r = run(tmp_path, ["diff"], routes, {**API, "CLOUDFLARE_API_TOKEN": token})
            assert r.returncode != 0
            assert "reading" in r.stderr and f"HTTP {status}" in r.stderr
            assert r.stdout == ""
            assert token not in r.stdout + r.stderr
            assert not (tmp_path / "puts").exists()
            expected = {GET_C + "@api.cloudflare.com": 1}
            if phase == GET_R:
                expected[GET_R + "@api.cloudflare.com"] = 1
            assert json.loads((tmp_path / "cfg.json.state").read_text()) == expected
            (tmp_path / "cfg.json.state").unlink()


# --- hosts ------------------------------------------------------------------

def test_hosts_validation_for_every_command(tmp_path):
    bad = ["", "wptest-a.example.com", "wptest-a.example.com wptest-b.example.com extra",
           "wptest-a.example.com wptest-a.example.com", "wptest-b.example.com wptest-a.example.com",
           "wptest-a.example.com wptest-b.example.org", "wptest-a.example.com other.example.com",
           "wptest-a.example.com wptest-b.example.com;x", "wptest-a wptest-b"]
    for cmd in ("plan", "diff", "apply", "verify"):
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
# The fake edge keeps ONE counter for both hosts, like the real rule (ip + colo, not hostname).

def verify(tmp_path, edge=None, **kw):
    return run(tmp_path, ["verify"], {}, {"WP_PUBLIC_HOSTS": HOSTS}, edge=edge or {}, **kw)


def calls(tmp_path):
    return json.loads((tmp_path / "cfg.json.state").read_text())["log"]


def test_verify_passes_on_a_correct_edge(tmp_path):
    r = verify(tmp_path)
    out = r.stdout
    assert r.returncode == 0, out
    assert "FAIL" not in out
    assert out.count("baseline /wp-login.php") == 2
    assert out.count("rate limited after") == 1
    assert out.count("admin-ajax.php not limited (200)") == 2
    assert "one shared edge counter" in out


def test_verify_orders_baselines_before_the_single_trip(tmp_path):
    verify(tmp_path)
    log = calls(tmp_path)
    posts = [i for i, c in enumerate(log) if " POST " in c]
    assert posts and all(log[i].startswith("wptest-a.") for i in posts), "trip must be on host A only"
    first_post = posts[0]
    for h in ("wptest-a.example.com", "wptest-b.example.com"):
        assert any(c == f"{h} GET /wp-login.php" for c in log[:first_post]), "baseline of " + h + " before the trip"
        assert any(c == f"{h} GET /xmlrpc.php" for c in log[:first_post])
    # host B's only wp-login traffic is its baseline; the post-trip check on B is wp-admin
    assert [c for c in log if c.startswith("wptest-b.") and "wp-login" in c] == ["wptest-b.example.com GET /wp-login.php"]


def test_verify_second_host_baseline_survives_the_shared_counter(tmp_path):
    # With the counter shared, tripping host A first and probing host B afterwards would 429 B's baseline.
    # A tight limit (baselines + trip must fit) still passes because every baseline runs before the trip.
    r = verify(tmp_path, {"limit": 4})
    assert r.returncode == 0, r.stdout


def test_verify_fails_when_unreachable_baseline(tmp_path):
    r = run(tmp_path, ["verify"], {"GET /wp-login.php": [[404, ""]]}, {"WP_PUBLIC_HOSTS": HOSTS})
    assert r.returncode == 1
    assert "baseline" in r.stdout and "is the route published" in r.stdout


def test_verify_failed_baseline_sends_no_trip_traffic(tmp_path):
    r = verify(tmp_path, {"ajax": 404})
    assert r.returncode == 1
    assert "baseline admin-ajax.php returned 404" in r.stdout
    assert not any(" POST " in c for c in calls(tmp_path))


    r = verify(tmp_path, {"limit": 10}, state={"n": 99, "tripped": True, "log": []})
    assert r.returncode == 1
    assert "wait 10 minutes" in r.stdout
    assert not any(" POST " in c for c in calls(tmp_path))


def test_verify_bare_403_is_not_rate_limiting(tmp_path):
    r = verify(tmp_path, {"limited": 403})
    assert r.returncode == 1
    assert "not a Cloudflare rate-limit 429" in r.stdout
    assert "rate limited after" not in r.stdout


def test_verify_without_cloudflare_headers_fails(tmp_path):
    r = verify(tmp_path, {"cf": False})
    assert r.returncode == 1
    assert "baseline" in r.stdout


def test_verify_origin_429_is_not_our_edge_counter(tmp_path):
    # An origin that answers 429 to login POSTs (through Cloudflare, cf-ray present) but no edge rule:
    # the trip looks fine on host A, but host B has no login traffic and is never limited at wp-admin.
    r = verify(tmp_path, {"limit": 1000, "origin_429_after": 4})
    assert r.returncode == 1
    assert "/wp-admin/ returned 200" in r.stdout


def test_verify_unrelated_rule_429_on_wp_login_only_is_caught(tmp_path):
    # Another rule limits POST /wp-login.php only; wp-admin is not covered, so the wp-admin checks fail.
    r = verify(tmp_path, {"limit": 1000, "origin_429_after": 3})
    assert r.returncode == 1
    assert "/wp-admin/ returned 200" in r.stdout


def test_verify_admin_ajax_404_is_a_failure(tmp_path):
    r = verify(tmp_path, {"ajax": 404})
    assert r.returncode == 1
    assert "admin-ajax.php returned 404" in r.stdout


def test_verify_never_limited_fails(tmp_path):
    r = verify(tmp_path, {"limit": 1000})
    assert r.returncode == 1
    assert "never limited" in r.stdout


def test_verify_xmlrpc_not_blocked_fails(tmp_path):
    r = verify(tmp_path, {"xmlrpc": 200})
    assert r.returncode == 1
    assert "/xmlrpc.php returned 200" in r.stdout
