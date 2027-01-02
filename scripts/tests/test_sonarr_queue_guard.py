"""Tests for kubernetes/apps/downloads/sonarr/app/sonarr-queue-guard.py with a fake HTTP client."""

import datetime as dt
import importlib.util
import json
import http.server
import threading
import pathlib
import urllib.parse

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = ROOT / "kubernetes/apps/downloads/sonarr/app"
spec = importlib.util.spec_from_loader(
    "sonarr_queue_guard",
    importlib.machinery.SourceFileLoader("sonarr_queue_guard", str(APP / "sonarr-queue-guard.py")))
g = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)

NOW = dt.datetime(2026, 12, 31, 12, 0, tzinfo=dt.timezone.utc)


def ago(hours):
    return (NOW - dt.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


DL = "Show.S01E01.1080p.WEB-GRP"


def done(hours):
    """qBittorrent completion_on (unix seconds) for a torrent finished `hours` ago."""
    return int((NOW - dt.timedelta(hours=hours)).timestamp())


def rec(qid, msgs, hours=100, state="importBlocked", protocol="torrent", download="ABC", episode=11, title=DL, **kw):
    r = {"id": qid, "downloadId": download, "title": title, "protocol": protocol,
         "trackedDownloadState": state, "added": ago(hours), "episodeId": episode,
         "statusMessages": [{"title": t, "messages": m} for t, m in msgs]}
    r.update(kw)
    return r


# The shapes Sonarr sends (CompletedDownloadService, RejectedImportService): one rejected result is
# titled with the download name; a pack is a header entry without messages plus one entry per file.
def single(*msgs, title=DL):
    return [(title, list(msgs))]


def pack(*files):
    return [(g.PACK_HEADER, [])] + [(f, list(ms)) for f, ms in files]


EXE = single("Caution: Found executable file with extension: .exe")
LNK = single("Caution: Found potentially dangerous file with extension: .lnk")
RAR = single("Found archive file, might need to be extracted")
SAMPLE = single("Sample")
INDET_MSG = "Unable to determine if file is a sample"
NOT_UPGRADE_MSG = "Not an upgrade for existing episode file(s). Existing quality: WEBDL-1080p. New Quality WEBDL-720p."
NOT_UPGRADE = single(NOT_UPGRADE_MSG)
NOT_CF_UPGRADE = single("Not a Custom Format upgrade for existing episode file(s). New: [] do not improve on Existing: [x]")
UNKNOWN = single("Unable to parse file")


@pytest.mark.parametrize("msgs,kind", [
    (EXE, "executable"),
    (LNK, "executable"),
    (pack(("setup.exe", ["Unable to parse file"])), "executable"),
    (RAR, "archive-only"),
    (pack(("show.r01", ["Unable to parse file"])), "archive-only"),
    (pack(("show.rar", ["Found archive file, might need to be extracted"]), ("sample.mkv", ["Sample"])), "archive-only"),
    (SAMPLE, "sample-only"),
    (single("Sample", NOT_UPGRADE_MSG), "keep"),
    (pack(("Show.S01E01.sample.mkv", ["Sample", "Unable to parse file"])), "keep"),
    (pack(("Show.S01E01.mkv", ["Sample"]), ("Show.S01E02.mkv", ["Sample"])), "sample-only"),
    (single(INDET_MSG), "keep"),
    (single(INDET_MSG, title="Show.S01E01-sample.mkv"), "keep"),
    (pack(("Show.S01E01.mkv", [INDET_MSG]), ("Show.S01E02.mkv", [INDET_MSG])), "keep"),
    (pack(("Show.S01E01.mkv", [NOT_UPGRADE_MSG]), ("Show.S01E02.mkv", [INDET_MSG])), "keep"),
    (pack(("Show.S01E01.mkv", [NOT_UPGRADE_MSG]), ("Show.S01E02.mkv", [NOT_UPGRADE_MSG])), "not-needed"),
    (pack(("Show.S01E01.mkv", [NOT_UPGRADE_MSG]), ("Show.S01E01.sample.mkv", ["Sample"])), "not-needed"),
    (pack(("Show.S01E01.mkv", [NOT_UPGRADE_MSG, INDET_MSG])), "keep"),
    (pack(("Show.S01E01.mkv", [NOT_UPGRADE_MSG]), ("Show.S01E02.mkv", ["Unable to parse file"])), "keep"),
    (NOT_UPGRADE, "not-needed"),
    (NOT_CF_UPGRADE, "not-needed"),
    (single("Episode file already imported at 2026-12-01"), "not-needed"),
    (UNKNOWN, "keep"),
    (pack(("show.rar", ["Found archive file, might need to be extracted"]), ("Show.S01E01.mkv", [NOT_UPGRADE_MSG])),
     "not-needed"),
    (pack(), "keep"),
    ([], "keep"),
])
def test_classify(msgs, kind):
    assert g.classify(rec(1, msgs))[0] == kind


@pytest.mark.parametrize("title", ["www.example.com - Show.S01E01", "Show.S01E01.1080p-example.com",
                                   "Show.S01E01.setup.sh", "Show.S01E01.part1.rar"])
def test_download_title_extension_is_not_a_file(title):
    # A single result carries the download name, not a file name: only the message counts.
    assert g.classify(rec(1, single(NOT_UPGRADE_MSG, title=title), title=title))[0] == "not-needed"
    r = rec(1, [], errorMessage="No files found are eligible for import", title=title)
    assert g.classify(r)[0] == "keep"


@pytest.mark.parametrize("torrent,want", [
    (None, False),
    ({"state": "stoppedUP", "progress": 1, "seeding_time": 0, "ratio": 0, "max_ratio": 2}, False),
    ({"state": "stoppedUP", "progress": 1, "seeding_time": 0, "ratio": 2, "max_ratio": 2}, True),
    ({"state": "pausedUP", "progress": 1, "seeding_time": 3600, "max_seeding_time": 60}, True),
    # max_seeding_time is in minutes, seeding_time in seconds.
    ({"state": "stoppedUP", "progress": 1, "seeding_time": 1800, "max_seeding_time": 60}, False),
    # A manual stop with unlimited limits is not a reached limit.
    ({"state": "stoppedUP", "progress": 1, "seeding_time": 3600, "max_seeding_time": -1,
      "ratio": 0, "max_ratio": -1}, False),
    ({"state": "pausedUP", "progress": 1, "seeding_time": 0, "ratio": 0, "max_ratio": -1}, False),
    ({"state": "uploading", "progress": 1, "seeding_time": 71 * 3600}, False),
    ({"state": "stalledUP", "progress": 1, "seeding_time": 72 * 3600}, True),
    ({"state": "stoppedDL", "progress": 0.5, "seeding_time": 999999}, False),
])
def test_seeded(torrent, want):
    assert g.seeded(torrent, 72) is want


class FakeHttp:
    def __init__(self, records, torrents=(), failed=0, redownload=True, down=False, qbt_login="Ok.",
                 delete_code=200, imported=0, bad_dates=0, torrents_body=None, grabbed=True,
                 release_source="Search", interactive=True, history_responses=None,
                 config_response=None, notify_code=200):
        self.records, self.torrents, self.failed = records, list(torrents), failed
        self.redownload, self.down, self.qbt_login, self.delete_code = redownload, down, qbt_login, delete_code
        self.imported, self.bad_dates, self.torrents_body = imported, bad_dates, torrents_body
        self.grabbed, self.release_source, self.interactive = grabbed, release_source, interactive
        self.history_responses = history_responses or {}
        self.config_response, self.notify_code = config_response, notify_code
        self.calls = []

    def request(self, method, url, headers=None, data=None, timeout=30):
        u = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(u.query)
        self.calls.append((method, u.path, q, data, headers or {}))
        if self.down and "sonarr" in u.netloc:
            raise g.Unreachable("connection refused")
        if u.path == "/api/v3/queue":
            return 200, json.dumps({"page": 1, "totalRecords": len(self.records), "records": self.records})
        if u.path == "/api/v3/history":
            event = q["eventType"][0]
            if event in self.history_responses:
                return self.history_responses[event]
            if event == "1":
                records = [{"eventType": "grabbed", "downloadId": q["downloadId"][0],
                            "data": {"releaseSource": self.release_source}}] if self.grabbed else []
                return 200, json.dumps({"totalRecords": len(records), "records": records})
        if u.path == "/api/v3/history" and q.get("eventType") == ["3"]:
            if self.imported is None:
                return 500, ""
            return 200, json.dumps({"totalRecords": self.imported,
                                    "records": [{"eventType": "downloadFolderImported", "downloadId": q["downloadId"][0]}][:self.imported]})
        if u.path == "/api/v3/history":
            assert q.get("eventType") == ["4"]
            recs = [{"date": "not a date", "eventType": "downloadFailed", "episodeId": int(q["episodeId"][0])} for _ in range(self.bad_dates)]
            recs += [{"date": ago(24 * d), "eventType": "downloadFailed", "episodeId": int(q["episodeId"][0])} for d in range(self.failed)]
            recs.append({"date": ago(24 * 60), "eventType": "downloadFailed", "episodeId": int(q["episodeId"][0])})  # outside the window
            return 200, json.dumps({"totalRecords": len(recs), "records": recs})
        if u.path == "/api/v3/config/downloadclient":
            return self.config_response or (200, json.dumps({"autoRedownloadFailed": self.redownload,
                                                              "autoRedownloadFailedFromInteractiveSearch": self.interactive}))
        if method == "DELETE" and u.path.startswith("/api/v3/queue/"):
            return self.delete_code, ""
        if u.path == "/api/v2/auth/login":
            return 200, self.qbt_login
        if u.path == "/api/v2/torrents/info":
            return 200, self.torrents_body if self.torrents_body is not None else json.dumps(self.torrents)
        if "ntfy" in u.netloc:
            return self.notify_code, "{}"
        return 404, ""

    def deletes(self):
        return [(c[1], {k: v[0] for k, v in c[2].items()}) for c in self.calls if c[0] == "DELETE"]

    def ntfy(self):
        return [c for c in self.calls if "/downloads" == c[1]]


@pytest.fixture(autouse=True)
def base_env(monkeypatch):
    for k in list(__import__("os").environ):
        if k.startswith(("SONARR_", "GUARD_", "SWEEP_", "QBITTORRENT_", "NTFY_")):
            monkeypatch.delenv(k)
    monkeypatch.setenv("SONARR_API_KEY", "k")
    monkeypatch.setenv("QBITTORRENT_USERNAME", "u")
    monkeypatch.setenv("QBITTORRENT_PASSWORD", "p")


def live(monkeypatch):
    monkeypatch.setenv("SONARR_GUARD_DRYRUN", "0")


def run(http):
    guard = g.Guard(http, now=NOW)
    return guard.run(), guard


def test_dry_run_is_default_and_changes_nothing():
    http = FakeHttp([rec(1, EXE, hours=0), rec(2, NOT_UPGRADE, download="DEF")],
                    torrents=[{"hash": "def", "state": "stoppedUP", "progress": 1, "seeding_time": 72 * 3600}])
    code, _ = run(http)
    assert code == 0
    assert http.deletes() == []
    assert http.ntfy() == []


def test_executable_removed_at_once_with_search(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE, hours=0)])
    code, guard = run(http)
    assert code == 0
    assert http.deletes() == [("/api/v3/queue/1", {"removeFromClient": "true", "blocklist": "true",
                                                   "skipRedownload": "false"})]
    assert len(http.ntfy()) == 1
    assert "search requested" in guard.report[0]


