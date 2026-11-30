"""
Media file matcher — matches files against TMDB / TheTVDB / AniDB.

Filename parsing supports scene, movie, anime-absolute and multi-episode
naming, plus user-supplied regex patterns from settings (``custom_patterns``).
"""

import logging
import os
import re
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional

import requests

from .version import get_version

try:  # settings helpers live at the project root
    from config import get_anidb_settings, get_custom_patterns, get_language
except ImportError:  # pragma: no cover - allows importing the module standalone
    def get_language(default: str = "en") -> str:
        return os.environ.get("SORTIQ_LANGUAGE") or default

    def get_custom_patterns() -> List[Dict[str, str]]:
        return []

    def get_anidb_settings() -> Dict:
        return {"enabled": False}

# ── Logging ───────────────────────────────────────────────────────────────────
# MatchWorker catches exceptions and surfaces them in the UI.
# Use a module-level logger so callers can control verbosity.
log = logging.getLogger(__name__)

# ── Media-info extractor (optional dependency) ────────────────────────────────
try:
    from .media_info import MediaInfoExtractor
except (ImportError, ValueError):
    try:
        from core.media_info import MediaInfoExtractor
    except ImportError:
        MediaInfoExtractor = None

# ── AniDB client (optional / disabled by default) ─────────────────────────────
try:
    from .anidb import AniDBClient
except (ImportError, ValueError):
    try:
        from core.anidb import AniDBClient
    except ImportError:  # requests missing or similar — AniDB simply unavailable
        AniDBClient = None

# ── Placeholder sentinels ─────────────────────────────────────────────────────
_PLACEHOLDERS = frozenset({
    "", "YOUR_TMDB_API_KEY_HERE", "YOUR_TMDB_API_KEY",
    "YOUR_TVDB_API_KEY_HERE", "YOUR_TVDB_API_KEY",
})


def _is_unconfigured(key: str) -> bool:
    return not key or key.strip() in _PLACEHOLDERS


def _read_tmdb_key() -> str:
    """Read TMDB key from env at call-time (never cached at import-time)."""
    # Priority: env var → config.py default
    key = os.environ.get("TMDB_API_KEY", "")
    if not key:
        try:
            import config  # noqa: PLC0415
            key = getattr(config, "TMDB_API_KEY", "")
        except ImportError:
            pass
    return key or ""


def _read_tvdb_key() -> str:
    key = os.environ.get("TVDB_API_KEY", "")
    if not key:
        try:
            import config  # noqa: PLC0415
            key = getattr(config, "TVDB_API_KEY", "")
        except ImportError:
            pass
    return key or ""


# ── Filename parsing ──────────────────────────────────────────────────────────

# Separator between meaningful tokens.  Includes whitespace, dots, underscores
# and hyphens ("Show-Name-S01E02" is a common scene form).
_SEP = r"[.\s_\-]+"

# Safety caps for user-supplied patterns (filenames are short, so catastrophic
# backtracking is bounded, but reject obviously abusive input anyway).
_MAX_PATTERN_LENGTH = 1000
_MAX_CUSTOM_PATTERNS = 50

_QUALITY_TAGS = (
    r"(?:BluRay|Blu-Ray|BDRip|BRRip|WEB-?DL|WEBRip|HDTV|DVDRip|"
    r"DVDScr|HDRip|AMZN|NF|DSNP|HMAX|ATVP|"
    r"\d{3,4}p|x264|x265|h264|h265|HEVC|AVC|AV1|"
    r"AAC|AC3|EAC3|DTS|DD5|TrueHD|FLAC|MP3|"
    r"REMUX|PROPER|REPACK|EXTENDED|THEATRICAL|"
    r"[-\[])"
)

_ANIME_QUALITY_HINT = re.compile(
    r"(?i)(1080p|720p|480p|2160p|4k|uhd|bluray|web-?dl|webrip|hdtv|"
    r"x264|x265|h264|h265|hevc|av1|aac|ac3|flac|\b\d+bit\b|\[[0-9a-f]{8}\])"
)


