from pathlib import Path

from core.version import get_version


def test_version_matches_version_file():
    root = Path(__file__).resolve().parents[1]
    assert get_version() == (root / "VERSION").read_text().strip()
    assert get_version() == "1.4"
