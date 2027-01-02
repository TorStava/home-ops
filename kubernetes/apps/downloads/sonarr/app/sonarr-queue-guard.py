#!/usr/bin/env python3
"""Sonarr queue guard: fake-release removal and blocked-torrent sweep.

Sonarr refuses to import some downloads (queue state importBlocked) and leaves them in the
download client for good: Sonarr's "Remove Completed" only clears imported downloads. This job
reads the Sonarr queue and handles each blocked download once:

  fake    Sonarr reports an executable or dangerous file (at once), or only archives or only
          samples (Sonarr's exact "Sample" rejection), once the torrent completed in qBittorrent at
          least the unpack grace ago (Unpackerr extracts real archived releases first), and Sonarr's
          history shows no file of that download imported. Removed from the client, blocklisted, and
          a replacement search is requested when failed-download settings and retry count allow it.
  sweep   blocked for a reason that needs no import (not an upgrade, already imported, or an archive or
          sample left over from a pack whose other files imported), older than
          the sweep grace, and qBittorrent shows the seeding requirement was met. Removed from the client and
          blocklisted, no new search (the library file is already there). A sweep that still lists
          sample or archive files is reported for manual action: those episodes may have no file.
  keep    everything else: left for the operator, listed in the log.

Fail-safe: every removal requires a Sonarr Grabbed history event for the download. Unknown age or
completion time, unreadable qBittorrent data or import history keep affected candidates.
Unknown reasons (including "Unable to determine if file is a sample") need manual review. At most GUARD_MAX_ACTIONS removal attempts per run: executables first,
then other fakes, then sweeps (queue order within each priority). A fake still goes when an episode has
GUARD_MAX_FAILED or more failed downloads in GUARD_FAILED_DAYS (the guard's own sweeps count too:
Sonarr records them as failed downloads), but Sonarr does not search again (an alert asks for a
manual look). A failed download with an unreadable date counts as recent. A fake with unreadable
retry history or disabled or unreadable redownload settings is removed without a search request and
reported for manual action. API errors and rejected notifications fail the Job.
A live run sends ntfy only when it removed a download or a removal failed; manual-review entries
alone are logged, so a stateless hourly run does not repeat them.

Environment (defaults in brackets):
  SONARR_URL [http://sonarr.downloads.svc.cluster.local], SONARR_API_KEY, SONARR_API [/api/v3]
  GUARD_NAME [Sonarr]: the instance name in the log and the ntfy title (one CronJob per instance)
  QBITTORRENT_URL [http://qbittorrent.downloads.svc.cluster.local], QBITTORRENT_USERNAME, QBITTORRENT_PASSWORD
  NTFY_URL [http://ntfy.self-hosted.svc.cluster.local:8080], NTFY_TOPIC [downloads], NTFY_TOKEN
  SONARR_GUARD_DRYRUN [1]: anything but "0" is a dry run (read-only, log only, no ntfy)
  GUARD_UNPACK_GRACE_HOURS [6], SWEEP_GRACE_HOURS [72], SWEEP_MIN_SEED_HOURS [72]
  GUARD_MAX_ACTIONS [10], GUARD_MAX_FAILED [3], GUARD_FAILED_DAYS [30]

Exit codes: 0 done (also when Sonarr gives no HTTP answer: skipped), 1 an API or config error.
Never prints the API key, the qBittorrent password or the ntfy token.
Runbook: docs/runbooks/sonarr-queue-guard.md.
"""

import datetime as dt
import http.cookiejar
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

EXEC_EXT = (
    "exe", "com", "bat", "cmd", "scr", "pif", "msi", "msp", "lnk", "vbs", "vbe", "js", "jse",
    "wsf", "wsh", "ps1", "psm1", "hta", "cpl", "jar", "apk", "sh", "reg", "dll",
)
ARCHIVE_EXT = ("rar", "zip", "7z", "tar", "gz", "bz2", "xz", "tgz", "cab", "arj")

