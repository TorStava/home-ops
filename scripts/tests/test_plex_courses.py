import importlib.util
import pathlib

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
