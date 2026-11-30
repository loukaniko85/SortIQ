"""
/api/v1/settings — read and write all application settings

The settings file contains API keys and other credentials, so:

* it is always written **atomically** (temp file + ``os.replace``) with mode
  ``0600`` — a half-written file can never be read by a concurrent request,
  and other local users cannot read the keys;
* existing files are re-``chmod``-ed to ``0600`` on every read/write, so a
  file created by an older version (or by the GUI) is tightened as well;
* the read endpoint never returns secret *values* — only booleans telling the
  caller whether a secret is configured.
"""

from __future__ import annotations
import os
import json
import tempfile
from pathlib import Path
from typing import List

from fastapi import APIRouter
from ..models import SettingsResponse, SettingsUpdateRequest, CustomPattern

router = APIRouter(prefix="/settings", tags=["Settings"])

_SETTINGS_PATH = Path.home() / ".sortiq" / "settings.json"
_SETTINGS_MODE = 0o600
_SETTINGS_DIR_MODE = 0o700

_PLACEHOLDER   = frozenset({"", "YOUR_TMDB_API_KEY_HERE", "YOUR_TMDB_API_KEY",
                             "YOUR_TVDB_API_KEY_HERE", "YOUR_TVDB_API_KEY"})


def _tighten_permissions(path: Path) -> None:
    """Best-effort chmod of a settings file to 0600."""
    try:
        if path.exists() and (path.stat().st_mode & 0o777) != _SETTINGS_MODE:
            os.chmod(path, _SETTINGS_MODE)
    except OSError:
        pass


def _load() -> dict:
    _tighten_permissions(_SETTINGS_PATH)
    if _SETTINGS_PATH.exists():
        try:
            return json.loads(_SETTINGS_PATH.read_text())
        except Exception:
            pass
    return {}


def _save(s: dict) -> None:
    """Atomically write *s* to the settings file with mode 0600."""
    parent = _SETTINGS_PATH.parent
    parent.mkdir(parents=True, exist_ok=True, mode=_SETTINGS_DIR_MODE)

    fd, tmp_name = tempfile.mkstemp(
        dir=str(parent), prefix=".settings-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(s, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, _SETTINGS_MODE)
        os.replace(tmp_name, _SETTINGS_PATH)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    # os.replace keeps the temp file's mode, but re-assert it in case the
    # target was a pre-existing file with wider permissions.
    _tighten_permissions(_SETTINGS_PATH)


def _key_set(s: dict, key: str) -> bool:
    v = s.get(key, "") or os.environ.get(key.upper(), "")
    return bool(v and v not in _PLACEHOLDER)


def _patterns(s: dict) -> List[CustomPattern]:
    """Parse stored custom patterns defensively (ignore malformed entries)."""
    out: List[CustomPattern] = []
    for raw in s.get("custom_patterns") or []:
        if not isinstance(raw, dict):
            continue
        try:
            out.append(CustomPattern(
                name=str(raw.get("name", "")),
                pattern=str(raw.get("pattern", "")),
            ))
        except Exception:
            continue
    return out


def _to_response(s: dict) -> SettingsResponse:
    return SettingsResponse(
        tmdb_key_set          = _key_set(s, "tmdb_api_key"),
        tvdb_key_set          = _key_set(s, "tvdb_api_key"),
        opensubtitles_key_set = _key_set(s, "opensubtitles_api_key"),
        sonarr_url            = s.get("sonarr_url"),
        radarr_url            = s.get("radarr_url"),
        prowlarr_url          = s.get("prowlarr_url"),
        default_naming_scheme = s.get("default_naming_scheme"),
        default_output_dir    = s.get("default_output_dir"),
        language              = s.get("language") or "en",
        custom_patterns       = _patterns(s),
        anidb_enabled         = bool(s.get("anidb_enabled", False)),
        anidb_client          = s.get("anidb_client"),
        anidb_clientver       = s.get("anidb_clientver"),
        anidb_username        = s.get("anidb_username"),
        # Never echo the secret — only whether it is configured.
        anidb_password_set    = bool((s.get("anidb_password") or "").strip()),
    )


@router.get("", response_model=SettingsResponse, summary="Read current settings")
def get_settings():
    """
    Return current settings. API key *values* are never returned —
    only whether each key has been configured.
    """
    return _to_response(_load())


@router.patch("", response_model=SettingsResponse, summary="Update settings")
def update_settings(req: SettingsUpdateRequest):
    """
    Update one or more settings. Only provided (non-null) fields are changed.

    API keys are injected into the running process environment immediately —
    no restart required.
    """
    s = _load()

    # Secret values: persisted to settings.json (0600) and live-injected into
    # the process environment. They are never returned by GET /settings.
    _secret_fields = [
        ("tmdb_api_key",          "TMDB_API_KEY"),
        ("tvdb_api_key",          "TVDB_API_KEY"),
        ("opensubtitles_api_key", "OPENSUBTITLES_API_KEY"),
        ("sonarr_key",            "SONARR_API_KEY"),
        ("radarr_key",            "RADARR_API_KEY"),
        ("prowlarr_key",          "PROWLARR_API_KEY"),
        ("anidb_password",        "ANIDB_PASSWORD"),
    ]
    # Non-secret strings, also mirrored into the environment where a variable
    # name exists (keeps the GUI and the API in sync without a restart).
    _plain_fields = [
        ("sonarr_url",             None),
        ("radarr_url",             None),
        ("prowlarr_url",           None),
        ("default_naming_scheme",  None),
        ("default_output_dir",     None),
        ("language",               "SORTIQ_LANGUAGE"),
        ("anidb_client",           "ANIDB_CLIENT"),
        ("anidb_clientver",        "ANIDB_CLIENTVER"),
        ("anidb_username",         "ANIDB_USERNAME"),
    ]

    for field, env_var in _secret_fields:
        val = getattr(req, field, None)
        if val is not None:
            s[field] = val
            os.environ[env_var] = val   # live-inject into process

    for field, env_var in _plain_fields:
        val = getattr(req, field, None)
        if val is not None:
            s[field] = val
            if env_var:
                os.environ[env_var] = val

    if req.anidb_enabled is not None:
        s["anidb_enabled"] = bool(req.anidb_enabled)
        os.environ["ANIDB_ENABLED"] = "1" if req.anidb_enabled else "0"

    if req.custom_patterns is not None:
        s["custom_patterns"] = [p.model_dump() for p in req.custom_patterns]

    _save(s)
    return _to_response(s)


@router.post("/keys", response_model=SettingsResponse,
             summary="Set API keys (convenience alias for PATCH /settings)")
def set_keys(req: SettingsUpdateRequest):
    """
    Convenience endpoint to set API keys.
    Equivalent to `PATCH /settings` with just the key fields populated.
    Keys are persisted to `~/.sortiq/settings.json` (mode 0600) and injected
    into the running process immediately — no restart required.
    """
    return update_settings(req)