def test_season_pack_removed_once(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE, episode=11), rec(2, EXE, episode=12)])
    run(http)
    assert [d[0] for d in http.deletes()] == ["/api/v3/queue/1"]
    assert {c[2]["episodeId"][0] for c in http.calls if c[1] == "/api/v3/history" and c[2].get("eventType") == ["4"]} == {"11", "12"}
    # An executable needs no import-history read.
    assert not [c for c in http.calls if c[2].get("eventType") == ["3"]]


@pytest.mark.parametrize("msgs", [RAR, SAMPLE])
def test_archive_and_sample_wait_for_unpack_grace(monkeypatch, msgs):
    live(monkeypatch)
    http = FakeHttp([rec(1, msgs, hours=100)], torrents=[{"hash": "abc", "progress": 1, "completion_on": done(5)}])
    run(http)
    assert http.deletes() == []
    http = FakeHttp([rec(1, msgs, hours=100)], torrents=[{"hash": "abc", "progress": 1, "completion_on": done(6)}])
    run(http)
    assert http.deletes()[0][1]["skipRedownload"] == "false"


def test_unpack_grace_counts_from_completion_not_grab(monkeypatch):
    # Sonarr's "added" is the grab date: a slow download added 8 h ago that finished 10 min ago waits.
    live(monkeypatch)
    http = FakeHttp([rec(1, RAR, hours=8)], torrents=[{"hash": "abc", "progress": 1, "completion_on": done(1 / 6)}])
    run(http)
    assert http.deletes() == []