def _to_int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_title(raw: str) -> str:
    """Turn a release-style string into a human title.

    Strips ``[Group]``/``[1080p][ABCD1234]`` bracketed tags, ``{tags}``, and
    parenthesised non-year groups, then normalises separators.
    """
    if not raw:
        return ""
    title = str(raw)
    title = re.sub(r"\[[^\]]*\]", " ", title)
    title = re.sub(r"\{[^}]*\}", " ", title)
    # Keep "(2024)" (a year) but drop other parenthesised tags.
    title = re.sub(r"\((?!\s*\d{4}\s*\))[^)]*\)", " ", title)
    title = re.sub(r"[._]+", " ", title)
    # Separator hyphens ("Show-Name", "Spider-Man") become spaces; a dash used
    # between words is not part of a title in release names.
    title = re.sub(r"(?<=[A-Za-z0-9])[-–](?=[A-Za-z0-9])", " ", title)
    title = re.sub(r"\s+", " ", title)
    title = title.strip(" -–—_.")
    return title


def _apply_custom_patterns(
    stem: str, info: Dict, patterns: Optional[List[Dict[str, str]]]
) -> bool:
    """Apply user patterns (before built-ins).  Returns True when one matched.

    Patterns are ordinary regular expressions; named groups ``title``, ``year``,
    ``season`` and ``episode`` (plus optional ``episode_title``) are used.  A
    pattern without named groups is ignored (there is no safe positional
    convention).  Compile/length errors are logged and skipped.
    """
    if not patterns:
        return False
    for entry in patterns[:_MAX_CUSTOM_PATTERNS]:
        if not isinstance(entry, dict):
            continue
        pattern = entry.get("pattern")
        name = entry.get("name") or pattern
        if not isinstance(pattern, str) or not pattern.strip():
            continue
        if len(pattern) > _MAX_PATTERN_LENGTH:
            log.warning("Custom pattern %r skipped: longer than %d chars",
                        name, _MAX_PATTERN_LENGTH)
            continue
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            log.warning("Custom pattern %r failed to compile: %s", name, exc)
            continue

        try:
            match = regex.search(stem)
        except Exception as exc:  # extremely defensive
            log.warning("Custom pattern %r failed at runtime: %s", name, exc)
            continue
        if not match:
            continue

        groups = match.groupdict()
        if not groups:
            log.warning(
                "Custom pattern %r has no named groups — ignored", name
            )
            continue

        changed = False
        if groups.get("title"):
            info["title"] = _clean_title(groups["title"]) or info["title"]
            changed = True
        if groups.get("year"):
            year = _to_int(groups["year"])
            if year is not None:
                info["year"] = year
                changed = True
        if groups.get("season") is not None:
            season = _to_int(groups["season"])
            if season is not None:
                info["season"] = season
                changed = True
        if groups.get("episode") is not None:
            episode = _to_int(groups["episode"])
            if episode is not None:
                info["episode"] = episode
                info["episodes"] = None
                changed = True
        if groups.get("episode_title"):
            info["episode_title"] = _clean_title(groups["episode_title"])
            changed = True

        if changed:
            if info.get("episode") is not None:
                info["is_tv"] = True
                # A custom pattern with an episode but no season is an
                # absolute-numbered (anime-style) release.
                if info.get("season") is None:
                    info["season"] = 1
                    info["absolute_numbering"] = True
                    info["absolute_episode"] = info["episode"]
            return True
    return False


