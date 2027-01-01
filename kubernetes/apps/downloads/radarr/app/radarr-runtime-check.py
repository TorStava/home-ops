#!/usr/bin/python3
"""Daily Radarr runtime check: list imported files that look like fake releases. Read-only.

Usage: radarr-runtime-check [--full] [--days N] [--4k] [--no-alert] [--json] [--strict] [--limit N]
                            [--namespace NS] [--radarr-deploy NAME] [--tdarr-deploy NAME]

Layers (a movie is a suspect when any layer flags it):
  1. radarr status: announced/inCinemas (no digital/physical release yet) = "impossible WEB".
  2. ffprobe: real duration of the file vs Radarr's expected `runtime` (TMDB). Radarr's own
     mediaInfo.runTime is never used: it is missing for many real x265 files.
  3. plex: Plex's duration for the item vs the expected runtime (skipped, never fatal, when Plex is
     unreachable or not configured). Items match by file name; title/year only for files ffprobe
     could not read.
Suspect: expected >= 20 min and real < 70% of expected, or expected >= 60 and real < 45 min (ffprobe).
Expected runtime < 20 min is ignored by layers 2 and 3 only (the status layer needs no runtime). By default every layer looks at movies imported
in the last --days (2); a file with no readable import date is checked on every run;
--full checks every movie. Read-only: it never deletes or changes anything.

CONTRACT (container job, e.g. a k3s CronJob; the image needs python3 >= 3.11 and ffprobe):
  command   python3 radarr-runtime-check --json            (add --full for a weekly sweep)
  env       RADARR_URL, RADARR_API_KEY          Radarr API (direct mode, selected by RADARR_URL)
            RADARR_4K_URL, RADARR_4K_API_KEY    second instance, with --4k
            RADARR_PATH_MAP=FROM=TO             when Radarr's movie path differs from this mount
                                                (e.g. /movies=/mnt/data/movies); matches whole path
                                                components only (/movies does not touch /movies4k)
            RADARR_4K_PATH_MAP=FROM=TO          same for the 4k instance [RADARR_PATH_MAP]
            FFPROBE                             ffprobe binary [ffprobe]
            PLEX_URL, PLEX_TOKEN                optional, Plex cross-check; never printed or logged
            NTFY_URL, NTFY_TOPIC [, NTFY_TOKEN] ntfy server and topic for the alert (as in `deliver`);
                                                without NTFY_URL `deliver` is used when installed,
                                                else the alert is skipped
  stdout    table, or with --json one object:
              {"checked": N, "unreadable": N, "unreadable_files": [...], "suspects": [{title, year, instance, file, expected, actual, found:
               {ffprobe|plex: minutes}, sources: [...], reason, size_gb, group, added}],
               "plex": {"status": "ok"|"skipped", "reason": str, "matched": N}}
  alert     one ntfy message listing suspects (title, file, real vs expected minutes, source);
            nothing is sent when there are no suspects and no unreadable files
  exit      0  run finished (suspects or not: the alert is the signal)
            1  suspects found and --strict
            2  any of:
               - Radarr or ffprobe failure (one short "radarr-runtime-check failed: <reason>" alert is sent
                 like the suspect alert, same NTFY/deliver rules, not with --no-alert), a missing RADARR_API_KEY / RADARR_4K_* setting, any unexpected error (the alert names only its
                 class) or a SIGTERM (CronJob deadline, eviction); bad --days/--limit exit 2 with no alert
               - none of the scoped files of one instance with an expected runtime >= 20 min exists at its
                 mapped path (wrong RADARR_PATH_MAP or missing mount; with kubectl every unread file counts)
               - suspects or unreadable files were found but the alert could not be sent (not with --no-alert)
            A Plex failure never changes the exit code.
            Files ffprobe cannot read are never ffprobe suspects; they are counted as "unreadable" and named in "unreadable_files"
            ([{title, year, instance, file}] in JSON; table, stderr), listed on their own line in the ntfy
            alert (an alert is sent for them even with no suspect), and still count in "checked".

Host fallback (for use before the CronJob is deployed or while it is broken; it needs a working k3s API):
without RADARR_URL the tool reaches Radarr's API and ffprobe through kubectl exec (namespace downloads; RADARR_NAMESPACE, RADARR_DEPLOY [radarr],
RADARR_4K_DEPLOY [radarr-4k], TDARR_DEPLOY [tdarr-node], RADARR_KEY_ENV [RADARR__AUTH__APIKEY],
RADARR_PORT [80], FFPROBE [tdarr's bundled ffprobe], KUBECTL). No timer is installed.
"""