@pytest.mark.parametrize("torrents", [
    [],
    [{"hash": "abc", "progress": 1, "completion_on": -1}],
    [{"hash": "abc", "progress": 1}],
    [{"hash": "abc", "progress": 0.9, "completion_on": done(10)}],
])
def test_unknown_completion_keeps_archive(monkeypatch, torrents):
    live(monkeypatch)
    http = FakeHttp([rec(1, RAR, added=None)], torrents=torrents)
    run(http)
    assert http.deletes() == []


def test_non_torrent_archive_is_kept(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, SAMPLE, protocol="usenet")])
    run(http)
    assert http.deletes() == []
    assert not [c for c in http.calls if c[1].startswith("/api/v2/")]


def test_qbittorrent_failure_keeps_archive(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, RAR)], qbt_login="Fails.")
    code, _ = run(http)
    assert code == 1
    assert http.deletes() == []


def test_retry_cap_removes_without_search(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], failed=3)
    _, guard = run(http)
    assert http.deletes()[0][1]["skipRedownload"] == "true"
    assert "check by hand" in guard.report[0]
    http = FakeHttp([rec(1, EXE)], failed=2)
    run(http)
    assert http.deletes()[0][1]["skipRedownload"] == "false"


def test_redownload_off_is_reported(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], redownload=False)
    _, guard = run(http)
    assert "Redownload Failed is off" in guard.report[0]
    assert "search requested" not in guard.report[0]
    assert http.deletes()[0][1]["skipRedownload"] == "true"


