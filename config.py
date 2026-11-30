"""
Configuration file for API keys and settings.
Environment variables override values here (e.g. TMDB_API_KEY for Docker).

Runtime settings are stored in ``~/.sortiq/settings.json``.  The GUI writes
some of them to environment variables as well so headless components (CLI,
API workers) see the same values without re-reading the file:

    SORTIQ_LANGUAGE, SORTIQ_CUSTOM_PATTERNS,
    ANIDB_ENABLED, ANIDB_CLIENT, ANIDB_CLIENTVER,
    ANIDB_USERNAME, ANIDB_PASSWORD

The helper functions below (``load_settings``, ``get_setting``,
``get_language``, ``get_custom_patterns``, ``get_anidb_settings``) implement
that env-var-first, settings.json-second lookup.
"""

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

log = logging.getLogger(__name__)

# TheMovieDB API Key
# Get your free API key from: https://www.themoviedb.org/settings/api
TMDB_API_KEY = os.environ.get("TMDB_API_KEY", "YOUR_TMDB_API_KEY_HERE")

# TheTVDB API Key (optional)
# Get your API key from: https://thetvdb.com/dashboard/account/apikey
TVDB_API_KEY = os.environ.get("TVDB_API_KEY", "YOUR_TVDB_API_KEY_HERE")

# OpenSubtitles API Key (optional, but recommended)
# Register at: https://www.opensubtitles.com/
OPENSUBTITLES_API_KEY = os.environ.get("OPENSUBTITLES_API_KEY", "")

# FanArt.tv API Key (optional)
FANART_API_KEY = os.environ.get("FANART_API_KEY", "")

SETTINGS_PATH = Path.home() / ".sortiq" / "settings.json"


# ── Settings helpers ─────────────────────────────────────────────────────────

def load_settings() -> Dict[str, Any]:
    """Read ``~/.sortiq/settings.json``.  Returns ``{}`` on any failure."""
    try:
        if SETTINGS_PATH.exists():
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
            log.warning("settings.json is not a JSON object; ignoring")
    except Exception as exc:  # corrupt file, permissions, ...
        log.warning("Could not read settings from %s: %s", SETTINGS_PATH, exc)
    return {}


def _env_bool(value: Optional[str]) -> Optional[bool]:
    if value is None:
        return None
    return value.strip().lower() in ("1", "true", "yes", "on")


def get_setting(key: str, default: Any = None, env_var: Optional[str] = None) -> Any:
    """Look up *key*: environment variable first, then settings.json."""
    if env_var:
        raw = os.environ.get(env_var)
        if raw is not None and raw != "":
            return raw
    settings = load_settings()
    value = settings.get(key)
    if value is None:
        return default
    return value


def get_language(default: str = "en") -> str:
    """Preferred metadata language (ISO 639-1), e.g. ``"en"``."""
    value = get_setting("language", default, env_var="SORTIQ_LANGUAGE")
    return str(value).strip() or default


def get_custom_patterns() -> List[Dict[str, str]]:
    """User-supplied filename regex patterns (``[{"name","pattern"}]``).

    ``SORTIQ_CUSTOM_PATTERNS`` is a JSON string; settings.json stores the same
    list under ``custom_patterns``.  Malformed entries are skipped.
    """
    raw: Any = os.environ.get("SORTIQ_CUSTOM_PATTERNS")
    if raw:
        try:
            raw = json.loads(raw)
        except Exception as exc:
            log.warning("Invalid SORTIQ_CUSTOM_PATTERNS JSON: %s", exc)
            return []
    else:
        raw = load_settings().get("custom_patterns")

    if isinstance(raw, dict):
        # Accept {"name": "pattern"} as a convenience form.
        raw = [{"name": k, "pattern": v} for k, v in raw.items()]
    if not isinstance(raw, list):
        return []

    patterns: List[Dict[str, str]] = []
    for item in raw:
        if isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            pattern = item.get("pattern")
        elif isinstance(item, str):
            name, pattern = "", item
        else:
            continue
        if isinstance(pattern, str) and pattern.strip():
            patterns.append({"name": name or pattern, "pattern": pattern})
    return patterns


def get_anidb_settings() -> Dict[str, Any]:
    """AniDB configuration (env vars first, then settings.json)."""
    settings = load_settings()

    enabled_raw = os.environ.get("ANIDB_ENABLED")
    enabled = _env_bool(enabled_raw)
    if enabled is None:
        value = settings.get("anidb_enabled", False)
        enabled = _env_bool(value) if isinstance(value, str) else bool(value)

    def _pick(env_var: str, key: str, default: str = "") -> str:
        value = os.environ.get(env_var)
        if value is None or value == "":
            value = settings.get(key, default)
        return str(value or "").strip()

    return {
        "enabled":     bool(enabled),
        "client":      _pick("ANIDB_CLIENT", "anidb_client", "sortiq"),
        "clientver":   _pick("ANIDB_CLIENTVER", "anidb_clientver", "1") or "1",
        "username":    _pick("ANIDB_USERNAME", "anidb_username"),
        "password":    _pick("ANIDB_PASSWORD", "anidb_password"),
    }