def parse_filename(
    filename: str, custom_patterns: Optional[List[Dict[str, str]]] = None
) -> Dict:
    """Extract title, year, season and episode(s) from a filename.

    Handles common scene/release conventions including multi-episode and
    anime absolute numbering::

        Show.Name.S01E02.1080p.mkv
        Show.Name.S01E01E02.mkv          ← stacked multi-episode
        Show.Name.S01E01-E03.mkv         ← range with E prefix
        Show.Name.S01E01-03.mkv          ← short range
        Show.Name.1x02.mkv
        Show.Name.S20E105.mkv            ← 3-digit episode numbers
        [Group] Show - 12 [1080p][ABCD]  ← anime absolute numbering
        Movie.Title.2024.BluRay.mkv
        Movie.Title.(2024).mkv
    """
    name = Path(str(filename)).name
    stem = Path(name).stem or name

    info: Dict = {
        "title": stem,
        "year": None,
        "season": None,
        "episode": None,
        "episodes": None,   # list for multi-episode files
        "is_tv": False,
        "absolute_numbering": False,
    }

    if _apply_custom_patterns(stem, info, custom_patterns):
        return info

    # ── Multi-episode TV: stacked (S01E101E102) ────────────────────────────────
    m = re.search(
        r"^(.+?)" + _SEP + r"[Ss](\d{1,2})((?:[Ee]\d{1,4}){2,})",
        stem, re.IGNORECASE,
    )
    if m:
        ep_nums = [int(x) for x in re.findall(r"[Ee](\d{1,4})", m.group(3))]
        if ep_nums and len(ep_nums) <= 50:
            info["title"] = _clean_title(m.group(1))
            info["season"] = int(m.group(2))
            info["episode"] = ep_nums[0]
            info["episodes"] = ep_nums
            info["is_tv"] = True
            return info

    # ── Range with explicit E prefix (S01E100-E102) ────────────────────────────
    m = re.search(
        r"^(.+?)" + _SEP + r"[Ss](\d{1,2})[Ee](\d{1,4})\s*-\s*[Ee](\d{1,4})",
        stem, re.IGNORECASE,
    )
    if m:
        start_ep, end_ep = int(m.group(3)), int(m.group(4))
        # Cap the span so "S01E01-E1080" (a resolution in disguise) is not
        # expanded into a thousand episodes.
        if 0 <= end_ep - start_ep <= 100:
            info["title"] = _clean_title(m.group(1))
            info["season"] = int(m.group(2))
            info["episode"] = start_ep
            info["episodes"] = list(range(start_ep, end_ep + 1))
            info["is_tv"] = True
            return info

    # ── Range without E prefix (S01E01-03) ────────────────────────────────────
    m = re.search(
        r"^(.+?)" + _SEP + r"[Ss](\d{1,2})[Ee](\d{1,4})\s*-\s*(\d{1,4})(?![Ee\d])",
        stem, re.IGNORECASE,
    )
    if m:
        start_ep, end_ep = int(m.group(3)), int(m.group(4))
        # Only treat as a range if end > start (avoids year confusion) and the
        # span is plausible (avoids "S01E01-1080p" becoming 1080 episodes).
        if 0 < end_ep - start_ep <= 100:
            info["title"] = _clean_title(m.group(1))
            info["season"] = int(m.group(2))
            info["episode"] = start_ep
            info["episodes"] = list(range(start_ep, end_ep + 1))
            info["is_tv"] = True
            return info

    # ── Single-episode TV ─────────────────────────────────────────────────────
    tv_patterns = [
        (r"^(.+?)" + _SEP + r"[Ss](\d{1,2})[Ee](\d{1,4})", "season_episode"),
        (r"^(.+?)" + _SEP + r"(\d{1,2})x(\d{1,3})", "cross"),
    ]
    for pattern, _kind in tv_patterns:
        m = re.search(pattern, stem, re.IGNORECASE)
        if m:
            info["title"] = _clean_title(m.group(1))
            info["season"] = int(m.group(2))
            info["episode"] = int(m.group(3))
            info["is_tv"] = True
            return info

    # ── Anime absolute numbering: "[Group] Show - 12 [1080p][ABCD]" ───────────
    # The official/short "Show - 12" form is only accepted when there is a
    # release-group tag or a quality tag to disambiguate it from movie titles.
    m = re.match(
        r"^\s*(?:\[(?P<group>[^\]]+)\]\s*)?"
        r"(?P<title>.+?)\s*[-–—]\s*(?P<ep>\d{1,4})(?:v\d+)?"
        r"(?=$|[.\s_\-\[(])",
        stem, re.IGNORECASE,
    )
    if m:
        episode = int(m.group("ep"))
        rest = stem[m.end("ep"):]
        has_group = bool(m.group("group"))
        has_hint = bool(_ANIME_QUALITY_HINT.search(rest))
        if episode <= 2000 and (has_group or has_hint):
            info["title"] = _clean_title(m.group("title"))
            info["season"] = 1          # absolute numbering → season 1 by default
            info["episode"] = episode
            info["episodes"] = None
            info["is_tv"] = True
            info["absolute_numbering"] = True
            info["absolute_episode"] = episode
            return info

    # ── Movie patterns ────────────────────────────────────────────────────────
    # "(2024)" with parentheses — very reliable
    m = re.search(r"^(.+?)" + _SEP + r"\((\d{4})\)", stem)
    if m:
        info["title"] = _clean_title(m.group(1))
        info["year"] = int(m.group(2))
        return info

    # "Title.2024.Quality..." — year must be followed by a quality/source tag
    # so we don't confuse "The.100.Show" with year=100.
    m = re.search(
        r"^(.+?)" + _SEP + r"(\d{4})" + _SEP + _QUALITY_TAGS,
        stem,
        re.IGNORECASE,
    )
    if m:
        info["title"] = _clean_title(m.group(1))
        info["year"] = int(m.group(2))
        return info

    # Fallback: year at the very end of the stem
    m = re.search(r"^(.+?)" + _SEP + r"(\d{4})$", stem)
    if m:
        info["title"] = _clean_title(m.group(1))
        info["year"] = int(m.group(2))
        return info

    # Last resort: just clean up the raw stem
    info["title"] = _clean_title(stem)
    return info