def test_sweep_needs_grace_and_seeded(monkeypatch):
    live(monkeypatch)
    seeded = [{"hash": "abc", "state": "stoppedUP", "progress": 1, "seeding_time": 72 * 3600}]
    seeding = [{"hash": "abc", "state": "uploading", "progress": 1, "seeding_time": 3600}]
    http = FakeHttp([rec(1, NOT_UPGRADE, hours=71)], torrents=seeded)
    run(http)
    assert http.deletes() == []
    http = FakeHttp([rec(1, NOT_UPGRADE, hours=72)], torrents=seeding)
    run(http)
    assert http.deletes() == []
    http = FakeHttp([rec(1, NOT_UPGRADE, hours=72)], torrents=seeded)
    run(http)
    assert http.deletes() == [("/api/v3/queue/1", {"removeFromClient": "true", "blocklist": "true",
                                                   "skipRedownload": "true"})]
    info = [c for c in http.calls if c[1] == "/api/v2/torrents/info"]
    assert info[0][2]["hashes"] == ["abc"]


def test_sweep_skips_usenet_and_missing_torrent(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, NOT_UPGRADE, protocol="usenet"), rec(2, NOT_UPGRADE, download="XYZ")])
    run(http)
    assert http.deletes() == []


def test_unknown_reason_and_other_states_are_kept(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, UNKNOWN), rec(2, EXE, state="importPending", download="D2")])
    run(http)
    assert http.deletes() == []


def test_qbittorrent_failure_still_removes_fakes_and_fails_job(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE, download="A1"), rec(2, NOT_UPGRADE, download="B2")], qbt_login="Fails.")
    code, _ = run(http)
    assert code == 1
    assert [d[0] for d in http.deletes()] == ["/api/v3/queue/1"]


def test_sonarr_unreachable_skips():
    http = FakeHttp([], down=True)
    assert run(http)[0] == 0


def test_sonarr_http_error_fails(monkeypatch):
    http = FakeHttp([])
    http.request = lambda *a, **k: (404, "")
    assert g.Guard(http, now=NOW).queue is not None
    with pytest.raises(g.ApiError):
        g.Guard(http, now=NOW).run()


def test_max_actions_per_run(monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("GUARD_MAX_ACTIONS", "2")
    http = FakeHttp([rec(i, EXE, download=f"D{i}") for i in range(1, 5)])
    _, guard = run(http)
    assert len(http.deletes()) == 2
    assert sum("run limit" in r for r in guard.report) == 2
    assert http.ntfy()[0][4]["Title"] == "Sonarr queue guard: 2 blocked downloads handled"


@pytest.mark.parametrize("dry_run", [True, False])
def test_action_limit_prioritizes_executables_then_other_fakes_then_sweeps(monkeypatch, capsys, dry_run):
    if not dry_run:
        live(monkeypatch)
    monkeypatch.setenv("GUARD_MAX_ACTIONS", "3")
    records = [rec(1, NOT_UPGRADE, download="D1", title="sweep"),
               rec(2, SAMPLE, download="D2", title="sample"),
               rec(3, UNKNOWN, download="D3", title="unknown"),
               rec(4, EXE, download="D4", title="executable"),
               rec(5, RAR, download="D5", title="archive")]
    torrents = [{"hash": f"d{i}", "state": "stoppedUP", "progress": 1, "completion_on": done(10), "seeding_time": 72 * 3600}
                for i in (1, 2, 5)]
    http = FakeHttp(records, torrents=torrents)
    code, guard = run(http)
    assert code == 0
    assert guard.report[-1] == "Not removed (run limit): sweep"
    if dry_run:
        output = capsys.readouterr().out
        planned = [line for line in output.splitlines() if "dry run, would" in line]
        assert len(planned) == 3
        assert all(f"search {title} [" in line for title, line in zip(("executable", "sample", "archive"), planned))
        assert http.deletes() == []
        assert http.ntfy() == []
    else:
        assert [d[0] for d in http.deletes()] == ["/api/v3/queue/4", "/api/v3/queue/2", "/api/v3/queue/5"]


def test_failed_delete_fails_job(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], delete_code=500)
    code, guard = run(http)
    assert code == 1
    assert "Remove failed" in guard.report[0]
    assert http.ntfy()[0][4]["Title"] == "Sonarr queue guard: 0 blocked downloads handled"


