import argparse
import importlib.util
import os
import pathlib

import pytest

spec = importlib.util.spec_from_file_location(
    "plex_music_videos", pathlib.Path(__file__).parents[1] / "plex-music-videos" / "plex_music_videos.py")
mv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mv)

TRACKS_XML = b"""<MediaContainer size="2" totalSize="2">
<Track title="Thriller" grandparentTitle="Michael Jackson" grandparentRatingKey="7" originalTitle="">
 <Media><Part file="/mnt/data/music/Michael Jackson/Thriller/02 - Thriller.flac"/></Media></Track>
<Track title="Vogue" grandparentTitle="Madonna" grandparentRatingKey="8" originalTitle="">
 <Media><Part file="/mnt/data/music/Madonna/I'm Breathless/05 Vogue.mp3"/></Media></Track>
</MediaContainer>"""


def test_parse_name():
    assert mv.parse_name("Queen - Bohemian Rhapsody (1975)") == ("Queen", "Bohemian Rhapsody", 1975)
    assert mv.parse_name("Michael Jackson - Thriller (Official Video) [HD]") == ("Michael Jackson", "Thriller", None)
    assert mv.parse_name("a-ha - Take On Me.1985.1080p.x264-GRP") == ("a-ha", "Take On Me", 1985)
    assert mv.parse_name("01 - Madonna - Vogue") == ("Madonna", "Vogue", None)
    assert mv.parse_name("Prince - 1999") == ("Prince", "1999", None)
    assert mv.parse_name("Artist feat. X - Title (Live)") == ("Artist", "Title (Live)", None)
    assert mv.parse_name("Song Name", "Some Artist") == ("Some Artist", "Song Name", None)


@pytest.mark.parametrize("name", ["Abba-Waterloo-720p", "Weird name", " - "])
def test_unparsable(name):
    with pytest.raises(ValueError):
        mv.parse_name(name, "")


def test_norm_matches_across_spelling():
    assert mv.norm("The Beatles") == mv.norm("Beatles")
    assert mv.norm("Beyoncé feat. Jay-Z") == mv.norm("Beyonce")
    assert mv.norm("Song (Remastered 2011)", True) == mv.norm("Song", True)
    assert mv.norm("Song (Live)", True) != mv.norm("Song", True)


def test_parse_tracks_uses_file_stem():
    t = mv.parse_tracks(TRACKS_XML)
    assert [x["stem"] for x in t] == ["02 - Thriller", "05 Vogue"]
    assert t[0]["artist_key"] == "7"


def test_overrides(tmp_path):
    f = tmp_path / "o.tsv"
    f.write_text("# c\nmusic-videos/A/x.mp4\tartist=X\ttitle=Y\tyear=1999\nmusic-videos/A/k*\tskip\n"
                 "bad line\nmusic-videos/A/y.mp4\tyear=abc\n")
    rules, problems = mv.load_overrides(str(f))
    assert len(rules) == 2 and len(problems) == 2
    assert mv.match_override(rules, "music-videos/A/x.mp4") == {"artist": "X", "title": "Y", "year": 1999}
    assert mv.match_override(rules, "music-videos/A/karaoke/z.mp4") == {"skip": True}


SRCS = [mv.Source("music-videos/C1")]
FILES = ["music-videos/C1/Michael Jackson - Thriller (1983).mp4", "music-videos/C1/Madonna - Vogue.mkv",
         "music-videos/C1/Madonna - Frozen (1998).mp4", "music-videos/C1/junk.mp4"]


def plan(files, rules=(), state=None):
    return mv.build_plan(files, SRCS, list(rules), state or mv.State(), mv.parse_tracks(TRACKS_XML))


def test_plan_layout_and_match():
    p = plan(FILES)
    by = {e["src"]: e for e in p["entries"]}
    assert by[FILES[0]]["target"] == "Michael Jackson/Season 1983/s1983e001.mp4"
    assert by[FILES[1]]["target"] == "Madonna/Season 9999/s9999e001.mkv"
    assert [s for s, _ in p["unparsed"]] == [FILES[3]]
    assert [len(e["tracks"]) for e in p["entries"] if e["title"] == "Frozen"] == [0]
    links, clashes = mv.global_links(p["entries"])
    assert links == {"Michael Jackson - Thriller.mp4": (FILES[0], "7"), "Madonna - Vogue.mkv": (FILES[1], "8")}
    assert not clashes


def test_episode_numbers_stay_when_files_are_added():
    first = plan(FILES[:1] + ["music-videos/C1/Madonna - Zebra (1998).mp4"])
    again = plan(FILES[:1] + ["music-videos/C1/Madonna - Zebra (1998).mp4", "music-videos/C1/Madonna - Alpha (1998).mp4"],
                 state=first["state"])
    by = {e["title"]: e["ep"] for e in again["entries"]}
    assert by["Zebra"] == 1 and by["Alpha"] == 2  # sorts first, but the number is taken


def test_artist_folder_name_is_fixed_once_seen():
    a = plan(["music-videos/C1/the madonna - A (1990).mp4"])
    b = plan(["music-videos/C1/Madonna - A (1990).mp4", "music-videos/C1/Madonna - B (1990).mp4",
              "music-videos/C1/the madonna - A (1990).mp4"], state=a["state"])
    assert {e["artist_dir"] for e in b["entries"]} == {"the madonna"}


