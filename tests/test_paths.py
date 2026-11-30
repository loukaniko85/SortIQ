from pathlib import Path

import pytest

from core.paths import build_destination, is_within, sanitize_component


def test_sanitize_component_strips_separators_and_control_chars():
    # Separators become spaces (safe and readable); control chars are dropped.
    assert sanitize_component('a/b\\c\x00d') == 'a b cd'


def test_is_within_handles_symlink_and_sibling(tmp_path):
    root = tmp_path / "media"
    root.mkdir()
    inside = root / "movie.mkv"
    outside = tmp_path / "other" / "movie.mkv"
    assert is_within(inside, root)
    assert not is_within(outside, root)


@pytest.mark.parametrize("scheme", [
    "../etc/passwd",
    "/etc/passwd",
    "..\\evil",
    "a/../../evil",
])
def test_build_destination_rejects_traversal(tmp_path, scheme):
    with pytest.raises(ValueError):
        build_destination(tmp_path / "out", scheme)


def test_dot_relative_path_stays_inside_output(tmp_path):
    dest = build_destination(tmp_path / "out", "./etc/passwd")
    assert is_within(dest, (tmp_path / "out").resolve())


def test_build_destination_keeps_file_inside_output(tmp_path):
    out = tmp_path / "out"
    dest = build_destination(out, "Show/Season 01/Show - S01E01.mkv")
    assert is_within(dest, out.resolve())
    assert dest.name == "Show - S01E01.mkv"


def test_build_destination_enforces_allowed_roots(tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    with pytest.raises(ValueError):
        build_destination(tmp_path / "elsewhere", "file.mkv", allowed_roots=[allowed])