def test_bad_number_is_an_error(monkeypatch):
    monkeypatch.setenv("SWEEP_GRACE_HOURS", "three")
    with pytest.raises(ValueError):
        g.Guard(FakeHttp([]), now=NOW)


def test_secrets_never_logged(monkeypatch, capsys):
    live(monkeypatch)
    monkeypatch.setenv("SONARR_API_KEY", "sekrit-key")
    monkeypatch.setenv("QBITTORRENT_PASSWORD", "sekrit-pw")
    monkeypatch.setenv("NTFY_TOKEN", "sekrit-token")
    run(FakeHttp([rec(1, EXE), rec(2, NOT_UPGRADE, download="B")],
                 torrents=[{"hash": "b", "state": "stoppedUP", "progress": 1, "seeding_time": 72 * 3600}]))
    out = capsys.readouterr()
    assert "sekrit" not in out.out + out.err


def test_cronjob_wiring():
    import yaml
    docs = {d["metadata"]["name"]: d for d in yaml.safe_load_all((APP / "cronjob-queue-guard.yaml").read_text()) if d}
    pod = docs["sonarr-queue-guard"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    c = pod["containers"][0]
    envs = {e["name"]: e for e in c["env"]}
    # Plain Sonarr is live (#2036); Sonarr 4K stays in dry run until a dry run lists a real candidate.
    assert envs["SONARR_GUARD_DRYRUN"]["value"] == "0"
    pod4k = docs["sonarr-4k-queue-guard"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    envs4k = {e["name"]: e for e in pod4k["containers"][0]["env"]}
    assert envs4k["SONARR_GUARD_DRYRUN"]["value"] == "1"
    assert c["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert c["securityContext"]["readOnlyRootFilesystem"] is True
    kust = yaml.safe_load((APP / "kustomization.yaml").read_text())
    names = [m["name"] for m in kust["configMapGenerator"]]
    assert pod["volumes"][0]["configMap"]["name"] in names
    assert "./cronjob-queue-guard.yaml" in kust["resources"]


PACK_SAMPLE = pack(("Show.S01E05.sample.mkv", ["Sample"]))


def test_pack_with_imports_is_not_a_fake(monkeypatch):
    # Sonarr lists only the files it did not import: a pack whose episodes imported, still waiting for one
    # more episode, shows only its sample. It is swept once seeded, never removed as a fake or searched.
    live(monkeypatch)
    assert g.classify(rec(1, PACK_SAMPLE))[0] == "sample-only"
    seeding = [{"hash": "abc", "state": "uploading", "progress": 1, "completion_on": done(10), "seeding_time": 3600}]
    http = FakeHttp([rec(1, PACK_SAMPLE, hours=100)], torrents=seeding, imported=9)
    _, guard = run(http)
    assert http.deletes() == []
    imp = [c for c in http.calls if c[1] == "/api/v3/history" and c[2].get("eventType") == ["3"]]
    assert imp[0][2]["downloadId"] == ["ABC"]
    seeded = [{"hash": "abc", "state": "stoppedUP", "progress": 1, "completion_on": done(10), "seeding_time": 72 * 3600}]
    http = FakeHttp([rec(1, PACK_SAMPLE, hours=100)], torrents=seeded, imported=9)
    _, guard = run(http)
    assert http.deletes()[0][1]["skipRedownload"] == "true"
    assert guard.report[0].startswith("Swept:") and "9 files imported" in guard.report[0]
    http = FakeHttp([rec(1, PACK_SAMPLE, hours=10)], torrents=seeded, imported=9)
    run(http)
    assert http.deletes() == []  # sweep grace still applies


def test_pack_without_imports_is_a_fake(monkeypatch):
    live(monkeypatch)
    torrents = [{"hash": "abc", "progress": 1, "completion_on": done(10)}]
    http = FakeHttp([rec(1, PACK_SAMPLE)], torrents=torrents, imported=0)
    run(http)
    assert http.deletes()[0][1]["skipRedownload"] == "false"


@pytest.mark.parametrize("msgs", [RAR, SAMPLE])
def test_unreadable_import_history_keeps(monkeypatch, msgs):
    live(monkeypatch)
    torrents = [{"hash": "abc", "state": "stoppedUP", "progress": 1, "completion_on": done(10), "seeding_time": 72 * 3600}]
    http = FakeHttp([rec(1, msgs)], torrents=torrents, imported=None)
    run(http)
    assert http.deletes() == []
    http = FakeHttp([rec(1, msgs, download=None)], torrents=torrents)
    run(http)
    assert http.deletes() == []


@pytest.mark.parametrize("body", ["<html>502 Bad Gateway</html>", '[{"name": "no hash"}]', '{"a": 1}', "[1]"])
def test_unreadable_torrent_list_still_removes_executables(monkeypatch, body):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE, download="A1"), rec(2, NOT_UPGRADE, download="B2"), rec(3, RAR, download="C3")],
                    torrents_body=body)
    code, guard = run(http)
    assert code == 1
    assert [d[0] for d in http.deletes()] == ["/api/v3/queue/1"]
    assert any("unreadable" in e for e in guard.errors)


