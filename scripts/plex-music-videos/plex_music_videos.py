#!/usr/bin/env python3
"""Mirror single music videos into Plex with hardlinks.

  run     --data DIR --plex URL --mode dry-run|pilot|apply   plan, report, link, prune
  posters --data DIR --plex URL                              artist posters, then scan the library

Two views are built from the same files (originals are never touched):

* a TV Shows mirror (`_plex/music-videos`): artist = show, release year = season,
  video = episode. Titles come from `.nfo` files (Plex NFO Series agent);
* a "global music videos" folder (`_plex/music-videos-global`): a video whose artist+title
  matches a track in Plex's music library is also linked there, flat, as `Artist - Title.ext` (names from the
  track). Plex shows it under the artist's Extras; no button appears on the song itself.

Stdlib only; `posters` reuses plex_courses.py (ffmpeg needed).
"""
import argparse
import collections
import fnmatch
import fcntl
import importlib.util
import json
import os
import re
import shutil
import stat
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))


def _load_courses():
    for p in (os.path.join(HERE, "plex_courses.py"), os.path.join(HERE, "..", "plex-courses", "plex_courses.py")):
        if os.path.exists(p):
            spec = importlib.util.spec_from_file_location("plex_courses", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise SystemExit("plex_courses.py not found next to this script")


pc = _load_courses()

# Paths below are relative to --data (the tank/data dataset).
MIRROR = "_plex/music-videos"
GLOBAL = "_plex/music-videos-global"
REPORT = "_plex/music-videos-report"
OVERRIDES = "_plex/music-videos-overrides.tsv"
MARKER = ".plex-music-videos-mirror"
STATE = ".plex-music-videos-state.tsv"
HIDDEN = "_plex/music-videos-hidden.tsv"
TA_LIST = "_plex/music-videos-tubearchivist.txt"
TA_SOURCE = "youtube"  # Tube Archivist media folder on the data dataset: <channel id>/<video id>.mp4
RUNNING = "_plex/.music-videos.running"  # present while a run changes the mirrors; left behind by a crash or a refused apply
UNKNOWN_SEASON = 9999
UNKNOWN_TITLE = "Unknown year"
SAMPLES = 15
LOCK = "_plex/.music-videos.lock"
MIN_FILES_FOR_PRUNE_GUARD = 20
MAX_PRUNE_SHARE = 0.25
MAX_DELETE_SHARE = 0.10   # share of a mirror's links that may vanish at once and still count as "deleted in Plex"
DELETE_HANDFUL = 5        # a normal handful of deletions is always fine
SMALL_MIRROR = 40         # in a mirror this small, one whole artist may vanish


# --- sources: a folder of videos and the function that reads artist/title/year from one of its files ---

def parse_filename(rel, stem, known=None):
    """Artist/title/year from a file name (and its folder). Returns (artist, title, year) or raises ValueError(reason)."""
    return parse_name(stem, os.path.basename(os.path.dirname(rel)), known)


class Source:
    """A folder of videos under --data and the function that turns one of its files into artist/title/year."""

    def __init__(self, rel, parse=parse_filename):
        self.rel, self.parse = rel, parse


SOURCES = [
    Source("music-videos/Music Video Collection"),
    Source("music-videos/Music Video Collection 2"),
    # Tube Archivist is added per run (only its selected videos), see ta_source()
]

# --- name parsing ------------------------------------------------------------------------------------

JUNKWORDS = {"official", "video", "music", "hd", "hq", "4k", "uhd", "1080p", "720p", "480p", "remaster", "remastered",
             "lyric", "lyrics", "audio", "mv", "clip", "explicit", "clean", "upscaled", "ai", "version", "dvd", "vevo",
             "full", "original", "high", "quality", "promo", "the", "and", "new", "stereo", "hd remaster"}
TAGS = re.compile(r"[({\[]?\s*\b(\d{3,4}x\d{3,4}[pi]?|dd\+?p?\d(?:\.\d)?|2160p|1080[pi]|720[pi]|576[pi]|480[pi]|4k|hdtv|dvdrip|bdrip|brrip|webrip|web-dl|xvid|divx|x264|x265|"
                  r"h\.?264|h\.?265|hevc|aac|ac3|dts|bluray|blu-ray|uhd|pal|ntsc|vhsrip|720|1080)\b.*$", re.I)
YEAR_PAREN = re.compile(r"[(\[]\s*((?:19[4-9]|20[0-3])\d)\s*[)\]]")
YEAR_END = re.compile(r"(?:^|[\s.])((?:19[4-9]|20[0-3])\d)\s*$")
FEAT = re.compile(r"\s*[(\[]?\s*\b(?:feat|ft|featuring)\b\.?\s.*$", re.I)
SEP = re.compile(r"\s+[-–—]\s+")
ASYM_SEP = re.compile(r"(?<=\S)-\s+|\s+-(?=\S)")  # "Enigma- Title": one hyphen with a space on one side only
SQUIGGLE = re.compile(r"\s*~[^~]*~\s*")  # "~iLL~" release-group marks
GENERIC_DIR = re.compile(r"^(music videos?|videos?|unsorted|various.*|misc.*|new|mv|clips?)$", re.I)
KEEP_PAREN = re.compile(r"\b(live|acoustic|remix|mix|demo|unplugged|version|edit|instrumental|cover|reprise)\b", re.I)


def _paren_groups(s):
    def drop(m):
        inner = m.group(1).strip()
        words = re.findall(r"[\w']+", inner.lower())
        if words and all(w in JUNKWORDS or re.fullmatch(r"\d{4}", w) for w in words):
            return " "
        if not m.group(0).startswith("[") and not words:
            return " "
        return m.group(0) if m.group(0).startswith("(") else " "  # [..] is almost always tags
    return re.sub(r"[(\[]([^()\[\]]*)[)\]]", drop, s)


def _hyphen_split(s):
    """(artist, title, guessed) around a single hyphen without spaces on both sides, or None when it is ambiguous.

    `guessed` is True for every split here ("50 Cent-Title", "Enigma- Title", "Song -Live"): the caller must
    confirm the artist in Plex, because "Olivia Newton-John Physical" and "Take On Me -Remix" have the same shape.

    "Enigma- Title" and "50 Cent-Title" split; "Abba-Waterloo", "Jay-Z Empire State" and "N-Trance Set You Free"
    do not (a one-word name, or a short or numeric word next to the hyphen, may be part of the artist's name).
    """
    parts = ASYM_SEP.split(s)
    if len(parts) == 2 and s.count("-") == 1:
        return (parts[0], parts[1], True) if all(p.strip() for p in parts) else None
    if s.count("-") != 1 or " " not in s:
        return None
    left, right = s.split("-")
    lw, rw = left.split(), right.split()
    if not lw or not rw or len(lw[-1]) < 3 or len(rw[0]) < 2 or lw[-1].isdigit() or rw[0].isdigit():
        return None
    return left, right, True


def _cut_tags(s):
    """Cut at the first release tag (720p, x264 ...), but close a "(Live Aid 720p)" group first so its title survives."""
    pairs = {"(": ")", "[": "]", "{": "}"}

    def repl(m):
        stack = []
        for i, c in enumerate(m.string[:m.start()]):
            if c in pairs:
                stack.append((c, i))
            elif stack and pairs[stack[-1][0]] == c:
                stack.pop()
        if stack and KEEP_PAREN.search(m.string[stack[0][1]:m.start()]):
            return "".join(pairs[c] for c, _ in reversed(stack))
        return ""
    return re.sub(r"[\s,;:-]+([)\]}])", r"\1", TAGS.sub(repl, s, count=1))


def _balance(s):
    """Cut at the first bracket that never closes and drop closers that never opened."""
    pairs = {"(": ")", "[": "]", "{": "}"}
    stack, drop, cut = [], set(), None
    for i, c in enumerate(s):
        if c in pairs:
            stack.append((c, i))
        elif c in pairs.values():
            if stack and pairs[stack[-1][0]] == c:
                stack.pop()
            else:
                drop.add(i)
    if stack:
        cut = stack[0][1]
    s = "".join(c for i, c in enumerate(s[:cut]) if i not in drop)
    return re.sub(r"\s+", " ", s).strip(" -_.~")


def parse_name(stem, parent="", known=None):
    """Raises ValueError with the reason when no artist and title can be read.

    `known`: set of norm()ed artist names Plex has. With a set, a hyphen split ("Artist-Title", "Artist- Title") is kept only when the left side is in it; without one (None) the split is trusted.
    """
    s = stem
    if " " not in s.strip():
        s = s.replace(".", " ")  # scene style: Artist.Name.-.Title
    s = s.replace("_", " ")
    s = re.sub(r"\s+", " ", s).strip()
    year = None
    m = YEAR_PAREN.search(s)
    if m:
        year = int(m.group(1))
        s = (s[:m.start()] + " " + s[m.end():]).strip()
    s = SQUIGGLE.sub(" ", s)
    s = _cut_tags(s)
    s = _paren_groups(s)
    s = re.sub(r"\s+", " ", s).strip(" -_.~")
    s = re.sub(r"^\d{1,3}\s*[-.)]\s+", "", s)  # track number
    m = YEAR_END.search(s)
    if m and year is None:
        rest = s[:m.start()].strip(" -.")
        if len(SEP.split(rest, maxsplit=1)) == 2 and SEP.split(rest, maxsplit=1)[1].strip():  # "Prince - 1999" keeps its title
            year, s = int(m.group(1)), rest
    parts = SEP.split(s, maxsplit=1)
    if len(parts) == 2:
        artist, title = parts
    else:
        p = re.sub(r"\s+", " ", parent.replace("_", " ")).strip()
        if p and not GENERIC_DIR.match(p):
            artist, title = p, s
        else:
            parts = _hyphen_split(s)
            if not parts:
                raise ValueError("no 'Artist - Title' in the name and no artist folder")
            artist, title, guessed = parts
            if guessed and known is not None and norm(_balance(FEAT.sub("", artist))) not in known:
                raise ValueError("hyphen split is a guess, artist not in Plex")
    artist, title = _balance(artist), _balance(title)
    artist = FEAT.sub("", artist).strip(" -_.~")
    title = re.sub(r"\s+", " ", title).strip(" -_.~")
    if not artist or not title:
        raise ValueError("artist or title is empty")
    return artist, title, year


def fsname(s):
    s = s.replace("/", "-")
    s = re.sub(r"[<>:\"\\|?*\x00-\x1f]", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" .")
    return s or "Unknown"


def norm(s, title=False):
    """Comparison key: no accents, case, punctuation, 'the', feat. credits, or junk brackets."""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("&", " and ")
    s = FEAT.sub("", s)
    if title:
        s = re.sub(r"[(\[]([^()\[\]]*)[)\]]", lambda m: m.group(0) if KEEP_PAREN.search(m.group(1)) else " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    s = re.sub(r"^the ", "", s)
    return s


# --- overrides ---------------------------------------------------------------------------------------

OVERRIDE_TEMPLATE = """# Overrides for the music video mirror. Edit this file on the NAS; the next run (nightly, or
# `task kubernetes:plex-music-videos MODE=...`) applies it. One rule per line, fields separated by TABs:
#
#   <source path, or a glob>  <TAB>  skip
#   <source path, or a glob>  <TAB>  artist=...  <TAB>  title=...  <TAB>  year=1999   (any of the three)
#
# The source path is the one in the report (unparsed.tsv, proposed.tsv), relative to the data dataset.
# `year=` (empty or `none`) means unknown year. `*` in a glob also matches `/`. Later lines win.
# Example (delete the leading # to use it):
#
# music-videos/Music Video Collection/weird.name.avi<TAB>artist=Some Artist<TAB>title=Some Song<TAB>year=1987
# music-videos/Music Video Collection 2/Karaoke*<TAB>skip
"""


def load_overrides(path):
    """Returns (rules, problems); rules = [(glob, {'skip':True} | {'artist':..,'title':..,'year':int|None})]."""
    rules, problems = [], []
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return rules, problems
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = line.split("\t")
        pat, fields, bad = cols[0].strip(), {}, None
        for c in cols[1:]:
            c = c.strip()
            if not c:
                continue
            if c == "skip":
                fields["skip"] = True
            elif "=" in c and c.split("=", 1)[0] in ("artist", "title", "year"):
                k, v = c.split("=", 1)
                v = v.strip()
                if k == "year":
                    if v.lower() in ("", "none", "unknown"):
                        fields[k] = None
                    elif re.fullmatch(r"\d{4}", v):
                        fields[k] = int(v)
                    else:
                        bad = f"year must be 4 digits or 'none': {v!r}"
                elif v:
                    fields[k] = v
                else:
                    bad = f"{k}= is empty"
            else:
                bad = f"unknown field {c!r}"
        if bad or not pat or not fields:
            problems.append(f"line {n} ignored: {bad or 'needs a path and skip/artist/title/year (separate fields with TABs)'}")
        else:
            rules.append((pat, fields))
    return rules, problems


def match_override(rules, src):
    out = {}
    for pat, fields in rules:
        if src == pat or fnmatch.fnmatchcase(src, pat):
            out.update(fields)
    return out


# --- planning ----------------------------------------------------------------------------------------

class State:
    """Episode numbers that never change: (artist key, season, source path) -> episode, and artist folder names."""

    def __init__(self):
        self.eps, self.names = {}, {}
        self.links = {}  # (kind "M"|"G", target) -> (source path, source inode): links the last full apply left in place

    @classmethod
    def load(cls, path):
        st = cls()
        try:
            for line in open(path, encoding="utf-8"):
                f = line.rstrip("\n").split("\t")
                if f[0] == "A" and len(f) == 3:
                    st.names[f[1]] = _unesc(f[2])
                elif f[0] == "E" and len(f) == 5:
                    st.eps[(f[1], int(f[2]), _unesc(f[3]))] = int(f[4])
                elif f[0] == "L" and len(f) == 5 and f[1] in ("M", "G"):
                    st.links[(f[1], _unesc(f[2]))] = (_unesc(f[3]), int(f[4]))
        except FileNotFoundError:
            pass
        return st

    def copy(self):
        c = State()
        c.eps, c.names, c.links = dict(self.eps), dict(self.names), dict(self.links)
        return c

    def save(self, path):
        lines = [f"A\t{k}\t{pc.esc(v)}\n" for k, v in sorted(self.names.items())]
        lines += [f"E\t{a}\t{s}\t{pc.esc(src)}\t{e}\n" for (a, s, src), e in sorted(self.eps.items())]
        lines += [f"L\t{k}\t{pc.esc(t)}\t{pc.esc(src)}\t{ino}\n" for (k, t), (src, ino) in sorted(self.links.items())]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        os.replace(tmp, path)

    def episode(self, akey, season, src):
        k = (akey, season, src)
        if k not in self.eps:
            self.eps[k] = 1 + max([e for (a, s, _), e in self.eps.items() if a == akey and s == season], default=0)
        return self.eps[k]


def _unesc(s):
    """Undo pc.esc in one pass (a chain of replaces gets `\\\\t` wrong)."""
    return re.sub(r"\\(.)", lambda m: {"t": "\t", "n": "\n"}.get(m.group(1), m.group(1)), s)


def season_of(year):
    return year if year and 1940 <= year <= date.today().year + 1 else UNKNOWN_SEASON


def ep_rel(artist_dir, season, ep, ext):
    return f"{artist_dir}/Season {season:04d}/s{season:04d}e{ep:03d}{ext}"


def build_plan(files, sources, rules, state, tracks=None, artists=None):
    """files: data-relative video paths. Returns a dict with entries, unparsed, skipped and the updated state.

    An entry: src, artist, title, year, season, ep, target, origin (parsed|override), tracks (matched Plex tracks).
    """
    state = state.copy()
    entries, unparsed, skipped = [], [], []
    # artists Plex has: a bare-hyphen name split is a guess that only these confirm
    known = {norm(a) for t in tracks or [] for a in (t["artist"], t["orig_artist"]) if a}
    known |= set(artists or {})
    known.discard("")
    for src in sorted(files):
        source = next(s for s in sources if src.startswith(s.rel + "/"))
        ov = match_override(rules, src)
        if ov.get("skip"):
            skipped.append(src)
            continue
        stem = os.path.splitext(os.path.basename(src))[0]
        try:
            artist, title, year = source.parse(src[len(source.rel) + 1:], stem, known)
            origin = "parsed"
        except ValueError as err:
            if not ("artist" in ov and "title" in ov):
                unparsed.append((src, str(err)))
                continue
            artist, title, year, origin = None, None, None, "override"
        if ov:
            artist, title = ov.get("artist", artist), ov.get("title", title)
            year = ov["year"] if "year" in ov else year
            origin = "override"
        if not artist or not title:
            unparsed.append((src, "override needs both artist and title here"))
            continue
        entries.append({"src": src, "artist": artist, "title": title, "year": year,
                        "season": season_of(year), "origin": origin, "tracks": [],
                        "artist_override": "artist" in ov})
    # one name per artist, fixed the first time it is seen; an `artist=` override replaces it
    spell = collections.defaultdict(collections.Counter)
    forced = collections.defaultdict(collections.Counter)
    for e in entries:
        k = norm(e["artist"]) or e["artist"].lower()
        spell[k][e["artist"]] += 1
        if e["artist_override"]:
            forced[k][e["artist"]] += 1
    for akey, c in spell.items():
        pick = lambda c: sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        if akey in forced:
            state.names[akey] = pick(forced[akey])
        elif akey not in state.names:
            state.names[akey] = pick(c)
    for e in entries:
        e["akey"] = norm(e["artist"]) or e["artist"].lower()
        e["artist_name"] = state.names[e["akey"]]
        e["artist_dir"] = fsname(e["artist_name"])
    for e in sorted(entries, key=lambda e: (e["akey"], e["season"], pc.natkey(e["title"]), e["src"])):
        e["ep"] = state.episode(e["akey"], e["season"], e["src"])
        e["target"] = ep_rel(e["artist_dir"], e["season"], e["ep"], os.path.splitext(e["src"])[1].lower())
    # two artist keys can share a folder name after fsname(): refuse to merge them silently
    dirs = collections.defaultdict(set)
    for e in entries:
        dirs[e["artist_dir"].lower()].add(e["akey"])
    for d, keys in dirs.items():
        if len(keys) > 1:
            for e in entries:
                if e["artist_dir"].lower() == d:
                    e["artist_dir"] = fsname(f"{e['artist_dir']} ({e['akey']})")
                    e["target"] = ep_rel(e["artist_dir"], e["season"], e["ep"], os.path.splitext(e["src"])[1].lower())
    if tracks is not None:
        index = collections.defaultdict(list)
        for t in tracks:
            for a in {t["artist"], t["orig_artist"]} - {""}:
                index[(norm(a), norm(t["title"], True))].append(t)
        for e in entries:
            e["tracks"] = index.get((norm(e["artist"]), norm(e["title"], True)), [])
            e["global"], e["global_reason"] = global_why(e, artists)
    return {"entries": entries, "unparsed": unparsed, "skipped": skipped, "state": state}


VARIOUS = {"various artists", "various", "va", "compilation"}


def global_why(e, artists):
    """(link, reason): the link (artist name, title, artist key to refresh), and why there is none (None when there is one).

    Named after the performer only: a track whose album artist is the performer wins, else the performer's
    own artist page in the music library (`artists`: norm name -> (name, key)). Never after another album
    artist (a duet, a compilation): without either there is no link.
    """
    if not e["tracks"]:
        return None, "no track in Plex"
    me = norm(e["artist"])
    if me in VARIOUS:
        return None, "the video's artist is a compilation name"
    best = lambda ts: min(ts, key=lambda t: (t["artist_key"], t["title"], t["stem"]))
    own = [t for t in e["tracks"] if norm(t["artist"]) == me]
    if own:
        t = best(own)
        return (t["artist"], t["title"], t["artist_key"]), None
    page = (artists or {}).get(me)
    if page:
        return (page[0], best(e["tracks"])["title"], page[1]), None
    return None, "no track with the performer as album artist, and no artist page for the performer"


def global_links(entries):
    """target (relative to GLOBAL) -> (source, artist key to refresh). The first video wins a name.

    Flat `Artist - Title.ext` (see global_why; Plex shows it under the artist's Extras).
    One link per video, even when several tracks (albums) match it: the first track by artist key decides.
    """
    out, clashes = {}, []
    for e in entries:
        if not e.get("global"):
            continue
        name, title, key = e["global"]
        ext = os.path.splitext(e["src"])[1].lower()
        tgt = f"{fsname(name)} - {fsname(title)}{ext}"
        if tgt in out and out[tgt][0] != e["src"]:
            clashes.append((e["src"], tgt))
        else:
            out[tgt] = (e["src"], key)
    return out, clashes


def pick_pilot(entries, n=5):
    """n matched videos by different artists; one with an unknown year if there is one."""
    cand = sorted((e for e in entries if e.get("global")), key=lambda e: (e["akey"], e["src"]))
    chosen, seen = [], set()
    unknown = next((e for e in cand if e["season"] == UNKNOWN_SEASON), None)
    if unknown:
        chosen.append(unknown)
        seen.add(unknown["akey"])
    for e in cand:
        if len(chosen) >= n:
            break
        if e["akey"] not in seen:
            chosen.append(e)
            seen.add(e["akey"])
    return chosen


# --- Tube Archivist ------------------------------------------------------------------------------------
#
# A second source. Tube Archivist (TA) keeps its files as `youtube/<channel id>/<video id>.mp4` on the data dataset, so the
# selected videos are hardlinked like any other source. Only what the HTTP API says is a music video is taken; TA's files
# are never modified or deleted. A TA error refuses the whole run before anything is changed.

TA_LIST_TEMPLATE = """# Which Tube Archivist videos are music videos. Edit this file on the NAS; the next run applies it.
# One entry per line (blank lines and lines starting with # are ignored; names ignore case):
#
#   channel: <channel id or channel name>     every video of that channel
#   playlist: <playlist name>                 every video in that playlist (regular or custom)
#
# Without an entry here a video is also a music video when it is in a playlist whose name starts with 'MV:', or in the
# custom playlist 'Music videos'. The custom playlist 'Not music' always excludes. YouTube's category 'Music' never
# includes by itself: such videos are listed as suggestions in the report (suggestions.tsv).
#
# channel: Some Channel
# playlist: Favourite clips
"""
TA_MUSIC = "music videos"   # custom playlist: includes
TA_NOT_MUSIC = "not music"  # custom playlist: always excludes
TA_MV_PREFIX = "mv:"        # any playlist starting with this includes
TA_MAX_PAGES = 500
TA_WINDOW = 10000  # results Elasticsearch serves per list
TA_PATH = re.compile(r"([\w-]+)/([\w-]+)(\.[A-Za-z0-9]+)")


class TAError(Exception):
    """Tube Archivist is unreachable or answered something unusable."""


class TANotFound(TAError):
    pass


def _cf(s):
    return " ".join(str(s or "").split()).casefold()


def load_ta_list(path):
    """Returns ({'channel': {folded names}, 'playlist': {folded names}}, problems)."""
    cfg, problems = {"channel": set(), "playlist": set()}, []
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return cfg, problems
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        kind, _, value = line.partition(":")
        kind = kind.strip().lower()
        if kind not in cfg or not _cf(value):
            problems.append(f"Tube Archivist list line {n} ignored: needs 'channel: <id or name>' or 'playlist: <name>'")
        else:
            cfg[kind].add(_cf(value))
    return cfg, problems


class TubeArchivist:
    """The few read-only API calls the job needs (GET only, token auth)."""

    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token

    def get(self, path, params=None):
        q = urllib.parse.urlencode(params or {})
        req = urllib.request.Request(self.url + path + ("?" + q if q else ""),
                                     headers={"Authorization": f"Token {self.token}", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            cls = TANotFound if err.code == 404 else TAError
            raise cls(f"HTTP {err.code} for {path}") from None
        except (OSError, ValueError) as err:  # URLError, timeouts, bad JSON; never the URL or the token
            raise TAError(f"{type(err).__name__} for {path}") from None

    def pages(self, path, params=None, cap_ok=False):
        """(items, complete) from a paginated list. Tube Archivist serves at most 10000 results per list."""
        out, capped, cap, page = [], False, TA_MAX_PAGES, 0
        while page < cap:
            page += 1
            body = self.get(path, {**(params or {}), "page": page})
            if body == []:  # the video list answers a bare [] for an empty lookup
                return out, True
            if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                raise TAError(f"unexpected reply for {path}")
            out += body["data"]
            pag = body.get("paginate") or {}
            size = pag.get("page_size")  # the user's UI setting in v0.6.1: the 10000 result window may take many pages
            if isinstance(size, int) and not isinstance(size, bool) and size > 0:
                cap = max(TA_MAX_PAGES, -(-TA_WINDOW // size))
            if pag.get("max_hits"):
                if not cap_ok:
                    raise TAError(f"{path} has more results than the API's 10000 result window")
                capped = True  # max_hits rides on every page once there are 10000 hits: keep paging to the window's end
                if not body["data"] or not pag.get("last_page") or len(out) >= TA_WINDOW:
                    return out, False
                continue
            if not body["data"] or not pag.get("last_page"):
                return out, not capped
        raise TAError(f"{path} has more than {cap} pages")

    def channels(self):
        return self.pages("/api/channel/")[0]

    def playlists(self):
        return self.pages("/api/playlist/")[0]

    def channel_videos(self, channel_id):
        return self.pages("/api/video/", {"channel": channel_id})[0]

    def all_videos(self):
        return self.pages("/api/video/", cap_ok=True)

    def video(self, video_id):
        return self.get(f"/api/video/{urllib.parse.quote(video_id, safe='')}/")


def ta_record(v):
    """The fields the job uses from a TA video, or None when the reply lacks them."""
    try:
        ch = v.get("channel") or {}
        rec = {"id": str(v["youtube_id"]), "title": str(v["title"]), "media_url": str(v["media_url"]),
               "channel_id": str(ch.get("channel_id") or ""), "channel_name": str(ch.get("channel_name") or ""),
               "category": [str(c) for c in (v.get("category") or [])]}
    except (KeyError, TypeError, AttributeError):
        return None
    return rec


def ta_src(rec):
    """Data-relative source path of a TA video, or None when its media_url is not `<channel>/<id>.<ext>`."""
    # v0.6.1 answers "/media/stream/" + quote("<channel id>/<video id>.mp4"); older or plain shapes have no prefix
    path = urllib.parse.unquote(rec["media_url"]).strip("/")
    for pre in ("media/stream/", "media/"):
        if path.startswith(pre):
            path = path[len(pre):]
            break
    parts = path.split("/")
    m = TA_PATH.fullmatch("/".join(parts[-2:])) if len(parts) >= 2 else None
    return f"{TA_SOURCE}/{m.group(0)}" if m else None


def select_ta(ta, cfg):
    """Pick the music videos. Returns {'records': {id: rec}, 'excluded': n, 'suggestions': [rec], 'notes': [str]}.

    Included: a listed channel; a playlist (any type) whose name is listed or starts with 'MV:'; the custom playlist
    'Music videos'. Excluded, always: the custom playlist 'Not music'. Category 'Music' only makes a suggestion.
    """
    notes, known, suggest_pool = [], {}, []
    chans, plists = ta.channels(), ta.playlists()
    if not chans and not plists:
        raise TAError("no channels and no playlists (an empty or rebuilding index?)")
    by_chan = {_cf(k) for k in cfg["channel"]}
    want = {c["channel_id"] for c in chans if _cf(c.get("channel_id")) in by_chan or _cf(c.get("channel_name")) in by_chan}
    for name in sorted(by_chan - {_cf(c.get("channel_id")) for c in chans} - {_cf(c.get("channel_name")) for c in chans}):
        notes.append(f"listed channel not found in Tube Archivist: {name}")
    include, exclude = set(), set()
    for p in plists:
        name, custom = _cf(p.get("playlist_name")), p.get("playlist_type") == "custom"
        ids = {e["youtube_id"] for e in p.get("playlist_entries") or [] if e.get("youtube_id") and e.get("downloaded", True)}
        if custom and name == TA_NOT_MUSIC:
            exclude |= ids
        elif name in cfg["playlist"] or name.startswith(TA_MV_PREFIX) or (custom and name == TA_MUSIC):
            include |= ids
    try:  # only for suggestions and to save lookups: a failure here never changes the selection
        everything, complete = ta.all_videos()
        suggest_pool = [r for r in map(ta_record, everything) if r]
        known = {r["id"]: r for r in suggest_pool}
        if not complete:
            notes.append("suggestions cover only the first 10000 videos of Tube Archivist")
    except TAError as err:
        notes.append(f"suggestions unavailable: {err}")
    for cid in sorted(want):
        for v in ta.channel_videos(cid):
            r = ta_record(v)
            if r is None:
                raise TAError(f"unusable video record in channel {cid}")
            known[r["id"]] = r
            include.add(r["id"])
    chosen = {}
    for vid in sorted(include - exclude):
        r = known.get(vid)
        if r is None:
            try:
                r = ta_record(ta.video(vid))
            except TANotFound:
                notes.append(f"video {vid} is in a playlist but Tube Archivist has no such video")
                continue
            if r is None:
                raise TAError(f"unusable video record for {vid}")
        chosen[vid] = r
    sugg = [r for r in suggest_pool if any(_cf(c) == "music" for c in r["category"])
            and r["id"] not in chosen and r["id"] not in exclude]
    return {"listed": len(by_chan), "channels_found": len(want), "records": chosen, "excluded": len(exclude & include), "suggestions": sorted(sugg, key=lambda r: r["id"]), "notes": notes}


TA_TRAIL = re.compile(r"[\s|\-–—:]*\b(?:official\s+(?:(?:hd|4k|uhd|hq|music|lyrics?)\s+)*|(?:lyrics?|music|hd|4k)\s+)"
                      r"(?:video|audio|clip|visuali[sz]er)\b\s*$", re.I)
TA_TOPIC = re.compile(r"\s*-\s*Topic\s*$", re.I)
TA_VEVO = re.compile(r"\s*VEVO\s*$", re.I)


def parse_ta(rec, known=None):
    """(artist, title, year) of a TA video from its YouTube title; the channel is the artist only where that is safe.

    Safe: an auto-generated ' - Topic' channel (its titles are bare track names), and a 'VEVO' channel whose name is
    spaced ('Some Artist VEVO') or whose artist Plex knows. Any other channel is a label or a fan: unparsed.
    The year comes from the title only, never from the upload date.
    """
    title = " ".join(rec["title"].split())
    title = TA_TRAIL.sub("", title)
    chan = rec["channel_name"].strip()
    topic = TA_TOPIC.search(chan)
    if topic:  # bare track name ("Song - Live" is one title): the channel is the artist
        artist = TA_TOPIC.sub("", chan).strip()
        if artist:
            return parse_name(f"{artist} - {title}", "", known)
    try:
        return parse_name(title, "", known)
    except ValueError as err:
        reason = err
    vevo = TA_VEVO.sub("", chan).strip()
    spaced = re.search(r"\S\s+VEVO\s*$", chan, re.I) is not None  # 'Some Artist VEVO', not 'SomeArtistVEVO'
    if TA_VEVO.search(chan) and vevo and (spaced or (known and norm(vevo) in known)) and not SEP.search(title):
        return parse_name(f"{vevo} - {title}", "", known)
    raise ValueError(f"{reason} (YouTube title: {rec['title']!r})")


def ta_source(records):
    """The Source for the selected TA videos: {src: rec}. Each parse reads that video's record, not the file name."""
    by_rel = {src[len(TA_SOURCE) + 1:]: rec for src, rec in records.items()}
    return Source(TA_SOURCE, lambda rel, _stem, known=None: parse_ta(by_rel[rel], known))


def ta_collect(data, url, token, state=None, accept_shrink=False):
    """Ask Tube Archivist which videos are music videos. Returns (files, Source, info) or exits before anything changes.

    Any Tube Archivist error refuses the whole run: the mirrors are built from all sources together, so a run without
    Tube Archivist videos would prune their links and nfo files. An empty selection is normal.
    """
    if not token:
        sys.exit("refusing: TA_TOKEN is not set but Tube Archivist is configured (nothing is changed)")
    list_path = os.path.join(data, TA_LIST)
    if not os.path.exists(list_path):
        os.makedirs(os.path.dirname(list_path), exist_ok=True)
        with open(list_path, "w", encoding="utf-8") as fh:
            fh.write(TA_LIST_TEMPLATE)
    cfg, problems = load_ta_list(list_path)
    try:
        sel = select_ta(TubeArchivist(url, token), cfg)
    except TAError as err:
        sys.exit(f"refusing: Tube Archivist did not answer properly ({err}); nothing is changed, no link of any source is pruned")
    records, missing, bad = {}, [], []
    for rec in sel["records"].values():
        src = ta_src(rec)
        if not src:
            bad.append(rec["id"])
            continue
        st = _stat_or_none(os.path.join(data, src))
        if st and stat.S_ISREG(st.st_mode):
            records[src] = rec
        else:
            missing.append(src)
    prev = {src for src, _ino in (state.links.values() if state else ()) if src.startswith(TA_SOURCE + "/")}
    if prev and not accept_shrink:
        n, gone = len(sel["records"]), sel["listed"] and not sel["channels_found"]
        if n * 4 < len(prev) or (gone and n < len(prev)):
            chans = f" ({sel['channels_found']} of {sel['listed']} listed channels found)" if sel["listed"] else ""
            sys.exit(f"refusing: the state holds {len(prev)} Tube Archivist links but Tube Archivist selects only "
                     f"{n} videos{chans}; nothing is changed, no link of any source is pruned. "
                     "If that is intended, run once with PRUNE_SHARE=1 (--max-prune-share 1)")
    if sel["records"] and not records:
        sys.exit(f"refusing: none of {len(missing)} selected Tube Archivist videos is on disk under {TA_SOURCE}/ "
                 "(unmounted dataset?); nothing is changed")
    info = {"selected": len(sel["records"]), "linked": len(records), "missing": sorted(missing), "bad": sorted(bad),
            "excluded": sel["excluded"], "suggestions": sel["suggestions"], "notes": sel["notes"], "problems": problems}
    return sorted(records), ta_source(records), info


# --- deleted in Plex ----------------------------------------------------------------------------------

HIDDEN_HEADER = """# Videos deleted in Plex. The music video job hides these and never links them again.
# One video per line, fields separated by TABs:  all|global  <TAB>  <source path>  <TAB>  note
#   all     deleted from the TV Shows view: no link in either folder
#   global  deleted from the global folder only: no global link, the TV Shows link stays
# Delete a line to bring the video back on the next run. The source file is never touched.
"""


def load_hidden(path):
    """Returns ({source: 'all'|'global'}, problems). 'all' wins when a source is listed twice."""
    hidden, problems = {}, []
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        return hidden, problems
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) < 2 or cols[0] not in ("all", "global") or not cols[1]:
            problems.append(f"hidden file line {n} ignored: needs all|global, a TAB and the source path")
        elif hidden.get(cols[1]) != "all":
            hidden[cols[1]] = cols[0]
    return hidden, problems


def record_hidden(path, new, notes):
    """Add `new` ({source: kind}) to the hidden file, keeping its comments and lines; a global line upgrades to all."""
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except FileNotFoundError:
        lines = HIDDEN_HEADER.splitlines()
    out, done = [], set()
    for line in lines:
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) >= 2 and cols[0] in ("all", "global") and cols[1] in new:
            done.add(cols[1])
            if cols[0] == "global" and new[cols[1]] == "all":
                line = f"all\t{cols[1]}\t{notes.get(cols[1], '')}"
        out.append(line)
    out += [f"{new[src]}\t{src}\t{notes.get(src, '')}" for src in sorted(new) if src not in done]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    os.replace(tmp, path)


def apply_hidden(plan, hidden):
    """Drop 'all' videos from the plan (their episode numbers stay taken in the state) and their global link for 'global'."""
    cur = plan.setdefault("hidden", {})
    for src, kind in hidden.items():
        if cur.get(src) != "all":
            cur[src] = kind
    keep = []
    for e in plan["entries"]:
        kind = hidden.get(e["src"])
        if kind == "all":
            plan["hidden_gone"] = plan.get("hidden_gone", 0) + 1
            continue
        if kind == "global":
            e["global"], e["global_reason"] = None, "hidden: deleted in Plex"
        keep.append(e)
    plan["entries"] = keep


def _stat_or_none(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as err:
        sys.exit(f"cannot read {path}: {err.strerror}; refusing to continue (nothing is changed)")


def _mirror_usable(root):
    """The mirror exists, carries our marker and still holds a video. Raises SystemExit on an unreadable folder."""
    if not os.path.isfile(os.path.join(root, MARKER)):
        return False

    def fail(err):
        raise SystemExit(f"cannot read {err.filename}: {err.strerror}; refusing to continue (nothing is changed)")
    return any(pc.is_video(f) for _r, _d, fs in os.walk(root, onerror=fail) for f in fs)


def _folder_unchanged(state, plan_names, akey):
    """True when the artist folder the tool last linked into is still the folder on disk, under the planned name.

    state.names is what the last run (apply or pilot) renamed the folders to; the recorded link target only moves on
    apply. A pilot rename, a crashed or refused apply, or a rename still pending leave the two apart: then a missing
    link says nothing about Plex, so it does not count.
    """
    cur = state.names.get(akey)
    return cur is not None and cur == plan_names.get(akey)


def find_deleted(data, state, entries, glinks, mirror, glob_, limit, plan_names=None):
    """Links this tool made earlier that are gone while their source is unchanged: {'hidden': {src: kind}, 'notes', 'refused': [msg]}.

    A link counts only when the current plan wants the very same target for the same source, and the source is the
    same file as when the link was made (same inode, still a regular file). A prune, an artist folder rename, a
    changed override or name parsing moves the target, and a replaced or renamed source changes the inode or path,
    so none of them can be mistaken for a deletion. A mirror that is missing, has no marker or holds no video is
    skipped. Too many links gone at once is refused (see DELETE_HANDFUL, SMALL_MIRROR, `limit`).
    """
    info = {e["src"]: e for e in entries}
    plan_names = {e["akey"]: e["artist_name"] for e in entries} if plan_names is None else plan_names
    kinds = {"M": ("the TV Shows mirror", mirror, {e["target"]: e["src"] for e in entries}),
             "G": ("the global folder", glob_, {t: s for t, (s, _k) in glinks.items()})}
    gone, refused = {"M": [], "G": []}, []
    for kind, (name, root, wanted) in kinds.items():
        check = []
        for (k, tgt), (src, ino) in sorted(state.links.items()):
            if k != kind or wanted.get(tgt) != src:
                continue
            if kind == "M" and not _folder_unchanged(state, plan_names, info[src]["akey"]):
                continue
            st = _stat_or_none(os.path.join(data, src))
            if st and stat.S_ISREG(st.st_mode) and st.st_ino == ino:
                check.append((tgt, src))
        if not check or not _mirror_usable(root):
            continue
        miss = [src for tgt, src in check if _stat_or_none(os.path.join(root, tgt)) is None]
        if not miss:
            continue
        artists = {info[s]["akey"] for s in miss}
        whole = len(artists) == 1 and len(check) <= SMALL_MIRROR and \
            len(miss) == sum(1 for _t, s in check if info[s]["akey"] in artists)
        if len(miss) > max(DELETE_HANDFUL, limit * len(check)) and not whole:
            refused.append(f"{len(miss)} of {len(check)} links in {name} are gone at once (more than {limit:.0%} and more than "
                           f"{DELETE_HANDFUL}), e.g. " + "; ".join(sorted(miss)[:3]) + ". Nothing is recorded or changed. "
                           "If you deleted them on purpose, run once with --max-delete-share 1 "
                           "(task kubernetes:plex-music-videos MODE=apply DELETE_SHARE=1); otherwise check the folder and Plex.")
            continue
        gone[kind] = miss
    hidden, notes = {}, {}
    for src in gone["G"]:
        hidden[src] = "global"
    for src in gone["M"]:
        hidden[src] = "all"
    for src in hidden:
        e = info[src]
        notes[src] = f"{date.today().isoformat()} {e['artist']} - {e['title']}".replace("\t", " ")
    return {"hidden": hidden, "notes": notes, "refused": refused}


def record_links(state, data, mirror, glob_, wanted, gwanted):
    """Remember the links that now exist and are the source's own file: the baseline for the next run's deletion check."""
    links = {}
    for kind, root, w in (("M", mirror, wanted), ("G", glob_, gwanted)):
        for tgt, src in w.items():
            t, s = os.path.join(root, tgt), os.path.join(data, src)
            try:
                if os.path.samefile(t, s):
                    links[(kind, tgt)] = (src, os.stat(s).st_ino)
            except OSError:
                pass
    state.links = links


# --- Plex API ----------------------------------------------------------------------------------------

class Plex:
    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token

    def call(self, path, method="GET", params=None):
        q = urllib.parse.urlencode(params or {})
        req = urllib.request.Request(self.url + path + ("?" + q if q else ""), method=method,
                                     headers={"X-Plex-Token": self.token, "Accept": "application/xml"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read()

    def sections(self):
        root = ET.fromstring(self.call("/library/sections"))
        return [(d.get("key"), d.get("title"), d.get("type")) for d in root.iter("Directory")]

    def _pages(self, typ_id, parse):
        out = []
        for key, _title, typ in self.sections():
            if typ != "artist":
                continue
            start = 0
            while True:
                body = self.call(f"/library/sections/{key}/all", params={
                    "type": typ_id, "X-Plex-Container-Start": start, "X-Plex-Container-Size": 1000})
                got = parse(body)
                out.append(got)
                root = ET.fromstring(body)
                start += 1000
                if start >= int(root.get("totalSize", root.get("size", "0"))) or not got:
                    break
        return out

    def tracks(self):
        return [t for page in self._pages(10, parse_tracks) for t in page]

    def artists(self):
        out = {}
        for page in self._pages(8, parse_artists):
            for k, v in page.items():
                out.setdefault(k, v)
        return out


def parse_artists(xml_bytes):
    """{norm name: (name, ratingKey)} from a /library/sections/N/all?type=8 reply (the artist pages)."""
    out = {}
    for d in ET.fromstring(xml_bytes).iter("Directory"):
        if d.get("title") and d.get("ratingKey") and norm(d.get("title")) not in VARIOUS:
            out.setdefault(norm(d.get("title")), (d.get("title"), d.get("ratingKey")))
    return out


def parse_tracks(xml_bytes):
    """Track dicts from a /library/sections/N/all?type=10 reply: artist, title, file stem, artist key."""
    out = []
    for t in ET.fromstring(xml_bytes).iter("Track"):
        part = next((p.get("file") for p in t.iter("Part") if p.get("file")), None)
        if not part or not t.get("title") or not t.get("grandparentTitle"):
            continue
        out.append({"artist": t.get("grandparentTitle"), "orig_artist": t.get("originalTitle", ""),
                    "title": t.get("title"), "stem": os.path.splitext(os.path.basename(part))[0],
                    "artist_key": t.get("grandparentRatingKey", "")})
    return out


# --- writing -----------------------------------------------------------------------------------------

def prepare(dest, marker):
    """Create the mirror (marker file) or refuse a non-empty folder that is not one of ours."""
    try:
        info = os.lstat(os.path.join(dest, marker))
        if not stat.S_ISREG(info.st_mode):
            sys.exit(f"refusing: {dest}/{marker} must be a regular file")
        return
    except FileNotFoundError:
        pass
    if os.path.exists(dest) and os.listdir(dest):
        sys.exit(f"refusing: {dest} is not empty and has no {marker}, so it is not a mirror made by this tool")
    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(dest, marker), "x") as fh:
        fh.write("Mirror made by plex_music_videos.py. Pruning removes files outside the plan.\n")


def link_all(dest, wanted, src_root):
    made, kept, new = 0, 0, []
    for tgt, src in wanted.items():
        t, s = os.path.join(dest, tgt), os.path.join(src_root, src)
        if os.path.exists(t):
            if os.path.samefile(t, s):
                kept += 1
                continue
            os.unlink(t)
        os.makedirs(os.path.dirname(t), exist_ok=True)
        os.link(s, t)
        made += 1
        new.append(tgt)
    return made, kept, new


def write_texts(dest, texts):
    n = 0
    for tgt, body in texts.items():
        t = os.path.join(dest, tgt)
        try:
            with open(t, encoding="utf-8") as fh:
                if fh.read() == body:
                    continue
        except FileNotFoundError:
            os.makedirs(os.path.dirname(t), exist_ok=True)
        with open(t, "w", encoding="utf-8") as fh:
            fh.write(body)
        n += 1
    return n


def prune(dest, keep_files, dry=False, videos_only=False):
    """Remove files inside dest that are not wanted, then empty folders. Only ever touches dest."""
    n = 0
    for root, _dirs, files in os.walk(dest, topdown=False):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), dest).replace(os.sep, "/")
            if rel in keep_files:
                continue
            if not dry:
                os.unlink(os.path.join(root, f))
            if not videos_only or pc.is_video(f):
                n += 1
        if root != dest and not dry and not os.listdir(root):
            os.rmdir(root)
    return n


def count_files(dest):
    """Videos only: subgen's .srt files come and go, so they must not move the prune-share guard."""
    return sum(1 for _r, _d, fs in os.walk(dest) for f in fs if pc.is_video(f))


def check_prune_share(name, dest, would_prune, limit):
    """Refuse a prune that removes more than `limit` of what the mirror holds (a partly empty source looks like this)."""
    total = count_files(dest) if os.path.isdir(dest) else 0
    if total >= MIN_FILES_FOR_PRUNE_GUARD and would_prune > limit * total:
        sys.exit(f"refusing: apply would prune {would_prune} of {total} files in {name} (more than {limit:.0%}). "
                 f"A source may be partly unreadable or empty. Check it, or run with --max-prune-share 1 to allow it.")


def rename_artist_dirs(mirror, old_names, new_names):
    """An artist whose name changed (an `artist=` override) gets its folder renamed, so Plex keeps the show."""
    n = 0
    for k, new in new_names.items():
        if k not in old_names:
            continue
        a, b = os.path.join(mirror, fsname(old_names[k])), os.path.join(mirror, fsname(new))
        if a != b and os.path.isdir(a) and not os.path.exists(b):
            os.rename(a, b)
            n += 1
    return n


def tvshow_nfo(artist, has_unknown):
    named = f'  <namedseason number="{UNKNOWN_SEASON}">{UNKNOWN_TITLE}</namedseason>\n' if has_unknown else ""
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<tvshow>\n'
            f'  <title>{escape(artist)}</title>\n  <genre>Music Video</genre>\n{named}</tvshow>\n')


def episode_nfo(e):
    aired = f"  <aired>{e['year']}-01-01</aired>\n" if e["season"] != UNKNOWN_SEASON else ""
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<episodedetails>\n'
            f'  <title>{escape(e["title"])}</title>\n  <season>{e["season"]}</season>\n  <episode>{e["ep"]}</episode>\n'
            f'{aired}  <plot>{escape(os.path.basename(e["src"]))}</plot>\n</episodedetails>\n')


def mirror_files(entries):
    """wanted hardlinks {target: source} and generated texts {target: body} for the TV Shows mirror."""
    wanted, texts = {}, {}
    by_artist = collections.defaultdict(list)
    for e in entries:
        wanted[e["target"]] = e["src"]
        texts[os.path.splitext(e["target"])[0] + ".nfo"] = episode_nfo(e)
        by_artist[e["artist_dir"]].append(e)
    for d, es in by_artist.items():
        name = es[0].get("artist_name", d)  # the show title is the artist's name, not the folder name ("AC/DC")
        texts[f"{d}/tvshow.nfo"] = tvshow_nfo(name, any(x["season"] == UNKNOWN_SEASON for x in es))
        texts[f"{d}/.plexmatch"] = f"title: {name}\npattern: Season */s{{s}}e{{e}}.*\n"
    return wanted, texts


def write_report(out, plan, mode, problems, clashes, pilot=None):
    os.makedirs(out, exist_ok=True)
    es = plan["entries"]
    matched = [e for e in es if e["tracks"]]
    unmatched = [e for e in es if not e["tracks"]]
    nolink = [e for e in matched if not e.get("global")]

    def tsv(name, header, rows):
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            fh.write("\t".join(header) + "\n")
            for r in rows:
                fh.write("\t".join(str(c).replace("\t", " ").replace("\n", " ") for c in r) + "\n")

    tsv("proposed.tsv", ["source", "artist", "season", "episode", "title", "mirror_path", "plex_track", "origin"],
        [(e["src"], e["artist_dir"], e["season"], e["ep"], e["title"], e["target"],
          "; ".join(f"{t['artist']} / {t['stem']}" for t in e["tracks"]), e["origin"]) for e in es])
    tsv("matched.tsv", ["source", "artist", "title", "plex_track_file", "global_link"],
        [(e["src"], e["artist"], e["title"], "; ".join(t["stem"] for t in e["tracks"]),
          "{} - {}".format(*e["global"][:2]) if e.get("global") else "none: " + e.get("global_reason", "no link")) for e in matched])
    tsv("unmatched.tsv", ["source", "artist", "title", "year"],
        [(e["src"], e["artist"], e["title"], e["year"] or "") for e in unmatched])
    tsv("unparsed.tsv", ["source", "reason"], plan["unparsed"])
    lines = [f"Music video mirror report, {date.today().isoformat()}, mode {mode}", "",
             f"videos found:        {len(es) + len(plan['unparsed']) + len(plan['skipped']) + plan.get('hidden_gone', 0)}",
             f"  skipped (override): {len(plan['skipped'])}",
             f"  unparsed:           {len(plan['unparsed'])}   (unparsed.tsv)",
             f"  parsed:             {len(es)}   ({sum(1 for e in es if e['origin'] == 'override')} from overrides)",
             f"    matched a Plex track:   {len(matched)}   (matched.tsv)",
             f"      no global link:         {len(nolink)}   (reasons in matched.tsv)",
             f"    no track in Plex:       {len(unmatched)}   (unmatched.tsv; still in the TV Shows mirror)",
             f"  artists (shows):    {len({e['artist_dir'] for e in es})}",
             f"  unknown year:       {sum(1 for e in es if e['season'] == UNKNOWN_SEASON)}   (Season {UNKNOWN_SEASON})",
             f"  hidden (deleted in Plex): {len(plan.get('hidden', {}))}   (listed below; a line in {HIDDEN} brings one back)"]
    ta = plan.get("ta")
    if ta:
        lines += ["", f"Tube Archivist: {ta['selected']} music videos selected, {ta['linked']} linked from disk, "
                      f"{len(ta['missing'])} file missing, {len(ta['bad'])} with an unusable path, "
                      f"{ta['excluded']} left out by the 'Not music' playlist, {len(ta['suggestions'])} suggestions (suggestions.tsv)"]
        lines += [f"  missing: {m}" for m in ta["missing"][:SAMPLES]] + [f"  note: {n}" for n in ta["notes"]]
        tsv("suggestions.tsv", ["video_id", "channel", "title"],
            [(r["id"], r["channel_name"], r["title"]) for r in ta["suggestions"]])
    hidden, new = plan.get("hidden", {}), plan.get("hidden_new", {})
    if hidden:
        lines += ["", f"Hidden videos ({len(hidden)}; the source files are untouched):"] + \
                 [f"  {k}  {s}{'   [new]' if s in new else ''}" for s, k in sorted(hidden.items())]
    if new and mode != "apply":
        lines += ["", f"Deleted in Plex since the last apply ({len(new)}): only recorded by `apply`, not by {mode}."]
    if clashes:
        lines += ["", f"Two videos for one track name ({len(clashes)}); the first was linked:"] + [f"  {s} -> {t}" for s, t in clashes[:SAMPLES]]
    if problems:
        lines += ["", "Override file problems:"] + [f"  {p}" for p in problems]
    if pilot:
        lines += ["", "Pilot videos:"] + [f"  {e['src']} -> {e['target']}" for e in pilot]
    for title, rows in (("Proposed names (sample)", [f"{e['src']}\n      -> {e['target']}   [{e['title']}]" for e in es[:SAMPLES]]),
                        ("Unparsed (sample)", [f"{s}   ({r})" for s, r in plan["unparsed"][:SAMPLES]]),
                        ("No Plex track (sample)", [f"{e['artist']} - {e['title']}" for e in unmatched[:SAMPLES]])):
        lines += ["", f"{title}:"] + [f"  {r}" for r in rows]
    with open(os.path.join(out, "summary.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return "\n".join(lines[:16])


# --- commands ----------------------------------------------------------------------------------------

def walk_sources(data, sources):
    files = []
    for s in sources:
        root = os.path.join(data, s.rel)
        if not os.path.isdir(root):
            sys.exit(f"source folder missing: {root}")
        def fail(err):
            raise SystemExit(f"cannot read {err.filename}: {err.strerror}; refusing to continue (nothing is changed)")

        found = 0
        for r, dirs, fs in os.walk(root, onerror=fail):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for f in fs:
                p = os.path.join(r, f)
                if pc.is_video(f, p):
                    files.append(os.path.relpath(p, data).replace(os.sep, "/"))
                    found += 1
        if not found:
            sys.exit(f"source {s.rel} has no videos (unmounted dataset?); refusing to continue (nothing is changed)")
    return files


def plex_from(a):
    tok = os.environ.get("PLEX_TOKEN")
    if not tok:
        sys.exit("PLEX_TOKEN is not set")
    return Plex(a.plex, tok)


def cmd_run(a):
    data = os.path.abspath(a.data)
    mirror, glob_, report = (os.path.join(data, p) for p in (MIRROR, GLOBAL, REPORT))
    ov_path = os.path.join(data, OVERRIDES)
    if not (0 <= a.max_prune_share <= 1):
        sys.exit("--max-prune-share must be between 0 and 1")
    if not (0 <= getattr(a, "max_delete_share", MAX_DELETE_SHARE) <= 1):
        sys.exit("--max-delete-share must be between 0 and 1")
    os.makedirs(os.path.dirname(ov_path), exist_ok=True)
    with open(os.path.join(data, LOCK), "w") as lock:  # a manual Job is not covered by the CronJob's concurrencyPolicy
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit("another music video run holds the lock; refusing to run at the same time")
        run_locked(a, data, mirror, glob_, report, ov_path)


def run_locked(a, data, mirror, glob_, report, ov_path):
    if not os.path.exists(ov_path):
        os.makedirs(os.path.dirname(ov_path), exist_ok=True)
        with open(ov_path, "w", encoding="utf-8") as fh:
            fh.write(OVERRIDE_TEMPLATE)
    rules, problems = load_overrides(ov_path)
    srcs = [Source(s) for s in a.source] if a.source else list(SOURCES)
    files = walk_sources(data, srcs)
    if not files:
        sys.exit("no videos found in the sources; refusing to continue")
    ta_info = None
    if getattr(a, "tubearchivist", None):
        ta_files, ta_src_, ta_info = ta_collect(data, a.tubearchivist, os.environ.get("TA_TOKEN"),
                                                State.load(os.path.join(mirror, STATE)),
                                                accept_shrink=a.max_prune_share >= 1)
        files, srcs = files + ta_files, srcs + [ta_src_]
        problems += ta_info["problems"]
    plex = plex_from(a)
    tracks = plex.tracks()
    if not tracks:
        sys.exit("Plex returned no music tracks; refusing to continue (nothing is changed)")
    state = State.load(os.path.join(mirror, STATE))
    plan = build_plan(files, srcs, rules, state, tracks, plex.artists())
    plan["ta"] = ta_info
    hidden, hproblems = load_hidden(os.path.join(data, HIDDEN))
    problems += hproblems
    apply_hidden(plan, hidden)
    newly, running = {}, os.path.join(data, RUNNING)
    had_marker = os.path.exists(running)
    if had_marker:
        print("an earlier run did not finish: no deletion in Plex is recorded in this run")
    else:
        found = find_deleted(data, state, plan["entries"], global_links(plan["entries"])[0], mirror, glob_,
                             getattr(a, "max_delete_share", MAX_DELETE_SHARE), plan["state"].names)
        if found["refused"] and a.mode == "apply":
            sys.exit("refusing: " + " ".join(found["refused"]))
        for msg in found["refused"]:
            print(f"warning: apply would refuse: {msg}")
        newly = found["hidden"]
    apply_hidden(plan, newly)
    plan["hidden_new"] = newly
    es = plan["entries"]
    pilot = pick_pilot(es) if a.mode == "pilot" else None
    linked = es if pilot is None else pilot
    glinks, clashes = global_links(linked)
    summary = write_report(report, plan, a.mode, problems, clashes, pilot)
    print(summary)
    print(f"report: {REPORT}/ (summary.txt, proposed.tsv, matched.tsv, unmatched.tsv, unparsed.tsv{', suggestions.tsv' if ta_info else ''})")
    if a.mode == "dry-run":
        print("dry run: nothing linked")
        return
    # same dataset check, for every folder written
    src_dev = os.stat(data).st_dev
    for d in (mirror, glob_, *(os.path.join(data, s.rel) for s in srcs)):
        anc = d
        while not os.path.exists(anc):
            anc = os.path.dirname(anc)
        if os.stat(anc).st_dev != src_dev:
            sys.exit(f"{d} is on another filesystem than the sources; hardlinks need one dataset")
    wanted, texts = mirror_files(linked)
    gwanted = {t: s for t, (s, _k) in glinks.items()}
    if a.mode in ("apply", "pilot"):
        # before the first rename or link: a crash or a refusal later leaves it, the next run records no deletion
        open(running, "w").close()
    prepare(mirror, MARKER)
    prepare(glob_, MARKER)
    renamed = rename_artist_dirs(mirror, state.names, plan["state"].names)
    if renamed:
        print(f"mirror: renamed {renamed} artist folders (artist= override)")
    if a.mode == "apply":  # before any link is made
        if os.path.exists(os.path.join(mirror, MARKER)):
            check_prune_share("the TV Shows mirror", mirror,
                              prune_mirror(mirror, set(wanted) | set(texts) | {MARKER, STATE}, dry=True, videos_only=True), a.max_prune_share)
        if os.path.exists(os.path.join(glob_, MARKER)):
            check_prune_share("the global folder", glob_, prune(glob_, set(gwanted) | {MARKER}, dry=True, videos_only=True), a.max_prune_share)
    if a.mode == "apply" and newly:
        record_hidden(os.path.join(data, HIDDEN), newly, found["notes"])
    made, kept, _ = link_all(mirror, wanted, data)
    nfo = write_texts(mirror, texts)
    plan["state"].save(os.path.join(mirror, STATE))  # every planned number, so a pilot keeps the preview's numbers
    gmade, gkept, gnew = link_all(glob_, gwanted, data)
    pruned = gpruned = 0
    if a.mode == "apply":
        pruned = prune_mirror(mirror, set(wanted) | set(texts) | {MARKER, STATE})
        gpruned = prune(glob_, set(gwanted) | {MARKER})
        record_links(plan["state"], data, mirror, glob_, wanted, gwanted)
        plan["state"].save(os.path.join(mirror, STATE))
    if a.mode == "apply" or (a.mode == "pilot" and not had_marker):
        # only an apply refreshes state.links (record_links), so only it may clear a marker a crash left behind
        os.unlink(running)
    print(f"hidden (deleted in Plex): {len(plan['hidden'])} videos, {len(newly) if a.mode == 'apply' else 0} new in this run")
    print(f"mirror: {len(linked)} videos, links created {made}, unchanged {kept}, nfo written {nfo}, pruned {pruned}")
    print(f"global: {len(gwanted)} links, created {gmade}, unchanged {gkept}, pruned {gpruned}")
    changed = {glinks[t][1] for t in gnew if glinks[t][1]}  # artists that got a new video link
    try:
        for k in sorted(changed):
            plex.call(f"/library/metadata/{k}/refresh", "PUT")
        print(f"plex: asked {len(changed)} artists to refresh")
    except Exception as err:  # the links are made; a refresh failure must not fail the run
        print(f"plex: artist refresh failed: {err}", file=sys.stderr)


def prune_mirror(mirror, keep, dry=False, videos_only=False):
    """Prune the TV Shows mirror; generated posters and fanart stay (the posters command makes them)."""
    n = 0
    for root, _d, files in os.walk(mirror, topdown=False):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), mirror).replace(os.sep, "/")
            if rel in keep or (rel.count("/") == 1 and f.lower().startswith(("poster.", "fanart."))):
                continue
            if not dry:
                os.unlink(os.path.join(root, f))
            if not videos_only or pc.is_video(f):
                n += 1
        if root != mirror and not dry and not os.listdir(root):
            os.rmdir(root)
    if dry:
        return n
    # art of an artist that no longer has any episode goes with its folder
    for d in os.listdir(mirror):
        p = os.path.join(mirror, d)
        if os.path.isdir(p) and not any(f.startswith("tvshow.nfo") for f in os.listdir(p)):
            shutil.rmtree(p)
    return n


def write_manifest(mirror):
    """plex_courses.py posters reads `.plex-courses-manifest.tsv` (target<TAB>source): list the videos."""
    rows = []
    for root, _d, files in os.walk(mirror):
        for f in sorted(files):
            if pc.is_video(f):
                rows.append(os.path.relpath(os.path.join(root, f), mirror).replace(os.sep, "/"))
    with open(os.path.join(mirror, pc.MANIFEST), "w", encoding="utf-8") as fh:
        fh.writelines(f"{pc.esc(r)}\t-\n" for r in sorted(rows))


def cmd_posters(a):
    mirror = os.path.join(os.path.abspath(a.data), MIRROR)
    if not os.path.exists(os.path.join(mirror, MARKER)):
        sys.exit("no mirror yet; run `run --mode pilot` or `apply` first")
    write_manifest(mirror)
    plex = plex_from(a)
    sec = next((k for k, t, ty in plex.sections() if t == a.library and ty == "show"), None)
    if sec is None:
        print(f"plex: no TV Shows library named {a.library!r} yet; add it in Plex (docs/plex-music-videos.md). Posters skipped.")
        return
    ns = argparse.Namespace(dest=mirror, host=None, force=False, only=None, jobs=4, plex=a.plex, plex_section=sec)
    pc.cmd_posters(ns)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("run")
    r.add_argument("--data", required=True, help="the tank/data dataset")
    r.add_argument("--plex", required=True)
    r.add_argument("--mode", choices=["dry-run", "pilot", "apply"], default="dry-run")
    r.add_argument("--max-prune-share", type=float, default=float(os.environ.get("MV_MAX_PRUNE_SHARE") or MAX_PRUNE_SHARE),
                   help="apply refuses to prune more than this share of a mirror's files (default 0.25, or $MV_MAX_PRUNE_SHARE)")
    r.add_argument("--max-delete-share", type=float, default=float(os.environ.get("MV_MAX_DELETE_SHARE") or MAX_DELETE_SHARE),
                   help="apply refuses to record deletions when more than this share of a mirror's links (and more than 5) vanished at once (default 0.10, or $MV_MAX_DELETE_SHARE)")
    r.add_argument("--tubearchivist", default=os.environ.get("TA_URL") or None,
                   help="Tube Archivist base URL (or $TA_URL); adds its music videos as a source. The token is $TA_TOKEN")
    r.add_argument("--source", action="append", help="source folder under --data (default: the two collections)")
    po = sp.add_parser("posters")
    po.add_argument("--data", required=True)
    po.add_argument("--plex", required=True)
    po.add_argument("--library", default="Music Videos", help="name of the TV Shows library in Plex")
    a = p.parse_args()
    {"run": cmd_run, "posters": cmd_posters}[a.cmd](a)


if __name__ == "__main__":
    main()