# Only per-file titles (one entry per file in a pack) are tested by extension. A single result is titled
# with the download name, and a name such as "Show.S01E01 - example.com" is not a file.
EXEC_FILE = re.compile(r"\.(%s)$" % "|".join(EXEC_EXT), re.I)
ARCHIVE_FILE = re.compile(r"\.(%s|r\d{2,3}|part\d+\.rar|\d{3})$" % "|".join(ARCHIVE_EXT), re.I)
# Sonarr's own messages: "Caution: Found executable file with extension: .exe",
# "Caution: Found potentially dangerous file with extension: .lnk", "Found archive file, might need to be extracted".
EXEC_MSG = re.compile(r"executable file|dangerous file|extension:\s*'?\.(%s)\b" % "|".join(EXEC_EXT), re.I)
ARCHIVE_MSG = re.compile(r"archive file|extension:\s*'?\.(%s)\b" % "|".join(ARCHIVE_EXT), re.I)
# NotSampleSpecification rejects with exactly "Sample". Its other text, "Unable to determine if file is a
# sample" (no MediaInfo), means the file may be real, so it is an unknown reason and keeps the download.
SAMPLE_MSG = "Sample"
# Reasons that need no import: the library already has this file or a better one.
SWEEP_SAFE_MSG = re.compile(r"\bnot an? (?:[\w-]+ ){0,3}upgrade\b|already imported", re.I)
# Sonarr EpisodeHistoryEventType values.
EVENT_GRABBED = 1
EVENT_IMPORTED = 3
EVENT_FAILED = 4
ALERT_MAX = 3900  # UTF-8 bytes, below ntfy's 4096-byte message limit
# Header entry of a pack (no messages of its own); the per-file entries follow it.
PACK_HEADER = "One or more episodes expected in this release were not imported or missing from the release"

FAKE_NOW = "executable"
FAKE_LATER = ("archive-only", "sample-only")
SWEEP = "not-needed"


def env(name, default=""):
    return os.environ.get(name, default)


def env_int(name, default):
    raw = env(name, str(default))
    if not re.fullmatch(r"\d+", raw.strip()):
        raise ValueError(f"{name} is not a whole number")
    return int(raw)


def log(msg):
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{now} sonarr-queue-guard[{env('GUARD_NAME', 'Sonarr')}]: {msg}", flush=True)


def entries(item):
    """(title, [messages]) pairs from a queue record, the record's own error message included."""
    out = []
    for sm in item.get("statusMessages") or []:
        out.append((str(sm.get("title") or "").strip(), [str(m).strip() for m in sm.get("messages") or []]))
    if item.get("errorMessage"):
        out.append((str(item.get("title") or "").strip(), [str(item["errorMessage"]).strip()]))
    return out


def classify(item):
    """Return (kind, reason): kind is executable, archive-only, sample-only, not-needed or keep.

    Sonarr's shapes: one rejected result is (download title, [errors]); a pack is the PACK_HEADER entry
    with no messages, then one (file name, [errors]) entry per file that was not imported.
    """
    download = str(item.get("title") or "").strip()
    results = [(t, ms) for t, ms in entries(item) if ms]
    if not results:
        return "keep", "no status messages"
    pack = any(t == PACK_HEADER for t, _ in entries(item))

    def per_file(title):
        return pack and title not in (download, PACK_HEADER)

    for title, msgs in results:
        if per_file(title) and EXEC_FILE.search(title):
            return FAKE_NOW, f"executable file {os.path.basename(title)}"
        for m in msgs:
            if EXEC_MSG.search(m):
                return FAKE_NOW, m
    samples, archives, others = [], [], []
    for title, msgs in results:
        if msgs == [SAMPLE_MSG]:  # exactly the Sample rejection; Sample plus another reason is mixed
            samples.append((title, msgs))
        elif any(ARCHIVE_MSG.search(m) for m in msgs) or (per_file(title) and ARCHIVE_FILE.search(title)):
            archives.append((title, msgs))
        else:
            others.append((title, msgs))
    if others:
        # Every message of every other result must be a no-import reason; anything else needs a person.
        if all(SWEEP_SAFE_MSG.search(m) for _, ms in others for m in ms):
            return SWEEP, "; ".join(sorted({m for _, ms in others for m in ms}))
        return "keep", "; ".join(m for _, ms in results for m in ms)[:300] or "unknown reason"
    if archives:
        return "archive-only", "archives and no video file"
    return "sample-only", "only sample video files"


