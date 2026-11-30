from pathlib import Path

import pytest

from core.paths import build_destination, is_within
from core.renamer import FileRenamer, validate_scheme


def test_validate_scheme_flags_unknown_tokens_only():
    assert validate_scheme("{n} ({y})") == []
    assert validate_scheme("{n} - {episode}") == ["episode"]


def test_season_zero_keeps_episode_identifier():
    r = FileRenamer("{n}/Season {s}/{n} - {s00e00} - {t}")
    name = r.generate_new_name("Show.S00E01.mkv", {
        "type": "tv", "title": "Show", "season": 0, "episode": 1,
        "episode_title": "Pilot",
    })
    assert "Season 00" in name
    assert "S00E01" in name
    assert "Pilot" in name


def test_empty_tokens_do_not_leave_dangling_separators():
    r = FileRenamer("{n} - {s00e00} - {t}")
    name = r.generate_new_name("Show.S01E01.mkv", {
        "type": "tv", "title": "Show", "season": 1, "episode": 1,
    })
    assert not name.rstrip(".mkv").endswith("-")
    assert " - -" not in name

    r2 = FileRenamer("{n} ({y})")
    assert "()" not in r2.generate_new_name("Movie.mkv", {"type": "movie", "title": "Movie"})


@pytest.mark.parametrize("scheme", ["../{n}", "{n}/../../{n}", "/tmp/{n}"])
def test_scheme_cannot_escape_output_dir(tmp_path, scheme):
    r = FileRenamer(scheme)
    rel = r.generate_new_name("Movie.2024.mkv", {"type": "movie", "title": "Movie", "year": 2024})
    dest = build_destination(tmp_path / "out", rel)
    assert is_within(dest, (tmp_path / "out").resolve())


def test_technical_tokens_are_sanitized():
    r = FileRenamer("{n} - {vc}")
    name = r.generate_new_name("Movie.mkv", {
        "type": "movie", "title": "Movie", "vc": "V_MS/VFW/FOURCC",
    })
    assert "/" not in name


def test_rename_file_copy_onto_self_is_noop(tmp_path):
    src = tmp_path / "Movie.mkv"
    src.write_bytes(b"data")
    r = FileRenamer("{n}")
    dest = r.rename_file(str(src), {"type": "movie", "title": "Movie"},
                         output_dir=str(tmp_path), operation="copy")
    assert Path(dest) == src
    assert src.read_bytes() == b"data"
