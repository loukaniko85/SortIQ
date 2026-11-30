"""
AniDB client — thin wrapper around the (limited) AniDB HTTP API.

Honest limitations
------------------
* The official HTTP API (``api.anidb.net:9001/httpapi``) only returns anime
  data *by AID*; it has no documented title-search command.
* To support ``lookup(title)`` we resolve the title to an AID using AniDB's
  official ``anime-titles.xml.gz`` index and then call ``request=anime``.
  The index is cached in memory for the lifetime of the client (we deliberately
  do not write it to disk so dry-runs perform no filesystem writes).
* ``username`` / ``password`` are accepted for API compatibility with the
  UDP API (where they are used for login).  The HTTP API is unauthenticated,
  so they are currently unused here.
* AniDB enforces heavy caching and a request rate of at most one request every
  two seconds.  This client enforces that with a lock + monotonic clock and
  returns ``None`` (never raises) on any failure, so matching can fall back to
  TMDB/TVDB without breaking a batch.
"""

import copy
import gzip
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional

import requests

from .version import get_version

log = logging.getLogger(__name__)

try:  # settings helper lives at the project root
    from config import get_anidb_settings
except ImportError:  # pragma: no cover - standalone use
    def get_anidb_settings() -> Dict:
        return {"enabled": False, "client": "sortiq", "clientver": "1",
                "username": "", "password": ""}