import argparse
import datetime
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

FFPROBE_KUBECTL = "/app/Tdarr_Node/assets/app/ffmpeg/linux_x64/ffprobe"
# Tried in the pod, in order, when FFPROBE_KUBECTL (or $FFPROBE) is missing; the tdarr-node image links ffmpeg into /usr/local/bin.
FFPROBE_FALLBACKS = ("/usr/local/bin/ffprobe", "ffprobe")
PRE_RELEASE = {"announced", "tba", "incinemas"}
MIN_EXPECTED = 20
RATIO = 0.70
SHORT_ACTUAL = 45
LONG_EXPECTED = 60
WINDOW_DAYS = 2
ALERT_MAX = 3900  # UTF-8 bytes for the whole alert message; ntfy's limit is 4096


def judge_duration(expected, actual):
    """Duration-only verdict (ffprobe or plex minutes against expected minutes)."""
    if not expected or expected < MIN_EXPECTED or actual is None:
        return None
    if actual < RATIO * expected:
        return f"{actual / expected:.0%} of expected"
    if expected >= LONG_EXPECTED and actual < SHORT_ACTUAL:
        return f"under {SHORT_ACTUAL} min"
    return None


def judge_plex(expected, plex_min):
    """Plex layer: only the 70% rule (Plex durations are for the whole item)."""
    if not expected or expected < MIN_EXPECTED or plex_min is None:
        return None
    if plex_min < RATIO * expected:
        return f"{plex_min / expected:.0%} of expected"
    return None


def parse_date(s):
    try:
        d = datetime.datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def in_window(movie, now, days):
    """True when the movie file was imported within `days` days (days=None: always)."""
    if days is None:
        return True
    added = parse_date((movie.get("movieFile") or {}).get("dateAdded"))
    if added is None:  # missing/unparseable date: check it rather than skip it silently
        return True
    return now - added <= datetime.timedelta(days=days)


def kubectl(*args, stdin=None, timeout=600):
    try:
        r = subprocess.run([os.environ.get("KUBECTL", "kubectl"), "--request-timeout=30s", *args], input=stdin,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("kubectl timed out") from None
    except OSError as e:  # kubectl missing or not executable
        raise RuntimeError(f"kubectl could not run: {type(e).__name__}") from None
    if r.returncode:
        raise RuntimeError(f"kubectl {' '.join(args[:4])} failed: {r.stderr.strip()[:300]}")
    return r.stdout


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: urllib would forward X-Api-Key, X-Plex-Token or Authorization to the target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_json(url, headers, timeout):
    req = urllib.request.Request(url, headers={"Accept": "application/json", **headers})
    with _OPENER.open(req, timeout=timeout) as resp:
        return json.load(resp)


def check_movies(data):
    if not isinstance(data, list) or not all(isinstance(m, dict) for m in data):
        raise RuntimeError("radarr API failed: unexpected reply (not a list of movies)")
    return data


def fetch_movies_direct(url, key):
    try:
        return check_movies(http_json(url.rstrip("/") + "/api/v3/movie", {"X-Api-Key": key}, 120))
    except (OSError, ValueError, http.client.HTTPException) as e:  # URLError, timeout, bad JSON, non-HTTP reply
        what = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
        raise RuntimeError(f"radarr API failed: {what}") from None


def fetch_movies_kubectl(ns, deploy):
    env = os.environ.get("RADARR_KEY_ENV", "RADARR__AUTH__APIKEY")
    port = os.environ.get("RADARR_PORT", "80")
    script = f'curl -fsS -H "X-Api-Key: ${env}" http://localhost:{port}/api/v3/movie'
    try:
        return check_movies(json.loads(kubectl("-n", ns, "exec", f"deploy/{deploy}", "--", "sh", "-c", script)))
    except ValueError:
        raise RuntimeError("radarr API failed: reply is not JSON") from None


def probe_local(paths):
    """Duration in minutes per path (None if unreadable), ffprobe run in this container/host."""
    ffprobe = os.environ.get("FFPROBE", "ffprobe")
    if not shutil.which(ffprobe):
        raise RuntimeError(f"ffprobe not found ({ffprobe})")
    result = {}
    for p in paths:
        try:
            r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                               capture_output=True, text=True, timeout=120)
            result[p] = float(r.stdout.strip()) / 60 if r.returncode == 0 else None
        except (ValueError, OSError, subprocess.SubprocessError):
            result[p] = None
    return result