def leftover_files(item):
    """Names of exact-Sample and archive results. In a sweep their episodes may still lack a file."""
    download = str(item.get("title") or "").strip()
    pack = any(t == PACK_HEADER for t, _ in entries(item))
    names = []
    for title, msgs in entries(item):
        per_file = pack and title not in (download, PACK_HEADER)
        if msgs and (msgs == [SAMPLE_MSG] or any(ARCHIVE_MSG.search(m) for m in msgs)
                     or (per_file and ARCHIVE_FILE.search(title))):
            names.append(os.path.basename(title) or title)
    return sorted(set(names))


def parse_time(value):
    if not value:
        return None
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def age_hours(item, now):
    t = parse_time(item.get("added"))
    return None if t is None else (now - t).total_seconds() / 3600


SEEDED_STATES = {"pausedUP", "stoppedUP"}


def torrent_number(torrent, field, minimum=0, maximum=None, whole=False):
    """Read an optional qBittorrent numeric field; malformed values are API errors."""
    if field not in torrent:
        return None
    value = torrent[field]
    if (type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)) or value < minimum
            or (maximum is not None and value > maximum) or (whole and value != int(value))):
        raise ApiError(f"qBittorrent unreadable {field}")
    return value


def completed_hours(torrent, now):
    """Hours since qBittorrent finished the torrent (completion_on), or None when unknown or not done."""
    if not torrent or torrent_number(torrent, "progress", maximum=1) != 1:
        return None
    done = torrent_number(torrent, "completion_on", minimum=-1, whole=True)
    if done is None or done <= 0:
        return None
    try:
        return (now - dt.datetime.fromtimestamp(done, dt.timezone.utc)).total_seconds() / 3600
    except (ValueError, OverflowError, OSError):
        raise ApiError("qBittorrent unreadable completion_on") from None


def seeded(torrent, min_seed_hours):
    if not torrent or torrent_number(torrent, "progress", maximum=1) != 1:
        return False
    seconds = torrent_number(torrent, "seeding_time", whole=True)
    ratio = torrent_number(torrent, "ratio", minimum=-1)
    max_ratio = torrent_number(torrent, "max_ratio", minimum=-2)
    max_minutes = torrent_number(torrent, "max_seeding_time", minimum=-2, whole=True)
    if seconds is not None and seconds >= min_seed_hours * 3600:
        return True
    # stoppedUP/pausedUP also describes a manual stop. The max_* fields contain the effective
    # limits (including global settings); negative limits do not establish a reached limit.
    state = torrent.get("state")
    if state is not None and not isinstance(state, str):
        raise ApiError("qBittorrent unreadable state")
    if state not in SEEDED_STATES:
        return False
    return ((ratio is not None and max_ratio is not None and 0 <= max_ratio <= ratio)
            or (seconds is not None and max_minutes is not None and 0 <= max_minutes * 60 <= seconds))


def clip_text(value, budget):
    encoded = value.encode("utf-8")
    if len(encoded) <= budget:
        return value
    return encoded[:budget - 3].decode("utf-8", "ignore") + "..."


def alert_summary(lines):
    """Preserve whole entries, with the overflow count and full details in the Job log."""
    out, used = [], 0
    for i, line in enumerate(lines):
        more = f"... and {len(lines) - i} more (see Job log)"
        cost = len(line.encode("utf-8")) + 1
        reserve = len(more.encode("utf-8")) + 1 if i < len(lines) - 1 else 0
        if used + cost + reserve > ALERT_MAX:
            out.append(more)
            break
        out.append(line)
        used += cost
    return "\n".join(out)


class Unreachable(Exception):
    pass


class ApiError(Exception):
    pass


class Http:
    """Small JSON client. Tests replace `request`."""

    def __init__(self):
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(self, method, url, headers=None, data=None, timeout=30):
        req = urllib.request.Request(url, method=method, headers=headers or {}, data=data)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as e:
            raise Unreachable(str(getattr(e, "reason", e))) from None