def test_unreadable_failed_date_counts_as_recent(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], bad_dates=3)
    _, guard = run(http)
    assert http.deletes()[0][1]["skipRedownload"] == "true"
    assert "check by hand" in guard.report[0]


def test_guard_name_in_ntfy_title(monkeypatch):
    live(monkeypatch)
    monkeypatch.setenv("GUARD_NAME", "Sonarr 4K")
    http = FakeHttp([rec(1, EXE)])
    run(http)
    assert http.ntfy()[0][4]["Title"].startswith("Sonarr 4K queue guard")


def test_sonarr_4k_cronjob_wiring():
    import yaml
    jobs = {d["metadata"]["name"]: d for d in yaml.safe_load_all((APP / "cronjob-queue-guard.yaml").read_text())
            if d and d["kind"] == "CronJob"}
    assert set(jobs) == {"sonarr-queue-guard", "sonarr-4k-queue-guard"}

    def envs(name):
        c = jobs[name]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
        return {e["name"]: e for e in c["env"]}
    hd, k4 = envs("sonarr-queue-guard"), envs("sonarr-4k-queue-guard")
    assert k4["SONARR_URL"]["value"] == "http://sonarr-4k.downloads.svc.cluster.local"
    assert k4["SONARR_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "sonarr-4k-secret"
    assert hd["SONARR_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "sonarr-secret"
    assert k4["SONARR_GUARD_DRYRUN"]["value"] == "1"
    assert jobs["sonarr-queue-guard"]["spec"]["schedule"] != jobs["sonarr-4k-queue-guard"]["spec"]["schedule"]


@pytest.mark.parametrize("status,body", [(204, b""), (200, b"Ok.")])
def test_qbittorrent_login_reuses_cookie(monkeypatch, status, body):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            logins.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(status)
            self.send_header("Set-Cookie", "SID=test-session; Path=/")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            cookies.append(self.headers.get("Cookie"))
            self.send_response(200 if cookies[-1] == "SID=test-session" else 403)
            self.end_headers()
            self.wfile.write(b"[]")

        def log_message(self, *args):
            pass

    cookies, logins = [], []
    with http.server.HTTPServer(("localhost", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setenv("QBITTORRENT_URL", f"http://localhost:{server.server_port}")
            guard = g.Guard(g.Http(), now=NOW)
            assert guard.torrents(["ABC"]) == {}
            assert guard.torrents(["DEF"]) == {}
            assert cookies == ["SID=test-session", "SID=test-session"]
            assert logins == ["/api/v2/auth/login"]
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("msgs", [EXE, RAR, SAMPLE, NOT_UPGRADE])
def test_untracked_download_kept(monkeypatch, msgs, capsys):
    live(monkeypatch)
    http = FakeHttp([rec(1, msgs)], grabbed=False,
                    torrents=[{"hash": "abc", "progress": 1, "completion_on": done(10),
                               "seeding_time": 72 * 3600}])
    code, _ = run(http)
    assert code == 0
    assert http.deletes() == []
    assert "manual review" in capsys.readouterr().out


@pytest.mark.parametrize("event,data", [
    ("1", {}), ("1", {"totalRecords": 1, "records": []}),
    ("3", {}), ("3", {"totalRecords": 0, "records": [{}]}),
    ("3", {"totalRecords": 1, "records": []}),
    ("4", {}), ("4", {"totalRecords": 3}), ("4", {"totalRecords": 2, "records": []}),
    # Records of the wrong event type, or for another episode, are not trusted.
    ("1", {"totalRecords": 1, "records": [{"eventType": "downloadFailed", "downloadId": "ABC"}]}),
    ("3", {"totalRecords": 1, "records": [{"eventType": "grabbed", "downloadId": "ABC"}]}),
    ("4", {"totalRecords": 1, "records": [{"eventType": "grabbed", "episodeId": 11, "date": ago(1)}]}),
    ("4", {"totalRecords": 1, "records": [{"eventType": "downloadFailed", "episodeId": 99, "date": ago(1)}]}),
])
def test_invalid_history_response_fails_job(monkeypatch, event, data):
    live(monkeypatch)
    http = FakeHttp([rec(1, RAR)], torrents=[{"hash": "abc", "progress": 1, "completion_on": done(10)}],
                    history_responses={event: (200, json.dumps(data))})
    code, guard = run(http)
    assert code == 1
    assert guard.errors
    if event == "4":
        assert http.deletes()[0][1]["skipRedownload"] == "true"
    else:
        assert http.deletes() == []


@pytest.mark.parametrize("event", ["1", "3", "4"])
def test_history_http_failure_fails_job(monkeypatch, event):
    live(monkeypatch)
    http = FakeHttp([rec(1, RAR)], torrents=[{"hash": "abc", "progress": 1, "completion_on": done(10)}],
                    history_responses={event: (500, "")})
    code, guard = run(http)
    assert code == 1
    assert guard.errors
    if event == "4":
        assert http.deletes()[0][1]["skipRedownload"] == "true"
    else:
        assert http.deletes() == []


@pytest.mark.parametrize("msgs,fields", [
    (RAR, {"progress": "bad"}),
    (RAR, {"progress": None}),
    (RAR, {"progress": float("nan")}),
    (RAR, {"completion_on": 10**30}),
    (NOT_UPGRADE, {"seeding_time": "bad"}),
    (NOT_UPGRADE, {"seeding_time": None}),
    (NOT_UPGRADE, {"seeding_time": float("inf")}),
    (NOT_UPGRADE, {"progress": 2}),
])
def test_bad_torrent_fields_do_not_prevent_executable_removal(monkeypatch, msgs, fields):
    live(monkeypatch)
    torrent = {"hash": "b", "progress": 1, "completion_on": done(10), "seeding_time": 72 * 3600}
    torrent.update(fields)
    http = FakeHttp([rec(1, EXE), rec(2, msgs, download="B")], torrents=[torrent])
    code, guard = run(http)
    assert code == 1
    assert guard.errors
    assert [d[0] for d in http.deletes()] == ["/api/v3/queue/1"]


@pytest.mark.parametrize("source,interactive,want", [
    ("InteractiveSearch", False, "true"),
    ("InteractiveSearch", True, "false"),
    ("Rss", False, "false"),
    ("Search", False, "false"),
    ("UserInvokedSearch", False, "false"),
    ("ReleasePush", False, "false"),
    ("Unknown", False, "false"),
    (None, False, "true"),
])
def test_interactive_redownload_setting(monkeypatch, source, interactive, want):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], release_source=source, interactive=interactive)
    code, guard = run(http)
    assert code == 0
    assert http.deletes()[0][1]["skipRedownload"] == want
    assert ("search requested" in guard.report[0]) == (want == "false")


@pytest.mark.parametrize("response", [(500, ""), (200, "{}"), (200, "[]")])
def test_unreadable_redownload_setting(monkeypatch, response):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], config_response=response)
    code, guard = run(http)
    assert code == 1
    assert http.deletes()[0][1]["skipRedownload"] == "true"
    assert "unreadable" in guard.report[0]
    assert "search requested" not in guard.report[0]


