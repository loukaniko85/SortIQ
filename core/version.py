"""Single source of truth for the SortIQ version (the root VERSION file)."""

from pathlib import Path

_FALLBACK = "1.4"


def get_version() -> str:
    """Return the version from VERSION, falling back if it is unavailable."""
    try:
        return (Path(__file__).resolve().parents[1] / "VERSION").read_text(
            encoding="utf-8").strip() or _FALLBACK
    except Exception:
        return _FALLBACK