def probe_kubectl(ns, deploy, paths):
    """Same, one ffprobe per file in one kubectl exec inside the tdarr-node pod."""
    if not paths:
        return {}
    ffprobe = os.environ.get("FFPROBE", FFPROBE_KUBECTL)
    script = ('f=; for c in "$@"; do command -v "$c" >/dev/null 2>&1 && { f=$c; break; }; done; '
              '[ -n "$f" ] || { echo "ffprobe not found" >&2; exit 127; }; '
              'while IFS= read -r p; do '
              'd=$("$f" -v error -show_entries format=duration -of csv=p=0 "$p" 2>/dev/null); '
              'printf "%s\\t%s\\n" "$d" "$p"; done')
    try:
        out = kubectl("-n", ns, "exec", "-i", f"deploy/{deploy}", "--", "sh", "-c", script, "sh", ffprobe, *FFPROBE_FALLBACKS,
                      stdin="\n".join(paths) + "\n", timeout=60 + 5 * len(paths))
    except RuntimeError as e:
        if str(e) == "kubectl timed out":
            raise RuntimeError("ffprobe in pod timed out") from None
        if "ffprobe not found" in str(e):
            raise RuntimeError(f"ffprobe not found in pod ({ffprobe})") from None
        raise
    result = {}
    for line in out.splitlines():
        d, _, p = line.partition("\t")
        try:
            result[p] = float(d) / 60
        except ValueError:
            result[p] = None
    return result


def map_path(path, mapping):
    path = path or ""
    if mapping and "=" in mapping:
        a, b = mapping.split("=", 1)
        a, b = a.rstrip("/"), b.rstrip("/")  # one "/" joins them, whichever side had a trailing slash
        if mapping.split("=", 1)[0] and (path == a or path.startswith(a + "/")):  # whole path components only
            return b + path[len(a):]
    return path


# ---- Plex layer -------------------------------------------------------------------------------

def plex_index(items):
    """Index Plex movie items (metadata dicts, duration in ms) by file basename and by (title, year).

    Returns (by_file, by_title) mapping to minutes. Several versions of one title keep the longest.
    """
    by_file, by_title = {}, {}
    for it in items:
        for media in it.get("Media") or []:
            minutes = (media.get("duration") or 0) / 60000 or None
            if minutes is None:
                continue
            for part in media.get("Part") or []:
                f = os.path.basename(part.get("file") or "")
                if f:
                    by_file[f] = max(minutes, by_file.get(f, 0))
            k = ((it.get("title") or "").lower(), it.get("year"))
            by_title[k] = max(minutes, by_title.get(k, 0))
    return by_file, by_title


def plex_minutes(movie, index, title_ok=True):
    """Plex minutes by file name; by title/year only when `title_ok` (ffprobe gave no reading)."""
    by_file, by_title = index
    mf = movie.get("movieFile") or {}
    f = os.path.basename(mf.get("path") or "")
    if f in by_file:
        return by_file[f]
    if not title_ok:
        return None
    return by_title.get(((movie.get("title") or "").lower(), movie.get("year")))


def fetch_plex(url, token):
    """All Plex movie items. Raises on any failure; messages never carry the URL or token."""
    h = {"X-Plex-Token": token}
    base = url.rstrip("/")
    secs = http_json(base + "/library/sections", h, 20)["MediaContainer"].get("Directory") or []
    items = []
    for sec in secs:
        if sec.get("type") == "movie":
            key = urllib.parse.quote(str(sec["key"]), safe="")
            items += http_json(f"{base}/library/sections/{key}/all?type=1", h, 120)["MediaContainer"].get("Metadata") or []
    return items


def plex_layer(movies, fetch, read=()):
    """Return ({id(movie): minutes}, status dict). `fetch` returns Plex items or raises.
    `read`: ids of movies ffprobe read; those match Plex by file name only."""
    status = {"status": "ok", "reason": "", "matched": 0}
    if not movies:
        return {}, status
    try:
        index = plex_index(fetch())
        found = {}
        for m in movies:
            mins = plex_minutes(m, index, id(m) not in read)
            if mins is not None:
                found[id(m)] = mins
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException) as e:
        status.update(status="skipped", reason=type(e).__name__ if not isinstance(e, urllib.error.HTTPError)
                      else f"HTTP {e.code}")
        return {}, status
    status["matched"] = len(found)
    return found, status