def test_notification_rejected_fails_job(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], failed=3, notify_code=413)
    code, guard = run(http)
    assert http.deletes()[0][1]["skipRedownload"] == "true"
    assert code == 1
    assert any("ntfy" in e for e in guard.errors)


def test_notification_byte_budget_prioritizes_manual_action_and_failures(monkeypatch):
    live(monkeypatch)
    records = [rec(i, EXE, download=f"D{i}", title="é" * 400 + str(i)) for i in range(1, 25)]
    http = FakeHttp(records, failed=3)
    original_request = http.request

    def request(method, url, **kwargs):
        result = original_request(method, url, **kwargs)
        if method == "DELETE" and url.split("?")[0].endswith("/2"):
            return 500, ""
        return result

    http.request = request
    code, _ = run(http)
    assert code == 1
    payload = http.ntfy()[0][3]
    assert len(payload) <= 4096
    body = payload.decode("utf-8")
    assert body.count("check by hand") == 9
    assert "Remove failed" in body
    assert "more" in body


def test_bad_torrent_does_not_block_other_eligible_torrent(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, RAR), rec(2, RAR, download="DEF")], torrents=[
        {"hash": "abc", "progress": "bad", "completion_on": done(10)},
        {"hash": "def", "progress": 1, "completion_on": done(10)}])
    code, _ = run(http)
    assert code == 1
    assert [d[0] for d in http.deletes()] == ["/api/v3/queue/2"]


def test_manually_stopped_torrent_below_share_limit_kept(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, NOT_UPGRADE)], torrents=[
        {"hash": "abc", "state": "stoppedUP", "progress": 1, "seeding_time": 0, "ratio": 0, "max_ratio": 2}])
    code, _ = run(http)
    assert code == 0
    assert http.deletes() == []