class AniDBClient:
    """Minimal, rate-limited, fail-soft AniDB HTTP API client."""

    BASE_URL = "http://api.anidb.net:9001/httpapi"
    TITLES_URL = "https://anidb.net/api/anime-titles.xml.gz"

    #: AniDB requires at most one request every two seconds.
    MIN_INTERVAL = 2.0

    def __init__(
        self,
        client: Optional[str] = None,
        clientver: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        session: Optional[requests.Session] = None,
        timeout: float = 20.0,
        cache_size: int = 256,
        min_interval: float = MIN_INTERVAL,
        titles_cache: Optional[str] = None,
    ):
        settings = get_anidb_settings()
        self.client = str(client or settings.get("client") or "sortiq")
        self.clientver = str(clientver or settings.get("clientver") or "1")
        # Kept for UDP-API parity; unused by the HTTP API (see module docstring).
        self.username = str(username or settings.get("username") or "")
        self.password = str(password or settings.get("password") or "")

        self.timeout = timeout
        self.min_interval = max(min_interval, self.MIN_INTERVAL)

        self.session = session or requests.Session()
        self.session.headers.update({
            "User-Agent": f"SortIQ/{get_version()} (+{self.client})",
            "Accept": "application/xml,text/xml,*/*",
            "Accept-Encoding": "gzip",
        })

        self._lock = threading.Lock()
        self._last_request = 0.0

        # In-memory LRU cache of successful lookups (mutable results are copied
        # before being handed out so callers cannot corrupt the cache).
        self._cache: "OrderedDict[str, Dict]" = OrderedDict()
        self._cache_maxsize = max(1, int(cache_size))

        # Optional on-disk cache for the titles index (disabled by default so
        # dry-runs never write to disk).
        self._titles_cache_path = Path(titles_cache) if titles_cache else None
        self._titles_index: Optional[Dict[str, List[int]]] = None

    # ── Public API ─────────────────────────────────────────────────────────────

    def lookup(self, title: str) -> Optional[Dict]:
        """Look up an anime by title (or ``aid:12345`` / ``"12345"``).

        Returns a dict::

            {"aid", "title", "titles": [...], "episodes": [{"number","title"}],
             "type", "episode_count", "start_date", "end_date",
             "description", "picture", "source": "AniDB"}

        Returns ``None`` when the client is not configured, the anime cannot be
        found, or any network/parse error occurs.
        """
        if not title or not isinstance(title, str):
            return None
        norm = _normalise(title)
        if not norm:
            return None

        with self._lock:
            cached = self._cache.get(norm)
            if cached is not None:
                self._cache.move_to_end(norm)
                return copy.deepcopy(cached)

        aid = self._resolve_aid(title)
        if not aid:
            log.info("AniDB: no AID found for %r", title)
            return None

        result = self._fetch_anime(aid)
        if not result:
            return None

        with self._lock:
            self._cache[norm] = result
            self._cache.move_to_end(norm)
            while len(self._cache) > self._cache_maxsize:
                self._cache.popitem(last=False)
        return copy.deepcopy(result)

    def close(self):
        try:
            self.session.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
        return False

    # ── Title → AID resolution ────────────────────────────────────────────────

    def _resolve_aid(self, title: str) -> Optional[int]:
        direct = re.fullmatch(
            r"\s*(?:aid\s*[:#-]?\s*)?(\d{1,8})\s*", title, re.IGNORECASE
        )
        if direct:
            try:
                return int(direct.group(1))
            except ValueError:
                return None

        index = self._get_titles_index()
        if not index:
            return None

        norm = _normalise(title)
        candidates = index.get(norm) or index.get(_normalise_loose(title))
        if candidates:
            # Deterministic: prefer the lowest AID (oldest entry) on collisions.
            return int(min(candidates))
        return None

    def _get_titles_index(self) -> Optional[Dict[str, List[int]]]:
        """Load (once, in memory) AniDB's official title → AID index."""
        if self._titles_index is not None:
            return self._titles_index

        data: Optional[bytes] = None
        if self._titles_cache_path and self._titles_cache_path.exists():
            try:
                data = gzip.decompress(self._titles_cache_path.read_bytes())
            except Exception as exc:
                log.info("AniDB: could not read titles cache %s: %s",
                         self._titles_cache_path, exc)
                data = None

        if data is None:
            raw = self._http_get(self.TITLES_URL, params=None)
            if raw is None:
                return None
            try:
                data = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
            except Exception as exc:
                log.info("AniDB: could not decompress titles index: %s", exc)
                return None
            if self._titles_cache_path:
                try:
                    self._titles_cache_path.parent.mkdir(parents=True, exist_ok=True)
                    self._titles_cache_path.write_bytes(raw)
                except Exception as exc:
                    log.debug("AniDB: could not write titles cache: %s", exc)

        try:
            index = _parse_titles_index(data)
        except Exception as exc:
            log.info("AniDB: could not parse titles index: %s", exc)
            return None

        if not index:
            log.info("AniDB: titles index was empty")
            return None

        self._titles_index = index
        return index

    # ── HTTP ──────────────────────────────────────────────────────────────────

    def _rate_limit(self):
        """Reserve a request slot, sleeping outside the lock if necessary."""
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last_request)
            if wait > 0:
                self._last_request = now + wait
            else:
                wait = 0.0
                self._last_request = now
        if wait > 0:
            time.sleep(wait)

    def _http_get(self, url: str, params: Optional[Dict]) -> Optional[bytes]:
        self._rate_limit()
        try:
            resp = self.session.get(url, params=params, timeout=self.timeout)
        except requests.exceptions.Timeout:
            log.warning("AniDB request timed out: %s", url)
            return None
        except requests.exceptions.RequestException as exc:
            log.warning("AniDB request failed: %s", exc)
            return None
        except Exception as exc:  # never let a transport error escape
            log.warning("AniDB request error: %s", exc)
            return None

        if resp.status_code == 429:
            log.warning("AniDB rate-limited (429); backing off")
            return None
        if not resp.ok:
            log.warning("AniDB returned HTTP %s for %s", resp.status_code, url)
            return None

        content = resp.content or b""
        if content[:2] == b"\x1f\x8b":
            try:
                content = gzip.decompress(content)
            except Exception as exc:
                log.warning("AniDB returned undecodable gzip: %s", exc)
                return None
        return content

    def _fetch_anime(self, aid: int) -> Optional[Dict]:
        xml_bytes = self._http_get(
            self.BASE_URL,
            params={
                "request": "anime",
                "aid": int(aid),
                "client": self.client,
                "clientver": self.clientver,
                "protover": 1,
            },
        )
        if not xml_bytes:
            return None

        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError as exc:
            log.warning("AniDB returned invalid XML for aid=%s: %s", aid, exc)
            return None

        if root.tag == "error":
            log.info("AniDB error %s for aid=%s: %s",
                     root.get("code"), aid, (root.text or "").strip())
            return None

        return _parse_anime(root, aid)