class MediaMatcher:
    """Matches media files with online databases."""

    def __init__(self, language: Optional[str] = None):
        # Read keys at instantiation time, not at module import time.
        # This means calling MediaMatcher() after the user saves their key
        # in the Settings dialog will pick up the correct value.
        self.tmdb_api_key = _read_tmdb_key()
        self.tvdb_api_key = _read_tvdb_key()

        self.tmdb_base_url = "https://api.themoviedb.org/3"
        self.tvdb_base_url = "https://api4.thetvdb.com/v4"

        # Language + custom patterns honour settings.json and the SORTIQ_*
        # environment variables written by the GUI at runtime.
        self.language = (language or get_language()).strip() or "en"
        self.custom_patterns = get_custom_patterns()

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": f"SortIQ/{get_version()}",
            "Accept": "application/json",
        })

        self.media_info_extractor = MediaInfoExtractor() if MediaInfoExtractor else None

        # AniDB is opt-in.  When unavailable/disabled, matching silently falls
        # back to TMDB so a batch is never broken by a missing anime database.
        self.anidb_client = None
        try:
            anidb_settings = get_anidb_settings()
        except Exception:  # pragma: no cover - defensive
            anidb_settings = {"enabled": False}
        if anidb_settings.get("enabled") and AniDBClient is not None:
            try:
                self.anidb_client = AniDBClient(
                    client=anidb_settings.get("client"),
                    clientver=anidb_settings.get("clientver"),
                    username=anidb_settings.get("username"),
                    password=anidb_settings.get("password"),
                    session=self.session,
                )
            except Exception as exc:
                log.warning("AniDB enabled but could not be initialised: %s", exc)
                self.anidb_client = None

        # Simple in-session TMDB result cache with bounded size.
        # Keys include the operation + language so changing language cannot
        # return stale translations.
        # OrderedDict with maxsize=500 prevents unbounded memory growth.
        self._cache: OrderedDict = OrderedDict()
        self._cache_maxsize = 500

    def _cache_set(self, key, value):
        """Set a cache entry, evicting oldest entries when at capacity."""
        self._cache[key] = value
        while len(self._cache) > self._cache_maxsize:
            self._cache.popitem(last=False)

    # ── Public API ─────────────────────────────────────────────────────────────

    def set_language(self, language: str):
        """Change the metadata language and drop cached (translated) results."""
        self.language = (language or "en").strip() or "en"
        self._cache.clear()

    def _parse_filename(self, filename: str) -> Dict:
        """Parse *filename*, applying settings-provided custom patterns first."""
        return parse_filename(filename, custom_patterns=self.custom_patterns)

    def match_file(
        self,
        file_path: str,
        data_source: str = "TheMovieDB",
        extract_media_info: bool = True,
    ) -> Optional[Dict]:
        """Match a single file against an online database.

        Raises exceptions on hard errors (bad key, network failure, rate limit)
        so the caller (MatchWorker) can surface the real reason to the UI.
        """
        filename = os.path.basename(file_path)
        info = self._parse_filename(filename)

        log.debug("Parsed '%s' → %s", filename, info)

        if data_source == "TheMovieDB":
            match_result = self._match_tmdb(info)
        elif data_source == "TheTVDB":
            match_result = self._match_tvdb(info)
        elif data_source == "AniDB":
            match_result = None
            if self.anidb_client is not None:
                match_result = self._match_anidb(info)
            if match_result is None:
                # AniDB disabled, unreachable, or no result — degrade to TMDB.
                log.info(
                    "AniDB unavailable or no match for %r — using TheMovieDB",
                    info.get("title"),
                )
                match_result = self._match_tmdb(info)
        else:
            raise ValueError(f"Unknown data source: {data_source}")

        # Enrich absolute-numbered anime episodes with AniDB episode titles
        # when TMDB had no title for that episode.  Never fatal.
        if (
            match_result
            and self.anidb_client is not None
            and info.get("absolute_numbering")
            and match_result.get("type") == "tv"
            and not match_result.get("episode_title")
        ):
            match_result = self._enrich_episode_from_anidb(match_result, info)

        if match_result and extract_media_info and self.media_info_extractor:
            # Copy before updating: never mutate a cached match object with
            # per-file media info.
            match_result = dict(match_result)
            try:
                media_info = self.media_info_extractor.extract_info(file_path)
                if media_info:
                    match_result.update(media_info)
            except Exception as exc:
                log.warning("Media-info extraction failed for %s: %s", filename, exc)

        return match_result

    def search_movies(self, query: str, year: Optional[int] = None) -> List[Dict]:
        """Search TMDB for movies matching *query*, returning up to 10 results."""
        if _is_unconfigured(self.tmdb_api_key):
            return []
        params: Dict = {
            "api_key": self.tmdb_api_key,
            "query": query,
            "language": self.language,
        }
        if year:
            params["year"] = year
        try:
            resp = self._get(f"{self.tmdb_base_url}/search/movie", params)
            return [
                {
                    "title": m.get("title"),
                    "year": (m.get("release_date") or "")[:4] or None,
                    "tmdb_id": m.get("id"),
                    "type": "movie",
                    "overview": m.get("overview", ""),
                }
                for m in resp.get("results", [])[:10]
            ]
        except Exception as exc:
            log.warning("search_movies(%r): %s", query, exc)
            return []

    def search_tv_shows(self, query: str) -> List[Dict]:
        """Search TMDB for TV shows matching *query*, returning up to 10 results."""
        if _is_unconfigured(self.tmdb_api_key):
            return []
        try:
            resp = self._get(
                f"{self.tmdb_base_url}/search/tv",
                {
                    "api_key": self.tmdb_api_key,
                    "query": query,
                    "language": self.language,
                },
            )
            return [
                {
                    "title": m.get("name"),
                    "year": (m.get("first_air_date") or "")[:4] or None,
                    "tmdb_id": m.get("id"),
                    "type": "tv",
                    "overview": m.get("overview", ""),
                }
                for m in resp.get("results", [])[:10]
            ]
        except Exception as exc:
            log.warning("search_tv_shows(%r): %s", query, exc)
            return []

    # ── Internal TMDB helpers ──────────────────────────────────────────────────

    def _match_tmdb(self, info: Dict) -> Optional[Dict]:
        return self._match_tmdb_tv(info) if info["is_tv"] else self._match_tmdb_movie(info)

    def _cached(self, key):
        if key in self._cache:
            value = self._cache[key]
            self._cache.move_to_end(key)
            return True, value
        return False, None

    def search_by_imdb_id(self, imdb_id: str) -> Optional[Dict]:
        """Resolve an IMDb ID (tt1234567) to a TMDB match via /find."""
        if _is_unconfigured(self.tmdb_api_key):
            return None
        cache_key = ("imdb", imdb_id)
        found, cached = self._cached(cache_key)
        if found:
            return dict(cached) if cached else None
        try:
            data = self._get(
                f"{self.tmdb_base_url}/find/{imdb_id}",
                {
                    "api_key": self.tmdb_api_key,
                    "external_source": "imdb_id",
                    "language": self.language,
                },
            )
            movie_results = data.get("movie_results", [])
            tv_results    = data.get("tv_results", [])
            result = None
            if movie_results:
                m        = movie_results[0]
                movie_id = m.get("id")
                details  = self._get_tmdb_movie_details(movie_id)
                result   = {
                    "title":                m.get("title"),
                    "year":                 (m.get("release_date") or "")[:4] or None,
                    "tmdb_id":              movie_id,
                    "type":                 "movie",
                    "overview":             m.get("overview", ""),
                    "genres":               (details or {}).get("genres", []),
                    "production_companies": (details or {}).get("production_companies", []),
                }
            elif tv_results:
                t        = tv_results[0]
                show_id  = t.get("id")
                details  = self._get_tmdb_show_details(show_id)
                result   = {
                    "title":    t.get("name"),
                    "year":     (t.get("first_air_date") or "")[:4] or None,
                    "tmdb_id":  show_id,
                    "type":     "tv",
                    "overview": t.get("overview", ""),
                    "genres":   (details or {}).get("genres", []),
                    "networks": (details or {}).get("networks", []),
                }
            if result is not None:
                self._cache_set(cache_key, result)
                return dict(result)
            return None
        except Exception as exc:
            # Do NOT cache failures (timeouts, 429s, network errors).
            log.warning("search_by_imdb_id(%r): %s", imdb_id, exc)
            return None

    def _match_tmdb_movie(self, info: Dict) -> Optional[Dict]:
        if _is_unconfigured(self.tmdb_api_key):
            raise ValueError(
                "TMDB API key is not set. Open Settings and paste your key."
            )

        cache_key = ("movie", self.language, info["title"], info.get("year"))
        found, cached = self._cached(cache_key)
        if found:
            return dict(cached)

        params: Dict = {
            "api_key": self.tmdb_api_key,
            "query": info["title"],
            "language": self.language,
        }
        if info.get("year"):
            params["year"] = info["year"]

        # First try with year; if no results, retry without (handles off-by-one years)
        data = self._get(f"{self.tmdb_base_url}/search/movie", params)
        results = data.get("results", [])

        if not results and info.get("year"):
            params.pop("year", None)
            data = self._get(f"{self.tmdb_base_url}/search/movie", params)
            results = data.get("results", [])

        if not results:
            # A legitimate "no match" — do not cache (keeps cache positive-only).
            return None

        movie    = results[0]
        movie_id = movie.get("id")

        # Fetch movie detail to get genres and production companies.
        # /search/movie only returns genre_ids (ints), not name strings.
        details = self._get_tmdb_movie_details(movie_id)

        result = {
            "title":                movie.get("title"),
            "year":                 (movie.get("release_date") or "")[:4] or None,
            "tmdb_id":              movie_id,
            "type":                 "movie",
            "overview":             movie.get("overview", ""),
            "genres":               (details or {}).get("genres", []),
            "production_companies": (details or {}).get("production_companies", []),
        }
        self._cache_set(cache_key, result)
        return dict(result)

    def _get_tmdb_movie_details(self, movie_id: int) -> Optional[Dict]:
        """Fetch full movie details (genres, companies) from /movie/{id}."""
        if not movie_id:
            return None
        cache_key = ("movie_details", self.language, movie_id)
        found, cached = self._cached(cache_key)
        if found:
            return dict(cached) if cached is not None else None
        try:
            result = self._get(
                f"{self.tmdb_base_url}/movie/{movie_id}",
                {"api_key": self.tmdb_api_key, "language": self.language},
            )
            self._cache_set(cache_key, result)
            return dict(result)
        except Exception as exc:
            # Transient failure — never cache.
            log.warning("Failed to fetch movie details for id=%s: %s", movie_id, exc)
            return None

    def _get_tmdb_show_details(self, show_id: int) -> Optional[Dict]:
        """Fetch full TV show details (genres, networks) from /tv/{id}."""
        if not show_id:
            return None
        cache_key = ("tv_details", self.language, show_id)
        found, cached = self._cached(cache_key)
        if found:
            return dict(cached) if cached is not None else None
        try:
            result = self._get(
                f"{self.tmdb_base_url}/tv/{show_id}",
                {"api_key": self.tmdb_api_key, "language": self.language},
            )
            self._cache_set(cache_key, result)
            return dict(result)
        except Exception as exc:
            log.warning("Failed to fetch TV show details for id=%s: %s", show_id, exc)
            return None

    def _match_tmdb_tv(self, info: Dict) -> Optional[Dict]:
        if _is_unconfigured(self.tmdb_api_key):
            raise ValueError(
                "TMDB API key is not set. Open Settings and paste your key."
            )

        show_cache_key = ("tv_show", self.language, info["title"])
        found, cached_show = self._cached(show_cache_key)
        if found:
            show = cached_show
            if show is None:
                return None
        else:
            data = self._get(
                f"{self.tmdb_base_url}/search/tv",
                {
                    "api_key": self.tmdb_api_key,
                    "query": info["title"],
                    "language": self.language,
                },
            )
            results = data.get("results", [])
            if not results:
                return None
            show = results[0]
            self._cache_set(show_cache_key, show)

        show_id  = show.get("id")
        season   = info.get("season")
        episodes = info.get("episodes")   # list for multi-ep, else None

        # Fetch show details for genres and networks (cached per show)
        show_details = self._get_tmdb_show_details(show_id)

        episode_overview: Optional[str] = None
        if episodes and len(episodes) > 1:
            # Fetch title for each episode in the range
            ep_titles = []
            for ep_num in episodes:
                ep_info = self._get_tmdb_episode(show_id, season, ep_num)
                if ep_info and ep_info.get("name"):
                    ep_titles.append(ep_info["name"])
            episode_title = " + ".join(ep_titles) if ep_titles else None
        else:
            episode_info  = self._get_tmdb_episode(show_id, season, info.get("episode"))
            episode_title = (episode_info or {}).get("name")
            # Use the episode's own overview for metadata (more specific)
            episode_overview = (episode_info or {}).get("overview") or None

        return {
            "title":         show.get("name"),
            "year":          (show.get("first_air_date") or "")[:4] or None,
            "season":        season,
            "episode":       info.get("episode"),
            "episodes":      episodes,                     # list or None
            "episode_title": episode_title,
            "tmdb_id":       show_id,
            "type":          "tv",
            # Episode overview for individual episodes; fall back to show overview
            "overview":      episode_overview or show.get("overview", ""),
            "genres":        (show_details or {}).get("genres", []),
            "networks":      (show_details or {}).get("networks", []),
        }

    def _get_tmdb_episode(
        self, show_id: int, season: Optional[int], episode: Optional[int]
    ) -> Optional[Dict]:
        # NOTE: season 0 (specials) is valid — test against None, not truthiness.
        if show_id is None or season is None or episode is None:
            return None
        cache_key = ("episode", self.language, show_id, season, episode)
        found, cached = self._cached(cache_key)
        if found:
            return dict(cached) if cached is not None else None
        try:
            result = self._get(
                f"{self.tmdb_base_url}/tv/{show_id}/season/{season}/episode/{episode}",
                {"api_key": self.tmdb_api_key, "language": self.language},
            )
            self._cache_set(cache_key, result)
            return dict(result)
        except Exception as exc:
            # Do not cache failures; a later retry may succeed.
            log.debug("Episode lookup failed for show=%s S%sE%s: %s",
                      show_id, season, episode, exc)
            return None

    def _match_tvdb(self, info: Dict) -> Optional[Dict]:
        """TheTVDB v4 requires subscriber PIN auth; fall back to TMDB for now."""
        log.warning("TheTVDB not fully implemented — using TheMovieDB as fallback. "
                    "Results may differ from TheTVDB.")
        return self._match_tmdb(info)

    # ── AniDB ──────────────────────────────────────────────────────────────────

    def _match_anidb(self, info: Dict) -> Optional[Dict]:
        """Match via AniDB.  Returns None (never raises) when unavailable."""
        try:
            anime = self.anidb_client.lookup(info.get("title") or "")
        except Exception as exc:
            log.warning("AniDB lookup failed for %r: %s", info.get("title"), exc)
            return None
        if not anime:
            return None

        episode_number = info.get("episode")
        episode_title = None
        for ep in anime.get("episodes") or []:
            if ep.get("number") == episode_number and ep.get("title"):
                episode_title = ep["title"]
                break

        is_movie = (anime.get("type") or "").lower() == "movie"
        year = (anime.get("start_date") or "")[:4] or None

        return {
            "title":         anime.get("title"),
            "year":          year,
            "season":        None if is_movie else (info.get("season") or 1),
            "episode":       episode_number,
            "episodes":      info.get("episodes"),
            "episode_title": episode_title,
            "anidb_id":      anime.get("aid"),
            "type":          "movie" if is_movie else "tv",
            "overview":      anime.get("description") or "",
            "anidb_titles":  anime.get("titles") or [],
        }

    def _enrich_episode_from_anidb(self, match_result: Dict, info: Dict) -> Dict:
        """Fill a missing episode title from AniDB for absolute-numbered anime."""
        try:
            anime = self.anidb_client.lookup(
                match_result.get("title") or info.get("title") or ""
            )
        except Exception as exc:
            log.debug("AniDB enrichment failed: %s", exc)
            return match_result
        if not anime:
            return match_result

        episode_number = info.get("absolute_episode") or info.get("episode")
        for ep in anime.get("episodes") or []:
            if ep.get("number") == episode_number and ep.get("title"):
                enriched = dict(match_result)
                enriched["episode_title"] = ep["title"]
                if not enriched.get("anidb_id"):
                    enriched["anidb_id"] = anime.get("aid")
                return enriched
        return match_result

    # ── Low-level HTTP ─────────────────────────────────────────────────────────

    def _get(self, url: str, params: Dict) -> Dict:
        """GET *url* with *params*. Raises a descriptive RuntimeError on failure."""
        try:
            resp = self.session.get(url, params=params, timeout=15)
        except requests.exceptions.ConnectionError as exc:
            raise RuntimeError(
                f"Network error — cannot reach {url!r}. "
                "Check your internet connection inside the container."
            ) from exc
        except requests.exceptions.Timeout:
            raise RuntimeError(f"Request timed out: {url!r}")

        if resp.status_code == 401:
            raise RuntimeError(
                "TMDB returned 401 Unauthorized — your API key is invalid or expired. "
                "Check Settings."
            )
        if resp.status_code == 404:
            # 404 on a search endpoint just means no results
            return {"results": []}
        if resp.status_code == 429:
            raise RuntimeError("TMDB rate-limited (429). Wait a moment and try again.")
        if not resp.ok:
            raise RuntimeError(
                f"TMDB returned HTTP {resp.status_code} for {url!r}: {resp.text[:200]}"
            )

        try:
            return resp.json()
        except ValueError as exc:
            raise RuntimeError(
                f"Invalid JSON in TMDB response for {url!r}: {resp.text[:200]}"
            ) from exc