# ---- rows ------------------------------------------------------------------------------------

def collect(movies, durations, mapping, plex=None):
    """Suspect rows. durations: {mapped path: minutes}, plex: {id(movie): minutes}. A movie flagged by
    several layers is one row listing every source."""
    rows = []
    plex = plex or {}
    for m in movies:
        mf = m.get("movieFile")
        if not m.get("hasFile") or not mf:
            continue
        path = map_path(mf.get("path", ""), mapping)
        expected = m.get("runtime")
        found, sources, reasons = {}, [], []
        status = str(m.get("status") or "").lower()
        if status in PRE_RELEASE:
            sources.append("radarr-status")
            reasons.append("impossible WEB")
        actual = durations.get(path)
        r = judge_duration(expected, actual)
        if r:
            sources.append("ffprobe")
            reasons.append(r)
        if actual is not None:
            found["ffprobe"] = round(actual)
        pm = plex.get(id(m))
        r = judge_plex(expected, pm)
        if r:
            sources.append("plex")
            reasons.append(r)
            found["plex"] = round(pm)
        if not sources:
            continue
        real = found.get("ffprobe", found.get("plex"))
        rows.append({"title": m.get("title", "?"), "year": m.get("year"), "file": os.path.basename(path),
                     "expected": expected, "actual": real, "found": found, "sources": sources,
                     "size_gb": round(mf.get("size", 0) / 1e9, 2), "group": mf.get("releaseGroup") or "-",
                     "added": (mf.get("dateAdded") or "")[:10], "reason": "; ".join(dict.fromkeys(reasons))})
    return rows


def sort_rows(rows):
    rows.sort(key=lambda r: ("radarr-status" not in r["sources"], r["actual"] or 0))


def table(rows):
    head = ["title", "file", "expected", "actual", "size", "group", "added", "source", "why"]
    body = [[f"{r['title']} ({r['year']})", r["file"], str(r["expected"]), "?" if r["actual"] is None else str(r["actual"]),
             f"{r['size_gb']} GB", r["group"], r["added"], "+".join(r["sources"]), r["reason"]] for r in rows]
    widths = [max(len(x[i]) for x in [head] + body) for i in range(len(head))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(line, widths)).rstrip() for line in [head] + body)


def unreadable_line(unread):
    return "ffprobe could not read: " + ", ".join(f"{u['title']} ({u['year']}): {u['file']}" for u in unread)


def _clip(parts, budget, sep):
    """Join `parts` within `budget` UTF-8 bytes; the rest becomes '... and N more'."""
    out, used = [], 0
    for i, part in enumerate(parts):
        more = f"... and {len(parts) - i} more"
        cost = len(part.encode()) + len(sep.encode())
        if used + cost > budget - (len(more.encode()) + len(sep.encode()) if i < len(parts) - 1 else 0):
            out.append(more)
            break
        out.append(part)
        used += cost
    return out


def alert_text(rows, unread=()):
    """(title, message) for the one ntfy alert; None when there are no suspects and no unreadable files.
    The whole message stays within ALERT_MAX UTF-8 bytes (ntfy turns bigger ones into attachments)."""
    if not rows and not unread:
        return None
    suspect_lines = []
    for r in rows:
        src = "+".join(r["sources"])
        if r["sources"] == ["radarr-status"] or not r["expected"] or r["expected"] < MIN_EXPECTED:
            suspect_lines.append(f"{r['title']} ({r['year']}): {r['file']}, impossible WEB [{src}]")
            continue
        real = ", ".join(f"{k} {v}" for k, v in r["found"].items()) or ("?" if r["actual"] is None else str(r["actual"]))
        suspect_lines.append(f"{r['title']} ({r['year']}): {r['file']}, real {real} / expected {r['expected']} min [{src}]")
    footer = "Read-only check, nothing was deleted."
    budget = ALERT_MAX - len(footer.encode()) - 1
    unread_names = [f"{u['title']} ({u['year']}): {u['file']}" for u in unread]
    # suspects get up to 2/3 of the budget when both parts exist; unreadable names the rest (and any unused share)
    s_budget = budget if not unread_names else budget * 2 // 3
    lines = _clip(suspect_lines, s_budget, "\n")
    left = budget - sum(len(x.encode()) + 1 for x in lines)
    if unread_names:
        prefix = "ffprobe could not read: "
        names = _clip(unread_names, left - len(prefix.encode()) - 1, ", ")
        lines.append(prefix + ", ".join(names))
    lines.append(footer)
    title = f"Radarr: {len(rows)} suspect file(s)" + (f", {len(unread)} unreadable" if unread else "")
    return title, "\n".join(lines)