def test_override_fixes_and_skips():
    rules = [(FILES[3], {"artist": "Queen", "title": "Radio Ga Ga", "year": 1984}), (FILES[2], {"skip": True})]
    p = plan(FILES, rules)
    assert not p["unparsed"] and p["skipped"] == [FILES[2]]
    assert any(e["artist"] == "Queen" and e["season"] == 1984 and e["origin"] == "override" for e in p["entries"])


def test_pilot_is_distinct_artists_with_an_unknown_year():
    p = plan(FILES)
    pilot = mv.pick_pilot(p["entries"])
    assert {e["artist"] for e in pilot} == {"Madonna", "Michael Jackson"}
    assert pilot[0]["season"] == mv.UNKNOWN_SEASON


class FakePlex:
    def __init__(self, url, token):
        self.refreshed = []

    def tracks(self):
        return mv.parse_tracks(TRACKS_XML)

    def artists(self):
        return {}

    def call(self, path, method="GET", params=None):
        self.refreshed.append(path)


def make_data(tmp_path):
    data = tmp_path / "data"
    c1 = data / "music-videos" / "Music Video Collection"
    c1.mkdir(parents=True)
    (data / "music-videos" / "Music Video Collection 2").mkdir()
    (data / "music-videos" / "Music Video Collection 2" / "Prince - Kiss (1986).mp4").write_bytes(b"k")
    (data / "music-videos" / "Concerts").mkdir()
    (data / "music-videos" / "Concerts" / "Queen - Live.mkv").write_bytes(b"x")
    for n in ["Michael Jackson - Thriller (1983).mp4", "Madonna - Vogue.mkv", "Madonna - Frozen (1998).mp4", "junk.mp4"]:
        (c1 / n).write_bytes(b"video " + n.encode())
    return data


def run(data, mode, monkeypatch, **kw):
    monkeypatch.setenv("PLEX_TOKEN", "t")
    monkeypatch.setattr(mv, "Plex", FakePlex)
    mv.cmd_run(argparse.Namespace(data=str(data), plex="http://x", mode=mode, source=None,
                                  max_prune_share=kw.get("max_prune_share", mv.MAX_PRUNE_SHARE),
                                  max_delete_share=kw.get("max_delete_share", mv.MAX_DELETE_SHARE)))


def test_dry_run_writes_only_report_and_overrides(tmp_path, monkeypatch, capsys):
    data = make_data(tmp_path)
    run(data, "dry-run", monkeypatch)
    assert not (data / mv.MIRROR).exists() and not (data / mv.GLOBAL).exists()
    assert (data / mv.OVERRIDES).exists()
    summary = (data / mv.REPORT / "summary.txt").read_text()
    assert "matched a Plex track:   2" in summary and "unparsed:           1" in summary
    assert "Queen" not in (data / mv.REPORT / "proposed.tsv").read_text()  # Concerts is out of scope


