import importlib.util
import pathlib
import pytest

spec = importlib.util.spec_from_file_location(
    "plex_courses", pathlib.Path(__file__).parents[1] / "plex-courses" / "plex_courses.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)

FILES = ["English/Course A/1.mp4", "EnglishPlus/B/1.mp4", "German/C/1.mp4"]


def test_exclude_drops_whole_folder_only():
    assert pc.exclude_paths(FILES, ["English"]) == FILES[1:]
    assert pc.exclude_paths(FILES, ["English/"]) == FILES[1:]


def test_exclude_none_keeps_all():
    assert pc.exclude_paths(FILES, None) == FILES
    assert pc.exclude_paths(FILES, [""]) == FILES


def test_exclude_nested_folder():
    assert pc.exclude_paths(FILES, ["English/Course A"]) == FILES[1:]


def test_exclude_normalizes_relative_forms():
    for form in ["./English", "English//", ".//English/", "English/./", "English/Course A/.."]:
        assert pc.exclude_paths(FILES, [form]) == FILES[1:], form


def test_exclude_rejects_escape():
    import pytest
    for form in ["..", "../English", "English/../.."]:
        with pytest.raises(ValueError):
            pc.exclude_paths(FILES, [form])


def _mk(root, rel, data=b"x"):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def _apply(src, dest, *extra):
    import argparse
    a = argparse.Namespace(src=str(src), dest=str(dest), prune=True, only=None, genre=None,
                           exclude=list(extra))
    pc.cmd_apply(a)


def test_apply_empty_plan_creates_dest_and_manifest(tmp_path):
    src = tmp_path / "video"
    _mk(src, "English/Course A/1.mp4")
    dest = tmp_path / "plex"
    _apply(src, dest, "./English")
    assert (dest / pc.MANIFEST).read_text() == ""


def test_apply_reassigned_show_drops_old_art(tmp_path):
    src = tmp_path / "video"
    _mk(src, "English/Drawing/1.mp4")
    _mk(src, "German/Drawing/1.mp4")
    dest = tmp_path / "plex"
    _apply(src, dest)
    owner = [l.split("\t")[1] for l in (dest / pc.MANIFEST).read_text().splitlines()
             if l.startswith("Drawing/")][0]
    assert owner.startswith("English/")
    (dest / "Drawing" / "poster.jpg").write_bytes(b"english cover")
    (dest / "Drawing" / "fanart.jpg").write_bytes(b"english fanart")
    _apply(src, dest, "English")
    assert not (dest / "Drawing" / "poster.jpg").exists()
    assert not (dest / "Drawing" / "fanart.jpg").exists()
    assert (dest / "Drawing" / "Season 01" / "s01e01.mp4").exists()


def test_apply_same_owner_keeps_art(tmp_path):
    src = tmp_path / "video"
    _mk(src, "German/Drawing/1.mp4")
    dest = tmp_path / "plex"
    _apply(src, dest)
    (dest / "Drawing" / "poster.jpg").write_bytes(b"p")
    _apply(src, dest)
    assert (dest / "Drawing" / "poster.jpg").read_bytes() == b"p"


def test_apply_only_matching_nothing_keeps_art(tmp_path):
    src = tmp_path / "video"
    _mk(src, "English/Drawing/1.mp4")
    _mk(src, "German/Drawing/1.mp4")
    dest = tmp_path / "plex"
    _apply(src, dest)
    (dest / "Drawing" / "poster.jpg").write_bytes(b"p")
    import argparse
    pc.cmd_apply(argparse.Namespace(src=str(src), dest=str(dest), prune=False, only="NoSuchCourse",
                                    genre=None, exclude=["English"]))
    assert (dest / "Drawing" / "poster.jpg").exists()


def test_show_keys_matches_by_mirror_folder():
    import xml.etree.ElementTree as ET
    root = ET.fromstring(
        '<MediaContainer>'
        '<Directory ratingKey="1" title="Drawing"><Location path="/x/_plex/courses-english/Drawing"/></Directory>'
        '<Directory ratingKey="2" title="Drawing"><Location path="/x/_plex/courses-video/Drawing"/></Directory>'
        '</MediaContainer>')
    assert pc.show_keys(root, "/mnt/tank/library/_plex/courses-video/") == {"Drawing": "2"}
    assert pc.show_keys(root, "/a/courses-english") == {"Drawing": "1"}


def test_apply_fresh_install_without_dest_parent(tmp_path):
    src = tmp_path / "video"
    _mk(src, "English/Course A/1.mp4")
    dest = tmp_path / "library" / "_plex" / "courses-english"
    _apply(src / "English", dest)
    assert (dest / pc.MANIFEST).exists()


def test_apply_tab_in_filename_survives_repeated_runs(tmp_path):
    src = tmp_path / "video"
    _mk(src, "German/Course/1 a\tb.mp4")
    dest = tmp_path / "plex"
    for _ in range(3):
        _apply(src, dest)
    (dest / "Course" / "poster.jpg").write_bytes(b"p")
    _apply(src, dest)
    assert (dest / "Course" / "poster.jpg").exists()
    rows = (dest / pc.MANIFEST).read_text().splitlines()
    assert all(r.count("\t") == 1 for r in rows)


def test_plan_exclude(tmp_path):
    import argparse
    src = tmp_path / "video"
    _mk(src, "English/Course A/1.mp4")
    _mk(src, "German/Course B/1.mp4")
    pc.cmd_plan(argparse.Namespace(src=str(src), from_list=None, out=str(tmp_path / "o"), exclude=["English"]))
    review = (tmp_path / "o" / "review.tsv").read_text()
    assert "Course B" in review and "Course A" not in review


def test_prune_refuses_dest_without_marker(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    _mk(src, "Course/01 a.mp4")
    _mk(dest, "unrelated/file.txt")
    with pytest.raises(SystemExit):
        _apply(src, dest)
    assert (dest / "unrelated/file.txt").exists()
    assert not (dest / pc.MARKER).exists()


def test_prune_after_marker_and_legacy_manifest(tmp_path):
    src, dest = tmp_path / "src", tmp_path / "dest"
    _mk(src, "Course/01 a.mp4")
    _apply(src, dest)  # empty DEST: allowed, writes the marker
    assert (dest / pc.MARKER).exists()
    _mk(dest, "stale/x.txt")
    _apply(src, dest)
    assert not (dest / "stale").exists() and (dest / pc.MARKER).exists()
    (dest / pc.MARKER).unlink()  # legacy mirror: manifest only
    _mk(dest, "stale/y.txt")
    _apply(src, dest)
    assert not (dest / "stale").exists()


def test_plain_apply_does_not_adopt_foreign_dest(tmp_path):
    import argparse
    src, dest = tmp_path / "src", tmp_path / "dest"
    _mk(src, "Course/01 a.mp4")
    _mk(dest, "family/photo.jpg")
    before = sorted(p.relative_to(dest) for p in dest.rglob("*"))
    a = argparse.Namespace(src=str(src), dest=str(dest), prune=False, only=None, genre=None, exclude=[])
    with pytest.raises(SystemExit):
        pc.cmd_apply(a)
    assert sorted(p.relative_to(dest) for p in dest.rglob("*")) == before
    with pytest.raises(SystemExit):
        _apply(src, dest)
    assert (dest / "family/photo.jpg").exists()
    (dest / pc.MARKER).touch()  # explicit adoption
    _apply(src, dest)
    assert not (dest / "family/photo.jpg").exists()
