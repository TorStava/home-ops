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