def test_apply_links_prunes_and_never_touches_originals(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    orig = data / "music-videos" / "Music Video Collection" / "Madonna - Vogue.mkv"
    run(data, "apply", monkeypatch)
    m = data / mv.MIRROR / "Madonna" / "Season 9999" / "s9999e001.mkv"
    g = data / mv.GLOBAL / "Madonna - Vogue.mkv"
    assert os.path.samefile(m, orig) and os.path.samefile(g, orig) and orig.stat().st_nlink == 3
    assert "<title>Vogue</title>" in m.with_suffix(".nfo").read_text()
    assert (data / mv.MIRROR / "Madonna" / "tvshow.nfo").exists()
    # a generated poster survives, a stale file inside the mirror goes, the original stays
    (data / mv.MIRROR / "Madonna" / "poster.jpg").write_bytes(b"p")
    (data / mv.MIRROR / "Madonna" / "stale.mkv").write_bytes(b"s")
    # subgen drops .srt files next to new videos: prune removes them from both folders
    (data / mv.GLOBAL / "Madonna - Vogue.srt").write_text("1")
    (data / mv.MIRROR / "Madonna" / "Season 9999" / "s9999e001.srt").write_text("1")
    run(data, "apply", monkeypatch)
    assert not (data / mv.GLOBAL / "Madonna - Vogue.srt").exists()
    assert not (data / mv.MIRROR / "Madonna" / "Season 9999" / "s9999e001.srt").exists()
    assert g.exists() and m.exists()
    assert (data / mv.MIRROR / "Madonna" / "poster.jpg").exists() and not (data / mv.MIRROR / "Madonna" / "stale.mkv").exists()
    # skipping a video removes its links but never the original
    (data / mv.OVERRIDES).write_text("music-videos/Music Video Collection/Madonna - Vogue.mkv\tskip\n")
    run(data, "apply", monkeypatch)
    assert orig.exists() and not m.exists() and not g.exists()


def test_pilot_links_few_and_keeps_preview_numbers(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    run(data, "pilot", monkeypatch)
    assert (data / mv.MIRROR / "Madonna" / "Season 9999" / "s9999e001.mkv").exists()
    assert not list((data / mv.MIRROR / "Madonna").glob("Season 1998/*"))  # Frozen is not matched: not in the pilot
    run(data, "apply", monkeypatch)
    assert (data / mv.MIRROR / "Madonna" / "Season 1998" / "s1998e001.mp4").exists()


def test_refuses_a_folder_that_is_not_a_mirror(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    (data / mv.MIRROR).mkdir(parents=True)
    (data / mv.MIRROR / "precious.txt").write_text("x")
    with pytest.raises(SystemExit):
        run(data, "apply", monkeypatch)
    assert (data / mv.MIRROR / "precious.txt").exists()


C1 = "Music Video Collection"


def test_unreadable_folder_refuses_before_any_prune(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    run(data, "apply", monkeypatch)
    real = os.walk

    def failing(top, topdown=True, onerror=None, followlinks=False):
        if onerror and os.path.basename(top) == C1:
            onerror(OSError(5, "Input/output error", top))
        return real(top, topdown, onerror, followlinks)

    monkeypatch.setattr(mv.os, "walk", failing)
    with pytest.raises(SystemExit, match="cannot read"):
        run(data, "apply", monkeypatch)
    monkeypatch.undo()
    assert (data / mv.GLOBAL / "Madonna - Vogue.mkv").exists()


def test_empty_source_refuses(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    run(data, "apply", monkeypatch)
    (data / "music-videos" / "Music Video Collection 2" / "Prince - Kiss (1986).mp4").unlink()
    with pytest.raises(SystemExit, match="has no videos"):
        run(data, "apply", monkeypatch)
    assert (data / mv.MIRROR / "Prince").exists()


def test_large_prune_is_refused_unless_allowed(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    c1 = data / "music-videos" / C1
    for i in range(30):
        (c1 / f"Artist{i} - Song{i} (1990).mp4").write_bytes(b"v%d" % i)
    run(data, "apply", monkeypatch)
    links = list((data / mv.MIRROR).glob("*/Season */*.mp4"))
    assert len(links) >= 30
    for f in list(c1.glob("Artist*"))[:20]:
        f.unlink()
    with pytest.raises(SystemExit, match="would prune"):
        run(data, "apply", monkeypatch)
    assert len(list((data / mv.MIRROR).glob("*/Season */*.mp4"))) == len(links)
    run(data, "apply", monkeypatch, max_prune_share=1)
    assert len(list((data / mv.MIRROR).glob("*/Season */*.mp4"))) == len(links) - 20


def test_override_artist_renames_folder_and_show_title():
    a = plan(["music-videos/C1/Beyonce - Halo (2009).mp4"])
    assert a["entries"][0]["artist_dir"] == "Beyonce"
    b = plan(["music-videos/C1/Beyonce - Halo (2009).mp4"],
             rules=[("music-videos/C1/*", {"artist": "Beyoncé"})], state=a["state"])
    e = b["entries"][0]
    assert e["artist_dir"] == "Beyoncé" and b["state"].names["beyonce"] == "Beyoncé"
    _w, texts = mv.mirror_files(b["entries"])
    assert "<title>Beyoncé</title>" in texts["Beyoncé/tvshow.nfo"]
    assert mv.rename_artist_dirs  # used by cmd_run


def test_show_title_is_the_artist_name_not_the_folder_name():
    p = plan(["music-videos/C1/x.mp4"], rules=[("music-videos/C1/x.mp4", {"artist": "AC/DC", "title": "Thunderstruck"})])
    _w, texts = mv.mirror_files(p["entries"])
    assert "<title>AC/DC</title>" in texts["AC-DC/tvshow.nfo"] and "title: AC/DC" in texts["AC-DC/.plexmatch"]


def test_override_after_pilot_renames_the_folder(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    run(data, "pilot", monkeypatch)
    assert (data / mv.MIRROR / "Madonna").is_dir()
    (data / mv.OVERRIDES).write_text("music-videos/Music Video Collection/Madonna - Vogue.mkv\tartist=Madonna!\n")
    run(data, "apply", monkeypatch)
    assert not (data / mv.MIRROR / "Madonna").exists() and (data / mv.MIRROR / "Madonna!").is_dir()
    assert "<title>Madonna!</title>" in (data / mv.MIRROR / "Madonna!" / "tvshow.nfo").read_text()


def test_second_run_is_refused_while_the_first_holds_the_lock(tmp_path, monkeypatch):
    import fcntl
    data = make_data(tmp_path)
    run(data, "dry-run", monkeypatch)
    with open(data / mv.LOCK, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="lock"):
            run(data, "apply", monkeypatch)
    assert not (data / mv.MIRROR).exists()


def test_a_source_on_another_filesystem_is_refused(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    real = os.stat

    class R:
        def __init__(self, r):
            self.__dict__["r"] = r
            self.st_dev = 999

        def __getattr__(self, k):
            return getattr(self.r, k)

    def fake(path, *a, **k):
        r = real(path, *a, **k)
        return R(r) if "Collection 2" in str(path) and "_plex" not in str(path) else r

    monkeypatch.setattr(mv.os, "stat", fake)
    with pytest.raises(SystemExit, match="another filesystem"):
        run(data, "apply", monkeypatch)
    monkeypatch.undo()
    assert not (data / mv.MIRROR / mv.MARKER).exists()


def test_srt_files_do_not_trip_the_prune_guard(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    c1 = data / "music-videos" / C1
    for i in range(30):
        (c1 / f"Artist{i} - Song{i} (1990).mp4").write_bytes(b"v%d" % i)
    run(data, "apply", monkeypatch)
    links = list((data / mv.MIRROR).glob("*/Season */*.mp4"))
    for n in list((data / mv.MIRROR).glob("*/Season */*.mp4")):
        n.with_suffix(".en.srt").write_text("1")
        n.with_suffix(".no.srt").write_text("1")
    for g in (data / mv.GLOBAL).glob("*.mp4"):
        g.with_suffix(".en.srt").write_text("1")
    run(data, "apply", monkeypatch)
    assert len(list((data / mv.MIRROR).glob("*/Season */*.mp4"))) == len(links)


def test_state_round_trips_backslash_and_tab(tmp_path):
    st = mv.State()
    st.names["acdc"] = "AC\\DC"
    st.episode("acdc", 1990, "dir\\a\tb\nc.mp4")
    f = str(tmp_path / "state")
    st.save(f)
    back = mv.State.load(f)
    assert back.names == st.names and back.eps == st.eps
    back.save(f)
    assert mv.State.load(f).names == st.names


# --- real names from the pilot and the dry run ---------------------------------------------------------

@pytest.mark.parametrize("name,want", [
    ("50 Cent-In Da Club 1080i-iLL", ("50 Cent", "In Da Club", None)),
    ("Britney Spears-Toxic (MV) 1080i-CtrlHD", ("Britney Spears", "Toxic", None)),
    ("Beyonce Feat. Sean Paul-Baby Boy (MV) 1080i-CtrlHD", ("Beyonce", "Baby Boy", None)),
    ("Angels_And_Airwaves-The_Adventure-HDTV.0000", ("Angels And Airwaves", "The Adventure", None)),
    ("Sean.Paul-Temperature.(MV).1080i-CtrlHD", ("Sean Paul", "Temperature", None)),
    ("R. Kelly-Ignition (MV) 1080i - AdHD", ("R. Kelly", "Ignition", None)),
    ("Enigma- Principles Of Lust (1991)", ("Enigma", "Principles Of Lust", 1991)),
    ("Fleetwood Mac - Little Lies (DD5.1-MHD-1440x1080i", ("Fleetwood Mac", "Little Lies", None)),
    ("Rihanna - Umbrella [Orange Vers] (2007) [720p]", ("Rihanna", "Umbrella", 2007)),
    ("Phil Collins - Traffic (Live ...) 2003{1920x1088 Hd", ("Phil Collins", "Traffic (Live ...)", 2003)),
    ("Someone - Save Me (DD5.1-MHD", ("Someone", "Save Me", None)),
    ("Someone - Song 1080i ~iLL~", ("Someone", "Song", None)),
    ("Someone - Song ~iLL~ 1080i", ("Someone", "Song", None)),
    ("A-Ha - Take On Me", ("A-Ha", "Take On Me", None)),
    ("N-Trance - Set You Free", ("N-Trance", "Set You Free", None)),
    ("Jay-Z - Empire State Of Mind", ("Jay-Z", "Empire State Of Mind", None)),
])
def test_real_scene_names(name, want):
    assert mv.parse_name(name, "") == want


@pytest.mark.parametrize("name", ["Jay-Z Empire State Of Mind", "N-Trance Set You Free", "A-Ha Take On Me", "Abba-Waterloo"])
def test_ambiguous_hyphen_stays_unparsed(name):
    with pytest.raises(ValueError):
        mv.parse_name(name, "")


@pytest.mark.parametrize("stem", ["X - Y (a (b", "X - Y) z", "X - Umbrella [", "X - T [a] (b"])
def test_no_unbalanced_brackets(stem):
    a, t, _ = mv.parse_name(stem, "")
    for s in (a, t):
        assert all(s.count(o) == s.count(c) for o, c in ("()", "[]", "{}"))


COMP_XML = b"""<MediaContainer>
<Track title="Take On Me" grandparentTitle="Various Artists" grandparentRatingKey="90" originalTitle="a-ha">
 <Media><Part file="/m/VA/Hits/01 Take On Me.mp3"/></Media></Track>
<Track title="Don't Lie" grandparentTitle="Various Artists" grandparentRatingKey="90" originalTitle="Black Eyed Peas">
 <Media><Part file="/m/VA/Hits/02 Don't Lie.mp3"/></Media></Track>
<Track title="Goody Two Shoes" grandparentTitle="Various Artists" grandparentRatingKey="90" originalTitle="Adam Ant">
 <Media><Part file="/m/VA/Hits/03 Goody Two Shoes.mp3"/></Media></Track>
<Track title="Take On Me" grandparentTitle="a-ha" grandparentRatingKey="5" originalTitle="">
 <Media><Part file="/m/aha/Hunting High/04 Take On Me.mp3"/></Media></Track>
</MediaContainer>"""
ARTISTS_XML = b"""<MediaContainer>
<Directory ratingKey="90" title="Various Artists"/><Directory ratingKey="5" title="a-ha"/>
<Directory ratingKey="6" title="Black Eyed Peas"/></MediaContainer>"""


def comp_plan(files):
    return mv.build_plan(files, SRCS, [], mv.State(), mv.parse_tracks(COMP_XML), mv.parse_artists(ARTISTS_XML))


def test_global_link_uses_the_performer_never_various_artists():
    base = "music-videos/C1/"
    p = comp_plan([base + "a-ha - Take On Me.mp4", base + "Black Eyed Peas - Don't Lie.ts",
                   base + "Adam Ant - Goody Two Shoes.mp4"])
    links, _ = mv.global_links(p["entries"])
    assert {t: k for t, (_s, k) in links.items()} == {"a-ha - Take On Me.mp4": "5", "Black Eyed Peas - Don't Lie.ts": "6"}
    # Adam Ant has no artist page: matched, but no global link
    adam = next(e for e in p["entries"] if e["artist"] == "Adam Ant")
    assert adam["tracks"] and adam["global"] is None
    assert not any("Various" in t for t in links)


def test_pilot_only_picks_videos_that_get_a_link():
    base = "music-videos/C1/"
    p = comp_plan([base + "Adam Ant - Goody Two Shoes.mp4", base + "a-ha - Take On Me.mp4"])
    assert [e["artist"] for e in mv.pick_pilot(p["entries"])] == ["a-ha"]


def test_report_counts_matched_videos_without_a_global_link(tmp_path):
    base = "music-videos/C1/"
    p = comp_plan([base + "Adam Ant - Goody Two Shoes.mp4"])
    mv.write_report(str(tmp_path), p, "dry-run", [], [])
    assert "no global link:         1" in (tmp_path / "summary.txt").read_text()


HY_XML = b"""<MediaContainer>
<Track title="Smooth" grandparentTitle="Santana" grandparentRatingKey="7" originalTitle="Rob Thomas">
 <Media><Part file="/m/Santana/Supernatural/09 Smooth.mp3"/></Media></Track>
<Track title="In Da Club" grandparentTitle="50 Cent" grandparentRatingKey="8" originalTitle="">
 <Media><Part file="/m/50/In Da Club.mp3"/></Media></Track>
<Track title="Oxygene" grandparentTitle="Various Artists" grandparentRatingKey="90" originalTitle="Jean-Michel Jarre">
 <Media><Part file="/m/VA/Oxygene.mp3"/></Media></Track>
</MediaContainer>"""


def hy_plan(files):
    return mv.build_plan([("music-videos/C1/" + f) for f in files], SRCS, [], mv.State(), mv.parse_tracks(HY_XML),
                         mv.parse_artists(ARTISTS_XML))


@pytest.mark.parametrize("name", ["Olivia Newton-John Physical", "Sophie Ellis-Bextor Murder On The Dancefloor",
                                  "Jean-Michel Jarre Oxygene", "Run-DMC Walk This Way", "The Offspring Self-Esteem",
                                  "Some Song -Live", "Some Song- Remix"])
def test_bare_hyphen_unknown_artist_is_unparsed(name):
    p = hy_plan([name + ".mp4"])
    assert p["entries"] == [] and p["unparsed"] == [("music-videos/C1/" + name + ".mp4", "hyphen split is a guess, artist not in Plex")]


def test_bare_hyphen_kept_when_plex_knows_the_artist():
    p = hy_plan(["50 Cent-In Da Club.mp4"])
    assert [(e["artist"], e["title"]) for e in p["entries"]] == [("50 Cent", "In Da Club")]


def test_duet_without_an_artist_page_has_no_link():
    p = hy_plan(["Rob Thomas - Smooth.mp4"])
    e = p["entries"][0]
    assert e["tracks"] and e["global"] is None and "no artist page" in e["global_reason"]


OST_XML = b"""<MediaContainer>
<Track title="Footloose" grandparentTitle="Original Motion Picture Soundtrack" grandparentRatingKey="95" originalTitle="Kenny Loggins">
 <Media><Part file="/m/OST/01 Footloose.mp3"/></Media></Track>
<Track title="Song B" grandparentTitle="Original Motion Picture Soundtrack" grandparentRatingKey="95" originalTitle="Deniece Williams">
 <Media><Part file="/m/OST/02 B.mp3"/></Media></Track>
<Track title="Song C" grandparentTitle="Original Motion Picture Soundtrack" grandparentRatingKey="95" originalTitle="Bonnie Tyler">
 <Media><Part file="/m/OST/03 C.mp3"/></Media></Track>
</MediaContainer>"""


def test_soundtrack_album_artist_never_names_the_link():
    p = mv.build_plan(["music-videos/C1/Kenny Loggins - Footloose.mp4"], SRCS, [], mv.State(), mv.parse_tracks(OST_XML), {})
    e = p["entries"][0]
    assert e["tracks"] and e["global"] is None
    assert "no artist page" in e["global_reason"]


def test_no_link_reason_names_the_real_cause(tmp_path):
    p = comp_plan(["music-videos/C1/Adam Ant - Goody Two Shoes.mp4"])
    assert "no artist page" in p["entries"][0]["global_reason"]
    e = {"artist": "Various Artists", "tracks": [{"artist": "X"}]}
    assert mv.global_why(e, {}) == (None, "the video's artist is a compilation name")
    mv.write_report(str(tmp_path), p, "dry-run", [], [])
    assert "none: no track with the performer as album artist" in (tmp_path / "matched.tsv").read_text()


@pytest.mark.parametrize("name,title", [
    ("Queen - Bohemian Rhapsody (Live Aid 720p)", "Bohemian Rhapsody (Live Aid)"),
    ("U2 - One (Live, 1080i)", "One (Live)"),
    ("Queen - Bohemian Rhapsody [Live Aid 720p]", "Bohemian Rhapsody"),  # [..] is always dropped as tags
    ("Queen - Bohemian Rhapsody (Live Aid) 720p x264", "Bohemian Rhapsody (Live Aid)"),
    ("Queen - Bohemian Rhapsody (Official Video 720p)", "Bohemian Rhapsody"),
    ("Queen - Bohemian Rhapsody 720p", "Bohemian Rhapsody"),
])
def test_tag_inside_a_live_group_keeps_the_group(name, title):
    assert mv.parse_name(name)[:2] == (name.split(" - ")[0], title)


LIVE_XML = b"""<MediaContainer>
<Track title="Bohemian Rhapsody" grandparentTitle="Queen" grandparentRatingKey="1"><Media><Part file="/m/Q/a.mp3"/></Media></Track>
<Track title="Bohemian Rhapsody (Live Aid)" grandparentTitle="Queen" grandparentRatingKey="1"><Media><Part file="/m/Q/b.mp3"/></Media></Track>
</MediaContainer>"""


def test_live_video_with_tag_matches_the_live_track():
    p = mv.build_plan(["music-videos/C1/Queen - Bohemian Rhapsody (Live Aid 720p).mp4"], SRCS, [], mv.State(),
                      mv.parse_tracks(LIVE_XML), {})
    e = p["entries"][0]
    assert e["title"] == "Bohemian Rhapsody (Live Aid)"
    assert [t["title"] for t in e["tracks"]] == ["Bohemian Rhapsody (Live Aid)"]
    assert e["global"][1] == "Bohemian Rhapsody (Live Aid)"


PARTIAL_XML = b"""<MediaContainer>
<Track title="Take My Breath Away" grandparentTitle="Top Gun (Original Motion Picture Soundtrack)" grandparentRatingKey="9" originalTitle="Berlin"><Media><Part file="/m/T/1.mp3"/></Media></Track>
<Track title="Danger Zone" grandparentTitle="Top Gun (Original Motion Picture Soundtrack)" grandparentRatingKey="9" originalTitle="Kenny Loggins"><Media><Part file="/m/T/2.mp3"/></Media></Track>
</MediaContainer>"""

ONE_XML = b"""<MediaContainer>
<Track title="Take My Breath Away" grandparentTitle="Greatest Hits Of The 80s" grandparentRatingKey="8" originalTitle="Berlin"><Media><Part file="/m/H/1.mp3"/></Media></Track>
</MediaContainer>"""

HITS_XML = b"""<MediaContainer>
<Track title="Song A" grandparentTitle="Greatest Hits Of The 80s" grandparentRatingKey="8" originalTitle="Berlin"><Media><Part file="/m/H/1.mp3"/></Media></Track>
<Track title="Song B" grandparentTitle="Greatest Hits Of The 80s" grandparentRatingKey="8" originalTitle="Kenny Loggins"><Media><Part file="/m/H/2.mp3"/></Media></Track>
</MediaContainer>"""


@pytest.mark.parametrize("xml,video", [(PARTIAL_XML, "Berlin - Take My Breath Away"),
                                       (PARTIAL_XML, "Kenny Loggins - Danger Zone"),
                                       (ONE_XML, "Berlin - Take My Breath Away"),
                                       (HITS_XML, "Berlin - Song A")])
def test_partly_present_compilation_never_names_a_link(xml, video):
    p = mv.build_plan(["music-videos/C1/" + video + ".mp4"], SRCS, [], mv.State(), mv.parse_tracks(xml), {})
    e = p["entries"][0]
    assert e["tracks"] and e["global"] is None and "no artist page" in e["global_reason"]


# --- a delete in Plex sticks ---------------------------------------------------------------------------

VOGUE = "music-videos/Music Video Collection/Madonna - Vogue.mkv"
THRILLER = "music-videos/Music Video Collection/Michael Jackson - Thriller (1983).mp4"


def tv(data, *parts):
    return data.joinpath(mv.MIRROR, *parts)


def hidden_file(data):
    return (data / mv.HIDDEN).read_text()


def applied(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    run(data, "apply", monkeypatch)
    return data


def test_delete_in_tv_mirror_hides_the_video_everywhere(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    orig = data / VOGUE
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    run(data, "apply", monkeypatch)
    assert not tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()
    assert not (data / mv.GLOBAL / "Madonna - Vogue.mkv").exists()
    assert orig.exists() and orig.read_bytes() == b"video Madonna - Vogue.mkv" and orig.stat().st_nlink == 1
    assert f"all\t{VOGUE}\t" in hidden_file(data)
    run(data, "apply", monkeypatch)  # stays hidden on the next nightly run
    assert not tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()
    assert "hidden (deleted in Plex): 1" in (data / mv.REPORT / "summary.txt").read_text()
    assert VOGUE in (data / mv.REPORT / "summary.txt").read_text()
    assert tv(data, "Michael Jackson", "Season 1983", "s1983e001.mp4").exists()


def test_delete_from_global_only_drops_the_global_link(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.GLOBAL / "Madonna - Vogue.mkv").unlink()
    run(data, "apply", monkeypatch)
    run(data, "apply", monkeypatch)
    assert not (data / mv.GLOBAL / "Madonna - Vogue.mkv").exists()
    assert tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()
    assert f"global\t{VOGUE}\t" in hidden_file(data)
    # the TV link going too upgrades the line to "all"
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    run(data, "apply", monkeypatch)
    assert f"all\t{VOGUE}" in hidden_file(data) and f"global\t{VOGUE}" not in hidden_file(data)


def test_removing_the_line_brings_the_video_back(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    run(data, "apply", monkeypatch)
    lines = [ln for ln in hidden_file(data).splitlines() if VOGUE not in ln]
    (data / mv.HIDDEN).write_text("\n".join(lines) + "\n")
    run(data, "apply", monkeypatch)
    assert tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()  # same episode number
    assert (data / mv.GLOBAL / "Madonna - Vogue.mkv").exists()


def test_hidden_episode_numbers_are_not_reused(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    run(data, "apply", monkeypatch)
    (data / "music-videos" / C1 / "Madonna - Zed.mkv").write_bytes(b"z")
    run(data, "apply", monkeypatch)
    assert tv(data, "Madonna", "Season 9999", "s9999e002.mkv").exists()
    assert not tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()


def test_dry_run_and_pilot_report_but_never_record(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    for mode in ("dry-run", "pilot"):
        run(data, mode, monkeypatch)
        assert not (data / mv.HIDDEN).exists()
        assert not tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()  # not recreated either
    run(data, "apply", monkeypatch)
    assert VOGUE in hidden_file(data)


def test_plex_removing_sidecars_or_an_empty_folder(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    nfo = tv(data, "Madonna", "Season 9999", "s9999e001.nfo")
    nfo.unlink()
    tv(data, "Madonna", "tvshow.nfo").unlink()
    run(data, "apply", monkeypatch)
    assert nfo.exists() and tv(data, "Madonna", "tvshow.nfo").exists()  # regenerated, not a deletion
    assert not (data / mv.HIDDEN).exists()
    # Plex deletes the video and its whole season folder
    import shutil
    shutil.rmtree(tv(data, "Madonna", "Season 9999"))
    run(data, "apply", monkeypatch)
    assert VOGUE in hidden_file(data) and not tv(data, "Madonna", "Season 9999").exists()
    # a leftover .nfo of a hidden video is removed (Plex deleted only the video file)
    tv(data, "Madonna", "Season 1998", "s1998e001.mp4").unlink()
    run(data, "apply", monkeypatch)
    assert not tv(data, "Madonna", "Season 1998").exists()


def test_leftover_nfo_of_a_hidden_video_is_removed(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    tv(data, "Michael Jackson", "Season 1983", "s1983e001.mp4").unlink()
    run(data, "apply", monkeypatch)
    assert not list((data / mv.MIRROR / "Michael Jackson").glob("Season 1983/*"))


def test_our_own_prune_is_not_a_deletion(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.OVERRIDES).write_text(VOGUE + "\tskip\n")
    run(data, "apply", monkeypatch)
    (data / mv.OVERRIDES).write_text("")
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()


def test_artist_rename_and_changed_override_are_not_deletions(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna Ciccone\n")
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tyear=1990\n")
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert list((data / mv.MIRROR).glob("*/Season 1990/*.mkv"))


def test_replaced_or_renamed_source_is_not_a_deletion(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    src = data / VOGUE
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    src.unlink()
    src.write_bytes(b"a new encode")  # another file at the same path
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert tv(data, "Madonna", "Season 9999", "s9999e001.mkv").read_bytes() == b"a new encode"
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    src.rename(src.with_name("Madonna - Vogue (1990).mkv"))
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()


def test_missing_or_empty_mirror_records_nothing(tmp_path, monkeypatch):
    import shutil
    data = applied(tmp_path, monkeypatch)
    for f in list(tv(data).glob("*/Season */*.m*")):
        f.unlink()
    run(data, "apply", monkeypatch)  # an empty mirror: everything is linked again
    assert not (data / mv.HIDDEN).exists() and tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()
    shutil.rmtree(data / mv.GLOBAL)
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists() and (data / mv.GLOBAL / "Madonna - Vogue.mkv").exists()


def test_unreadable_mirror_folder_refuses(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    real = os.lstat
    bad = str(tv(data, "Madonna"))

    def lstat(p, *a, **k):
        if str(p).startswith(bad):
            raise OSError(5, "Input/output error", str(p))
        return real(p, *a, **k)

    monkeypatch.setattr(mv.os, "lstat", lstat)
    with pytest.raises(SystemExit, match="cannot read"):
        run(data, "apply", monkeypatch)
    monkeypatch.undo()
    assert not (data / mv.HIDDEN).exists()


def test_interrupted_earlier_run_records_nothing(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.RUNNING).write_text("")  # left behind by a crash
    tv(data, "Madonna", "Season 9999", "s9999e001.mkv").unlink()
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists() and not (data / mv.RUNNING).exists()


def many(tmp_path, monkeypatch, n=60):
    data = make_data(tmp_path)
    for i in range(n):
        (data / "music-videos" / C1 / f"Artist{i} - Song{i} (1990).mp4").write_bytes(b"v%d" % i)
    run(data, "apply", monkeypatch)
    return data


def test_mass_deletion_is_refused_unless_allowed(tmp_path, monkeypatch):
    data = many(tmp_path, monkeypatch)
    gone = sorted(tv(data).glob("Artist*/Season */*.mp4"))[:20]
    for f in gone:
        f.unlink()
    with pytest.raises(SystemExit, match="Nothing is recorded or changed"):
        run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists() and not any(f.exists() for f in gone)
    run(data, "dry-run", monkeypatch)  # reports instead of failing
    run(data, "apply", monkeypatch, max_delete_share=1)
    assert len([ln for ln in hidden_file(data).splitlines() if ln.startswith("all\t")]) == 20


def test_a_normal_handful_is_fine(tmp_path, monkeypatch):
    data = many(tmp_path, monkeypatch)
    for f in sorted(tv(data).glob("Artist*/Season */*.mp4"))[:5]:
        f.unlink()
    run(data, "apply", monkeypatch)
    assert len([ln for ln in hidden_file(data).splitlines() if ln.startswith("all\t")]) == 5


def test_a_whole_artist_in_a_small_mirror_is_fine(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    c1 = data / "music-videos" / C1
    for i in range(10):
        (c1 / f"Madonna - Song{i} (1990).mp4").write_bytes(b"s%d" % i)
    (c1 / "Prince - X (1990).mp4").write_bytes(b"x")
    run(data, "apply", monkeypatch)
    for f in list(tv(data, "Madonna").glob("Season */*.m*")):
        f.unlink()
    run(data, "apply", monkeypatch)
    assert len([ln for ln in hidden_file(data).splitlines() if ln.startswith("all\t")]) == 12
    assert tv(data, "Prince").exists() and tv(data, "Michael Jackson").exists()


def test_hidden_file_problems_are_reported(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.HIDDEN).write_text("# c\nnonsense\n")
    run(data, "dry-run", monkeypatch)
    assert "hidden file line 2 ignored" in (data / mv.REPORT / "summary.txt").read_text()


def test_state_keeps_links_round_trip(tmp_path):
    st = mv.State()
    st.links[("M", "A\tb/x.mp4")] = ("music-videos/C/a\\b.mp4", 42)
    st.save(str(tmp_path / "s"))
    assert mv.State.load(str(tmp_path / "s")).links == st.links


def test_same_key_rename_by_pilot_is_not_a_deletion_in_the_next_apply(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna!\n")
    run(data, "pilot", monkeypatch)  # renames the folder Madonna -> Madonna!
    assert tv(data, "Madonna!").exists() and not tv(data, "Madonna").exists()
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert list(tv(data, "Madonna!").glob("Season */*.mkv"))


def test_prune_refusal_after_an_artist_rename_records_nothing_later(tmp_path, monkeypatch):
    data = many(tmp_path, monkeypatch)
    off = tmp_path / "offline"
    off.mkdir()
    srcs = sorted((data / "music-videos" / C1).glob("Artist*.mp4"))[:20]
    for s in srcs:
        s.rename(off / s.name)  # a source that is partly offline
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna!\n")
    with pytest.raises(SystemExit, match="would prune"):
        run(data, "apply", monkeypatch)
    assert tv(data, "Madonna!").exists()  # renamed before the refusal
    assert (data / mv.RUNNING).exists()  # so the next run must record nothing
    for s in srcs:
        (off / s.name).rename(s)
    (data / mv.OVERRIDES).write_text("")
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert not (data / mv.RUNNING).exists()


def test_pilot_rename_then_revert_is_not_a_deletion(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna!\n")
    run(data, "pilot", monkeypatch)  # folder Madonna -> Madonna!, state.links still name Madonna/
    assert tv(data, "Madonna!").exists() and not tv(data, "Madonna").exists()
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna\n")  # back to the name the last apply used
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert list(tv(data, "Madonna").glob("Season */*.mkv"))
    assert not tv(data, "Madonna!").exists()


def test_crashed_rename_then_pilot_then_revert_is_not_a_deletion(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna!\n")
    (data / mv.RUNNING).touch()  # an apply renamed, then died
    tv(data, "Madonna").rename(tv(data, "Madonna!"))
    run(data, "pilot", monkeypatch)  # saves the new names and leaves the marker: only an apply clears it
    assert (data / mv.RUNNING).exists()
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna\n")
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert list(tv(data, "Madonna").glob("Season */*.mkv"))


def test_crash_after_prune_then_pilot_then_apply_is_not_a_deletion(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.OVERRIDES).write_text(VOGUE + "\tskip\n")
    def boom(*a, **k):
        raise RuntimeError("crash")
    with monkeypatch.context() as m:
        m.setattr(mv, "record_links", boom)
        with pytest.raises(RuntimeError):
            run(data, "apply", monkeypatch)  # pruned the Vogue link, died before recording it
    assert (data / mv.RUNNING).exists()
    (data / mv.OVERRIDES).write_text("")
    run(data, "pilot", monkeypatch)
    assert (data / mv.RUNNING).exists()  # a pilot does not refresh state.links, so it keeps the marker
    run(data, "apply", monkeypatch)
    assert not (data / mv.HIDDEN).exists()
    assert tv(data, "Madonna", "Season 9999", "s9999e001.mkv").exists()
    assert not (data / mv.RUNNING).exists()


def test_real_delete_in_a_collision_suffixed_folder_sticks(tmp_path, monkeypatch):
    data = make_data(tmp_path)
    (data / mv.OVERRIDES).parent.mkdir(parents=True)
    # two artists whose folder names collide: the second one gets a "(key)" suffix
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=<>\n{THRILLER}\tartist=Unknown\n")
    run(data, "apply", monkeypatch)
    suffixed = [p for p in (data / mv.MIRROR).iterdir() if p.name.startswith("Unknown (")]
    assert len(suffixed) == 2, sorted(p.name for p in (data / mv.MIRROR).iterdir())
    next(suffixed[0].glob("Season */*.m*")).unlink()
    run(data, "apply", monkeypatch)
    assert "\nall\t" in hidden_file(data)
    assert not list(suffixed[0].glob("Season */*.m*"))
    run(data, "apply", monkeypatch)  # stays hidden
    assert not list(suffixed[0].glob("Season */*.m*"))


def test_real_delete_still_counts_after_a_rename_apply(tmp_path, monkeypatch):
    data = applied(tmp_path, monkeypatch)
    (data / mv.OVERRIDES).write_text(f"{VOGUE}\tartist=Madonna!\n")
    run(data, "apply", monkeypatch)
    tv(data, "Madonna!", "Season 9999", "s9999e001.mkv").unlink()
    run(data, "apply", monkeypatch)
    assert f"all\t{VOGUE}\t" in hidden_file(data)