def test_grab_for_different_download_kept(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)], history_responses={
        "1": (200, json.dumps({"totalRecords": 1, "records": [{"eventType": "grabbed", "downloadId": "OTHER"}]}))})
    code, _ = run(http)
    assert code == 1
    assert http.deletes() == []


def test_missing_download_id_kept(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE, download=None)])
    code, _ = run(http)
    assert code == 0
    assert http.deletes() == []
    assert not [c for c in http.calls if c[1] == "/api/v3/history"]


def test_failed_history_pagination(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, EXE)])
    original = http.request

    def request(method, url, **kwargs):
        status, body = original(method, url, **kwargs)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if query.get("eventType") == ["4"]:
            dates = [ago(24 * 60)] * 100 if query["page"] == ["1"] else [ago(1)] * 3
            return 200, json.dumps({"totalRecords": 103, "records": [
                {"date": date, "eventType": "downloadFailed", "episodeId": 11} for date in dates]})
        return status, body

    http.request = request
    code, _ = run(http)
    assert code == 0
    assert http.deletes()[0][1]["skipRedownload"] == "true"


@pytest.mark.parametrize("record", [rec(1, NOT_UPGRADE), rec(1, NOT_UPGRADE, download=None)])
def test_manual_review_only_sends_no_ntfy(monkeypatch, capsys, record):
    # Stateless hourly runs would repeat the same manual-review ntfy; those entries are only logged.
    live(monkeypatch)
    http = FakeHttp([record], grabbed=False,
                    torrents=[{"hash": "abc", "state": "stoppedUP", "progress": 1, "seeding_time": 72 * 3600}])
    for _ in range(2):
        code, guard = run(http)
        assert code == 0
        assert any(line.startswith("Manual review") for line in guard.report)
    assert http.deletes() == []
    assert http.ntfy() == []
    assert "no ntfy" in capsys.readouterr().out


def test_manual_review_survives_byte_budget_over_run_limit(monkeypatch):
    live(monkeypatch)
    records = [rec(i, EXE, download=f"D{i}", title="x" * 150 + str(i)) for i in range(1, 25)]
    records.append(rec(25, NOT_UPGRADE, download=None, title="y" * 100 + "-untracked"))
    http = FakeHttp(records)
    code, _ = run(http)
    assert code == 0
    assert len(http.deletes()) == 10
    body = http.ntfy()[0][3].decode("utf-8")
    assert len(body.encode()) <= 4096
    assert "Manual review: " + "y" * 100 + "-untracked" in body
    assert "more" in body
    assert body.count("Fake: ") == 10


SEEDED = [{"hash": "abc", "state": "stoppedUP", "progress": 1, "completion_on": done(100), "seeding_time": 72 * 3600}]


@pytest.mark.parametrize("msgs,imported,name", [
    # A pack whose real file is not an upgrade, plus a sample that may be another episode's only file.
    (pack(("Show.S01E01.mkv", [NOT_UPGRADE_MSG]), ("Show.S01E02.sample.mkv", ["Sample"])), 0, "Show.S01E02.sample.mkv"),
    (pack(("show.rar", ["Found archive file, might need to be extracted"]), ("Show.S01E01.mkv", [NOT_UPGRADE_MSG])),
     0, "show.rar"),
    # Partly imported: the rest are only samples.
    (pack(("Show.S01E03.sample.mkv", ["Sample"])), 9, "Show.S01E03.sample.mkv"),
])
def test_sweep_with_sample_or_archive_leftovers_asks_for_manual_search(monkeypatch, msgs, imported, name):
    live(monkeypatch)
    http = FakeHttp([rec(1, msgs, hours=100)], torrents=SEEDED, imported=imported)
    code, guard = run(http)
    assert code == 0
    assert http.deletes()[0][1]["skipRedownload"] == "true"
    assert guard.report[0].startswith("Swept:")
    assert name in guard.report[0] and "search those episodes by hand" in guard.report[0]
    assert guard.important_report == {0}


def test_plain_sweep_has_no_manual_note(monkeypatch):
    live(monkeypatch)
    http = FakeHttp([rec(1, NOT_UPGRADE, hours=100)], torrents=SEEDED)
    _, guard = run(http)
    assert "by hand" not in guard.report[0] and guard.important_report == set()


@pytest.mark.parametrize("body", ["[]", "null", "", '"x"', '{"records": {}}', '{"records": [1]}',
                                  '{"records": [], "totalRecords": "3"}'])
def test_unreadable_queue_response_is_an_api_error(monkeypatch, capsys, body):
    http = FakeHttp([])
    inner = http.request
    http.request = lambda method, url, **k: (200, body) if "/api/v3/queue" in url else inner(method, url, **k)
    monkeypatch.setattr(g, "Http", lambda: http)
    assert g.main() == 1
    assert "error: queue response unreadable" in capsys.readouterr().out
