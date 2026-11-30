import xml.etree.ElementTree as ET

from core.nfo_writer import NFOWriter


def test_movie_nfo_with_null_overview_and_string_collection(tmp_path):
    path = NFOWriter().write(str(tmp_path / "Movie.mkv"), {
        "type": "movie",
        "title": "Movie",
        "tagline": None,
        "overview": None,
        "collection": "A Collection",
    })
    assert path is not None
    root = ET.parse(path).getroot()
    assert root.tag == "movie"
    assert root.findtext("title") == "Movie"


def test_movie_nfo_with_dict_collection(tmp_path):
    path = NFOWriter().write(str(tmp_path / "Movie.mkv"), {
        "type": "movie", "title": "Movie",
        "collection": {"name": "Collection", "overview": "Overview"},
    })
    assert path is not None
    assert ET.parse(path).getroot().find("set/name").text == "Collection"


def test_episode_nfo_season_zero(tmp_path):
    path = NFOWriter().write(str(tmp_path / "Show - S00E01.mkv"), {
        "type": "tv", "title": "Show", "season": 0, "episode": 1,
        "episode_title": "Pilot",
    })
    root = ET.parse(path).getroot()
    assert root.tag == "episodedetails"
    assert root.findtext("season") == "0"
