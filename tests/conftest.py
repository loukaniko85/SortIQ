"""Shared pytest fixtures. No network and no PyQt6 required for core/API tests."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Keep tests fully offline and deterministic.
os.environ.setdefault("TMDB_API_KEY", "test-key")
os.environ.setdefault("SORTIQ_AUTH_DISABLED", "0")
os.environ.pop("SORTIQ_CUSTOM_PATTERNS", None)
os.environ.pop("ANIDB_ENABLED", None)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Never let a test read or write the developer's real ~/.sortiq files."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    yield