def send_alert(title, message):
    """Send the alert; True when it was delivered, False (reason on stderr) when not."""
    base = os.environ.get("NTFY_URL")
    if base:
        if not os.environ.get("NTFY_TOPIC"):
            print("radarr-runtime-check: NTFY_URL is set but NTFY_TOPIC is not: alert not sent", file=sys.stderr)
            return False
        url = base.rstrip("/") + "/" + os.environ["NTFY_TOPIC"]
        headers = {"Title": title.encode("ascii", "replace").decode()}
        if os.environ.get("NTFY_TOKEN"):
            headers["Authorization"] = "Bearer " + os.environ["NTFY_TOKEN"]
        try:
            _OPENER.open(urllib.request.Request(url, data=message.encode(), headers=headers), timeout=20).close()
            return True
        except (OSError, http.client.HTTPException, ValueError) as e:
            print(f"radarr-runtime-check: ntfy alert failed: "
                  f"{f'HTTP {e.code}' if isinstance(e, urllib.error.HTTPError) else type(e).__name__}", file=sys.stderr)
            return False
    if shutil.which("deliver"):
        if subprocess.run(["deliver", "--push-only", "--title", title, "--message", message], check=False).returncode == 0:
            return True
        print("radarr-runtime-check: deliver failed: alert not sent", file=sys.stderr)
        return False
    print("radarr-runtime-check: no NTFY_URL and no deliver: alert not sent", file=sys.stderr)
    return False


def main():
    return main_args(None)