# ── Parsing helpers ───────────────────────────────────────────────────────────

def _text(element) -> str:
    return (element.text or "").strip() if element is not None else ""


def _pick_title(title_nodes, preferred_lang: str = "en") -> str:
    """Pick the best display title.

    Preference: ``main`` in the preferred language, any ``main``, the preferred
    language of any type, then the first non-empty title.  Episode title nodes
    have no ``type`` attribute, so they resolve through the language rules.
    """
    if not title_nodes:
        return ""
    entries = [
        {
            "lang": node.get("{http://www.w3.org/XML/1998/namespace}lang") or node.get("lang") or "",
            "type": (node.get("type") or "").lower(),
            "title": _text(node),
        }
        for node in title_nodes
    ]
    entries = [e for e in entries if e["title"]]
    if not entries:
        return ""

    def _first(predicate) -> Optional[str]:
        for entry in entries:
            if predicate(entry):
                return entry["title"]
        return None

    return (
        _first(lambda e: e["type"] == "main" and e["lang"] == preferred_lang)
        or _first(lambda e: e["type"] == "main")
        or _first(lambda e: e["lang"] == preferred_lang)
        or _first(lambda e: e["type"] == "official")
        or entries[0]["title"]
    )


def _parse_anime(root: ET.Element, aid: int) -> Dict:
    title_nodes = list(root.findall("./titles/title"))
    titles = [
        {
            "lang": node.get("{http://www.w3.org/XML/1998/namespace}lang") or node.get("lang") or "",
            "type": node.get("type") or "",
            "title": _text(node),
        }
        for node in title_nodes
        if _text(node)
    ]

    title = _pick_title(title_nodes) or f"AniDB {aid}"

    episodes = []
    for ep in root.findall("./episodes/episode"):
        epno_node = ep.find("epno")
        raw_number = _text(epno_node)
        number: object = raw_number
        if raw_number.isdigit():
            number = int(raw_number)
        episode_titles = list(ep.findall("title"))
        episodes.append({
            "number": number,
            "title": _pick_title(episode_titles),
            "type": epno_node.get("type") if epno_node is not None else None,
        })

    episode_count = _text(root.find("episodecount"))
    try:
        episode_count_int: Optional[int] = int(episode_count)
    except (TypeError, ValueError):
        episode_count_int = None

    return {
        "aid": int(root.get("id") or aid),
        "title": title,
        "titles": titles,
        "episodes": episodes,
        "type": _text(root.find("type")),
        "episode_count": episode_count_int,
        "start_date": _text(root.find("startdate")) or None,
        "end_date": _text(root.find("enddate")) or None,
        "description": _text(root.find("description")) or None,
        "picture": _text(root.find("picture")) or None,
        "source": "AniDB",
    }


def _parse_titles_index(data: bytes) -> Dict[str, List[int]]:
    """Parse ``anime-titles.xml`` into ``{normalised title: [aids]}``.

    Both the strict and the article-stripped ("loose") normalisation are
    stored so a lookup only needs a dict access.
    """
    root = ET.fromstring(data)
    index: Dict[str, List[int]] = {}
    for anime in root.findall("anime"):
        aid_raw = anime.get("aid")
        if not aid_raw or not aid_raw.isdigit():
            continue
        aid = int(aid_raw)
        for title_node in anime.findall("title"):
            text = _text(title_node)
            if not text:
                continue
            for key in {_normalise(text), _normalise_loose(text)}:
                if not key:
                    continue
                bucket = index.setdefault(key, [])
                if aid not in bucket:
                    bucket.append(aid)
    return index


def _normalise(value: str) -> str:
    """Casefold and strip non-alphanumerics (so titles match reliably)."""
    return re.sub(r"[^0-9a-z]+", "", value.casefold())


_LEADING_ARTICLES = ("the", "a", "an", "le", "la", "les", "der", "die", "das")


def _normalise_loose(value: str) -> str:
    """Like :func:`_normalise` but also drops leading articles."""
    words = re.split(r"\s+", value.strip().casefold())
    if len(words) > 1 and words[0] in _LEADING_ARTICLES:
        words = words[1:]
    return _normalise(" ".join(words))