class Guard:
    def __init__(self, http_client, now=None):
        self.http = http_client
        self.now = now or dt.datetime.now(dt.timezone.utc)
        self.sonarr = env("SONARR_URL", "http://sonarr.downloads.svc.cluster.local").rstrip("/")
        self.api = env("SONARR_API", "/api/v3").rstrip("/")
        self.key = env("SONARR_API_KEY")
        self.qbt = env("QBITTORRENT_URL", "http://qbittorrent.downloads.svc.cluster.local").rstrip("/")
        self.dry = env("SONARR_GUARD_DRYRUN", "1") != "0"
        self.unpack_grace = env_int("GUARD_UNPACK_GRACE_HOURS", 6)
        self.sweep_grace = env_int("SWEEP_GRACE_HOURS", 72)
        self.min_seed = env_int("SWEEP_MIN_SEED_HOURS", 72)
        self.max_actions = env_int("GUARD_MAX_ACTIONS", 10)
        self.max_failed = env_int("GUARD_MAX_FAILED", 3)
        self.failed_days = env_int("GUARD_FAILED_DAYS", 30)
        self.qbt_ready = None
        self.report = []
        self.important_report = set()
        self.errors = []

    # --- Sonarr ---
    def sonarr_call(self, method, path, query=None):
        url = f"{self.sonarr}{self.api}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        code, body = self.http.request(method, url, headers={"X-Api-Key": self.key, "Accept": "application/json"})
        if not 200 <= code < 300:
            raise ApiError(f"{method} {path} gave HTTP {code}")
        try:
            return json.loads(body) if body.strip() else None
        except ValueError:
            raise ApiError(f"{method} {path} returned unreadable JSON") from None

    def queue(self):
        records, page = [], 1
        while True:
            data = self.sonarr_call("GET", "/queue", {"page": page, "pageSize": 200, "includeUnknownSeriesItems": "true"})
            total = data.get("totalRecords") if isinstance(data, dict) else None
            if (not isinstance(data, dict) or not isinstance(data.get("records", []), list)
                    or (total is not None and type(total) is not int)
                    or any(not isinstance(r, dict) for r in data.get("records") or [])):
                raise ApiError("queue response unreadable")
            got = data.get("records") or []
            records.extend(got)
            if not got or len(records) >= (total or 0) or page >= 50:
                return records
            page += 1

    def history(self, event, page_size, page=1, **filters):
        """A consistent page of filtered history, or an ApiError."""
        data = self.sonarr_call("GET", "/history", {"eventType": event, "pageSize": page_size,
                                                    "page": page, "sortKey": "date", "sortDirection": "descending",
                                                    **filters})
        if not isinstance(data, dict):
            raise ApiError("history response unreadable")
        total, records = data.get("totalRecords"), data.get("records")
        expected = {EVENT_GRABBED: "grabbed", EVENT_IMPORTED: "downloadFolderImported",
                    EVENT_FAILED: "downloadFailed"}[event]
        if (type(total) is not int or total < 0 or not isinstance(records, list)
                or len(records) != min(page_size, max(0, total - (page - 1) * page_size))
                or any(not isinstance(r, dict) or r.get("eventType") != expected for r in records)):
            raise ApiError("history response missing or inconsistent records")
        if "downloadId" in filters and any(
                not isinstance(r.get("downloadId"), str) or
                r["downloadId"].lower() != filters["downloadId"].lower() for r in records):
            raise ApiError("history has a different download id")
        if "episodeId" in filters and any(r.get("episodeId") != filters["episodeId"] for r in records):
            raise ApiError("history has a different episode id")
        return total, records

    def recent_failed(self, episode_id):
        """Count recent failures, including unreadable dates; None on unreadable history."""
        since = self.now - dt.timedelta(days=self.failed_days)
        count, previous_total = 0, None
        try:
            for page in range(1, 51):
                total, records = self.history(EVENT_FAILED, 100, page, episodeId=episode_id)
                if previous_total is not None and total != previous_total:
                    raise ApiError("failed history changed during pagination")
                previous_total = total
                for record in records:
                    date = parse_time(record.get("date"))
                    count += date is None or date > since
                if count >= self.max_failed or page * 100 >= total:
                    return count
            raise ApiError("failed history exceeds page limit")
        except (ApiError, Unreachable, ValueError) as e:
            self.errors.append(f"failed-download history unreadable: {e}")
            return None

    def imported(self, download_id):
        """Total files imported for one download, or None when unreadable."""
        try:
            total, _ = self.history(EVENT_IMPORTED, 1, downloadId=download_id)
            return total
        except (ApiError, Unreachable, ValueError) as e:
            self.errors.append(f"import history unreadable: {e}")
            return None

    def grabbed(self, download_id):
        """Newest grab (Sonarr uses it for failed-download handling), None if absent or unreadable."""
        try:
            _, records = self.history(EVENT_GRABBED, 1, downloadId=download_id)
            return records[0] if records else None
        except (ApiError, Unreachable, ValueError) as e:
            self.errors.append(f"grab history unreadable: {e}")
            return None

    def redownload_config(self):
        try:
            cfg = self.sonarr_call("GET", "/config/downloadclient")
            if (not isinstance(cfg, dict) or type(cfg.get("autoRedownloadFailed")) is not bool
                    or (cfg["autoRedownloadFailed"] and
                        type(cfg.get("autoRedownloadFailedFromInteractiveSearch")) is not bool)):
                raise ApiError("download client settings unreadable")
            return cfg
        except (ApiError, Unreachable, ValueError) as e:
            self.errors.append(f"Redownload Failed settings unreadable: {e}")
            return None

    def remove(self, queue_id, search):
        self.sonarr_call("DELETE", f"/queue/{queue_id}", {
            "removeFromClient": "true", "blocklist": "true", "skipRedownload": "false" if search else "true"})

    # --- qBittorrent (read-only) ---
    def torrents(self, hashes):
        if self.qbt_ready is None:
            user, pw = env("QBITTORRENT_USERNAME"), env("QBITTORRENT_PASSWORD")
            body = urllib.parse.urlencode({"username": user, "password": pw}).encode()
            try:
                code, text = self.http.request("POST", f"{self.qbt}/api/v2/auth/login", data=body,
                                               headers={"Content-Type": "application/x-www-form-urlencoded"})
            except Unreachable as e:
                raise ApiError(f"qBittorrent unreachable ({e})") from None
            if code != 204 and (code != 200 or text.strip() != "Ok."):
                raise ApiError(f"qBittorrent login failed (HTTP {code})")
            self.qbt_ready = True
        q = urllib.parse.urlencode({"hashes": "|".join(h.lower() for h in hashes)})
        try:
            code, text = self.http.request("GET", f"{self.qbt}/api/v2/torrents/info?{q}")
        except Unreachable as e:
            raise ApiError(f"qBittorrent unreachable ({e})") from None
        if code != 200:
            raise ApiError(f"qBittorrent torrent list failed (HTTP {code})")
        try:
            data = json.loads(text)
            if not isinstance(data, list):
                raise ValueError
            return {t["hash"].lower(): t for t in data}
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ApiError("qBittorrent torrent list unreadable") from None

    # --- decision ---
    def plan(self, records):
        """Group importBlocked records by download and decide. Returns a list of dicts."""
        groups = {}
        for r in records:
            if r.get("trackedDownloadState") != "importBlocked":
                continue
            key = r.get("downloadId") or f"queue-{r.get('id')}"
            groups.setdefault(key, []).append(r)
        plans = []
        for download_id, items in groups.items():
            first = items[0]
            kind, reason = classify(first)
            age = age_hours(first, self.now)
            p = {"id": first.get("id"), "downloadId": download_id, "title": first.get("title") or download_id,
                 "tracked": bool(first.get("downloadId")), "protocol": first.get("protocol"),
                 "kind": kind, "reason": reason, "age": age,
                 "episodes": sorted({i["episodeId"] for i in items if i.get("episodeId")}), "action": "keep",
                 "item": first}
            if kind in (FAKE_NOW, *FAKE_LATER, SWEEP) and not p["tracked"]:
                p["why"] = "no download id; manual review"
            elif kind == FAKE_NOW:
                p["action"] = "fake"
            elif kind in FAKE_LATER:
                # Sonarr's "added" is the grab date, so the unpack grace counts from qBittorrent's
                # completion time instead. Other protocols have no completion time here: kept.
                if p["protocol"] != "torrent":
                    p["why"] = "completion time unknown (not a torrent)"
                else:
                    n = self.imported(download_id)
                    if n is None:
                        p["why"] = "import history unreadable"
                    elif n == 0:
                        p["action"] = "fake-check"
                    else:
                        # Real files imported: a leftover sample or archive, so at most a seeded sweep.
                        kind = p["kind"] = SWEEP
                        p["reason"] = f"{n} files imported, the rest {reason}"
            if p["action"] == "keep" and "why" not in p and kind == SWEEP:
                if p["protocol"] != "torrent":
                    p["why"] = "not a torrent"
                elif age is None:
                    p["why"] = "age unknown"
                elif age < self.sweep_grace:
                    p["why"] = f"{age:.0f} h old, sweep grace {self.sweep_grace} h"
                else:
                    p["action"] = "sweep-check"
            elif p["action"] == "keep" and "why" not in p:
                p["why"] = "reason needs a person"
            plans.append(p)
        checks = [p for p in plans if p["action"] in ("sweep-check", "fake-check")]
        if checks:
            try:
                info = self.torrents([p["downloadId"] for p in checks])
            except ApiError as e:
                # Executables are still handled; the rest waits and the Job fails so the error is seen.
                self.errors.append(str(e))
                for p in checks:
                    p.update(action="keep", why="qBittorrent unreadable")
                return plans
            for p in checks:
                t = info.get(p["downloadId"].lower())
                try:
                    if t is None:
                        p.update(action="keep", why="not in qBittorrent")
                    elif p["action"] == "fake-check":
                        done = completed_hours(t, self.now)
                        if done is not None and done >= self.unpack_grace:
                            p["action"] = "fake"
                        else:
                            why = ("completion time unknown" if done is None else
                                   f"completed {done:.0f} h ago, unpack grace {self.unpack_grace} h")
                            p.update(action="keep", why=why)
                    elif seeded(t, self.min_seed):
                        p["action"] = "sweep"
                    else:
                        p.update(action="keep", why="seeding requirement not met")
                except ApiError as e:
                    self.errors.append(str(e))
                    p.update(action="keep", why=str(e))
        return plans

    def run(self):
        if not self.key:
            raise ApiError("SONARR_API_KEY is empty")
        try:
            records = self.queue()
        except Unreachable as e:
            log(f"Sonarr unreachable ({e}), skipping")
            return 0
        plans = self.plan(records)
        mode = "dry run" if self.dry else "live"
        log(f"{len(records)} queue records, {len(plans)} blocked downloads, {mode}")
        actions = 0
        handled = 0
        failed = 0
        config_read = False
        config = None
        priority = {FAKE_NOW: 0, "archive-only": 1, "sample-only": 1, SWEEP: 2}
        for p in sorted(plans, key=lambda p: priority.get(p["kind"], 3)):
            label = f"{p['title']} [{p['kind']}: {p['reason']}]"
            if p["action"] == "keep":
                log(f"keep {label}: {p.get('why', '')}")
                if not p["tracked"] and p["kind"] != "keep":
                    self.add_report(f"Manual review: {clip_text(p['title'], 160)} (no download id)", important=True)
                continue
            if actions >= self.max_actions:
                log(f"keep {label}: GUARD_MAX_ACTIONS ({self.max_actions}) reached this run")
                self.add_report(f"Not removed (run limit): {clip_text(p['title'], 200)}")
                continue
            # Sonarr removes client data before blocklisting through FailedDownloadService, which
            # throws if the download has no Grabbed event. Verify this for every removal.
            grab = self.grabbed(p["downloadId"]) if p["tracked"] else None
            if grab is None:
                log(f"keep {label}: no verified grab history; manual review")
                self.add_report(f"Manual review: {clip_text(p['title'], 160)} (no verified grab history)",
                                important=True)
                continue
            actions += 1
            search = p["action"] == "fake"
            note = ""
            leftovers = leftover_files(p["item"]) if p["kind"] == SWEEP else []
            if leftovers:
                # A sample or archive may be the only file of an episode the rest of the pack did not cover.
                note = (f"sample/archive-only files {clip_text(', '.join(leftovers), 120)}; "
                        "search those episodes by hand")
            if search:
                counts = [self.recent_failed(e) for e in p["episodes"]]
                if not p["episodes"] or None in counts:
                    search, note = False, "failed-download count unreadable, no new search; search by hand"
                elif max(counts) >= self.max_failed:
                    search, note = False, (f"{max(counts)} failed downloads in {self.failed_days} days, "
                                           "no new search; check by hand")
                else:
                    if not config_read:
                        config = self.redownload_config()
                        config_read = True
                    if config is None:
                        search, note = False, "Redownload Failed settings unreadable; search by hand"
                    elif not config["autoRedownloadFailed"]:
                        search, note = False, "Redownload Failed is off; search by hand"
                    elif not config["autoRedownloadFailedFromInteractiveSearch"]:
                        data = grab.get("data")
                        # Sonarr stores ReleaseSource in the newest grab's Data dictionary.
                        source = data.get("releaseSource", data.get("ReleaseSource")) if isinstance(data, dict) else None
                        if isinstance(source, str) and source.lower() == "interactivesearch":
                            search, note = False, "interactive-search redownload is off; search by hand"
                        elif not isinstance(source, str) or source.lower() not in (
                                "rss", "search", "userinvokedsearch", "releasepush", "unknown"):
                            search, note = False, "grab source unknown; search by hand"
            verb = "remove+blocklist+search" if search else "remove+blocklist"
            if self.dry:
                log(f"dry run, would {verb} {label}{'; ' + note if note else ''}")
                continue
            try:
                self.remove(p["id"], search)
            except (ApiError, Unreachable) as e:
                log(f"remove failed {label}: {e}")
                self.add_report(f"Remove failed: {clip_text(p['title'], 160)} ({clip_text(str(e), 100)})", important=True)
                self.errors.append(f"remove failed for queue item {p['id']}")
                failed += 1
                continue
            handled += 1
            log(f"{verb} {label}{'; ' + note if note else ''}")
            self.add_report(f"{'Fake' if p['action'] == 'fake' else 'Swept'}: "
                            f"{clip_text(p['title'], 160)} ({clip_text(p['reason'], 70)})"
                            f"{', search requested' if search else ''}{'. ' + note if note else ''}",
                            important=bool(note))
        # The guard keeps no state: manual-review and run-limit lines alone would repeat every hour,
        # so a run only sends ntfy when it removed a download or a removal failed.
        if self.report and not self.dry and not (handled or failed):
            log("nothing removed this run, no ntfy (manual-review entries are in this log)")
        elif self.report and not self.dry:
            ordered = sorted(enumerate(self.report), key=lambda pair: pair[0] not in self.important_report)
            self.notify(f"{env('GUARD_NAME', 'Sonarr')} queue guard: {handled} blocked downloads handled",
                        alert_summary([line for _, line in ordered]))
        for e in self.errors:
            log(f"error: {e}")
        return 1 if self.errors else 0

    def add_report(self, line, important=False):
        if important:
            self.important_report.add(len(self.report))
        self.report.append(line)

    def notify(self, title, message):
        headers = {"Title": title, "Tags": "warning"}
        if env("NTFY_TOKEN"):
            headers["Authorization"] = f"Bearer {env('NTFY_TOKEN')}"
        url = f"{env('NTFY_URL', 'http://ntfy.self-hosted.svc.cluster.local:8080').rstrip('/')}/{env('NTFY_TOPIC', 'downloads')}"
        try:
            code, _ = self.http.request("POST", url, headers=headers, data=message.encode(), timeout=15)
        except Unreachable:
            code = 0
        if not 200 <= code < 300:
            self.errors.append(f"ntfy send failed (HTTP {code})" if code else "ntfy send failed (unreachable)")


def main():
    try:
        return Guard(Http()).run()
    except (ApiError, ValueError) as e:
        log(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