def main_args(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true", help="check every movie, not only recent imports")
    ap.add_argument("--days", type=int, default=WINDOW_DAYS, help="import window in days (default 2)")
    ap.add_argument("--4k", dest="fourk", action="store_true", help="also check radarr-4k")
    ap.add_argument("--no-alert", action="store_true", help="print only, no ntfy alert")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a table")
    ap.add_argument("--strict", action="store_true", help="exit 1 when suspects are found")
    ap.add_argument("--limit", type=int, default=0, help="check only the first N files (testing)")
    ap.add_argument("--namespace", default=os.environ.get("RADARR_NAMESPACE", "downloads"))
    ap.add_argument("--radarr-deploy", default=os.environ.get("RADARR_DEPLOY", "radarr"))
    ap.add_argument("--tdarr-deploy", default=os.environ.get("TDARR_DEPLOY", "tdarr-node"))
    args = ap.parse_args(argv)
    if args.limit < 0:
        ap.error("--limit must be >= 0")
    if args.days < 1:
        ap.error("--days must be >= 1")
    def on_term(signum, frame):  # CronJob deadline/eviction: alert instead of stopping silently
        raise RuntimeError("terminated (SIGTERM)")
    old_term = signal.signal(signal.SIGTERM, on_term)
    try:
        return run(args)
    except (RuntimeError, ValueError, subprocess.SubprocessError) as e:
        reason = str(e)
    except Exception as e:  # unexpected: class name only, never a URL or token
        reason = f"unexpected {type(e).__name__}"
    finally:
        signal.signal(signal.SIGTERM, old_term)
    print(f"radarr-runtime-check: {reason}", file=sys.stderr)
    if not args.no_alert:  # an unattended job must not stop guarding silently
        send_alert("Radarr runtime check failed", f"radarr-runtime-check failed: {reason[:500]}")
    return 2


def run(args):
    direct = bool(os.environ.get("RADARR_URL"))
    instances = []  # (name, fetch)
    if direct:
        if not os.environ.get("RADARR_API_KEY"):
            raise RuntimeError("RADARR_URL is set but RADARR_API_KEY is not")
        instances.append(("radarr", lambda: fetch_movies_direct(os.environ["RADARR_URL"], os.environ["RADARR_API_KEY"])))
        if args.fourk:
            if not (os.environ.get("RADARR_4K_URL") and os.environ.get("RADARR_4K_API_KEY")):
                raise RuntimeError("--4k needs RADARR_4K_URL and RADARR_4K_API_KEY")
            instances.append(("radarr-4k", lambda: fetch_movies_direct(os.environ["RADARR_4K_URL"],
                                                                      os.environ["RADARR_4K_API_KEY"])))
    else:
        for d in [args.radarr_deploy] + ([os.environ.get("RADARR_4K_DEPLOY", "radarr-4k")] if args.fourk else []):
            instances.append((d, lambda d=d: fetch_movies_kubectl(args.namespace, d)))
    mapping = os.environ.get("RADARR_PATH_MAP", "")
    maps = {n: mapping for n, _ in instances}
    if args.fourk and "RADARR_4K_PATH_MAP" in os.environ:
        maps[instances[1][0]] = os.environ["RADARR_4K_PATH_MAP"]
    days = None if args.full else args.days
    now = datetime.datetime.now(datetime.timezone.utc)
    rows, checked, scoped_all = [], 0, []
    unreadable = eligible = 0  # ffprobe gave no duration / files with expected >= MIN_EXPECTED
    unread = []  # eligible files ffprobe could not read, named in JSON, stderr and the alert
    blind = []  # instances where ffprobe read none of its eligible files
    for name, fetch in instances:
        movies = [m for m in fetch() if m.get("hasFile") and m.get("movieFile")]
        scoped = [m for m in movies if in_window(m, now, days)]
        if args.limit:
            scoped = scoped[:args.limit]
        checked += len(scoped)
        mapping = maps[name]
        paths = [map_path(m["movieFile"].get("path", ""), mapping) for m in scoped]
        durations = probe_local(paths) if direct else probe_kubectl(args.namespace, args.tdarr_deploy, paths)
        inst_elig = inst_unread = inst_missing = 0
        for m, p in zip(scoped, paths):
            if (m.get("runtime") or 0) >= MIN_EXPECTED:
                inst_elig += 1
                if durations.get(p) is None:
                    inst_unread += 1
                    if not direct or not os.path.exists(p):  # exists but unreadable: not a mount problem
                        inst_missing += 1
                    unread.append({"title": m.get("title", "?"), "year": m.get("year"), "instance": name,
                                   "file": os.path.basename(p)})
        eligible += inst_elig
        unreadable += inst_unread
        if inst_elig and inst_missing == inst_elig:
            blind.append(name)
        scoped_all.append((name, scoped, durations))
    # Plex layer needs only the scoped movies and the ffprobe readings; then one collect() per instance.
    plex_url, plex_token = os.environ.get("PLEX_URL"), os.environ.get("PLEX_TOKEN")
    plex_found = {}
    if not (plex_url and plex_token):
        plex_status = {"status": "skipped", "reason": "PLEX_URL/PLEX_TOKEN not set", "matched": 0}
    else:
        all_scoped = [m for _, scoped, _ in scoped_all for m in scoped]
        read = {id(m) for n, scoped, durs in scoped_all for m in scoped
                if durs.get(map_path((m.get("movieFile") or {}).get("path", ""), maps[n])) is not None}
        plex_found, plex_status = plex_layer(all_scoped, lambda: fetch_plex(plex_url, plex_token), read)
    for name, scoped, durations in scoped_all:
        found = collect(scoped, durations, maps[name], plex_found)  # every layer looks at the window (--full: all)
        for r in found:
            r["instance"] = name
        rows += found
    sort_rows(rows)
    if args.json:
        print(json.dumps({"checked": checked, "unreadable": unreadable, "unreadable_files": unread, "suspects": rows, "plex": plex_status}, indent=1))
    else:
        print(table(rows) if rows else f"no suspects ({checked} file(s) checked)")
        if unreadable:
            print(f"ffprobe could not read {unreadable} of {eligible} file(s)")
            for u in unread:
                print(f"  {u['instance']}: {u['title']} ({u['year']}): {u['file']}")
        if plex_status["status"] == "skipped":
            print(f"plex check skipped: {plex_status['reason']}")
    if unread:
        print(f"radarr-runtime-check: {unreadable_line(unread)}", file=sys.stderr)
    msg = alert_text(rows, unread)
    alert_failed = bool(msg and not args.no_alert and not send_alert(*msg))
    if blind:
        print(f"radarr-runtime-check: ffprobe could not read any file of {', '.join(blind)} (check RADARR_PATH_MAP and the media mount)",
              file=sys.stderr)
        return 2
    if alert_failed:
        return 2
    return 1 if rows and args.strict else 0


if __name__ == "__main__":
    sys.exit(main())
