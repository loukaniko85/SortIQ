from core.matcher import parse_filename


def test_three_digit_episode_is_not_truncated():
    info = parse_filename("One.Piece.S20E105.1080p.mkv")
    assert info["season"] == 20
    assert info["episode"] == 105
    assert info["is_tv"]


def test_hyphen_separated_scene_name_is_tv():
    info = parse_filename("Breaking-Bad-S01E01.1080p.WEB-DL.mkv")
    assert info["is_tv"]
    assert info["season"] == 1
    assert info["episode"] == 1
    assert "Breaking Bad" in info["title"]


def test_anime_absolute_numbering():
    info = parse_filename("[SubsGroup] Show Name - 12 [1080p][ABCD1234].mkv")
    assert info["is_tv"]
    assert info["absolute_numbering"]
    assert info["episode"] == 12
    assert "SubsGroup" not in info["title"]


def test_multi_episode_stack_and_range():
    stacked = parse_filename("Show.S01E01E02E03.mkv")
    assert stacked["episodes"] == [1, 2, 3]
    ranged = parse_filename("Show.S01E01-03.mkv")
    assert ranged["episodes"] == [1, 2, 3]


def test_season_zero_special():
    info = parse_filename("Show.S00E01.1080p.mkv")
    assert info["season"] == 0
    assert info["episode"] == 1
    assert info["is_tv"]


def test_custom_pattern_takes_precedence():
    pattern = [{
        "name": "custom",
        "pattern": r"^(?P<title>.+?) \((?P<year>\d{4})\)$",
    }]
    info = parse_filename("Weird Name (1999).mkv", pattern)
    assert info["title"] == "Weird Name"
    assert info["year"] == 1999
