"""
File renamer — generates new filenames from match_info + naming scheme,
and performs the actual move/copy operations.

All token values are sanitised through :func:`core.paths.sanitize_component`
and final destinations are built with :func:`core.paths.build_destination`,
so a naming scheme (or a malicious metadata title) can never escape the
output directory or produce an absolute path.
"""

import logging
import re
import shutil
from pathlib import Path
from typing import Dict, Optional

try:  # package import (``core.renamer``)
    from .paths import build_destination, sanitize_component
except ImportError:  # direct import from the project root
    from core.paths import build_destination, sanitize_component

log = logging.getLogger(__name__)

# ── Scheme tokens ─────────────────────────────────────────────────────────────

#: Token names supported by :meth:`FileRenamer.generate_new_name`.
KNOWN_TOKENS = frozenset({
    "n", "y", "s", "e", "s00e00", "t",
    "vf", "vc", "af", "ac", "bit",
    "resolution", "video_codec", "audio_codec", "channels", "bit_depth",
})

_TOKEN_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


def validate_scheme(scheme: str) -> list[str]:
    """Return the names of ``{tokens}`` in *scheme* that are not supported.

    >>> validate_scheme("{n} ({y})")
    []
    >>> validate_scheme("{n} {bogus}")
    ['bogus']
    """
    if not isinstance(scheme, str):
        return []
    return sorted({
        match.group(1)
        for match in _TOKEN_RE.finditer(scheme)
        if match.group(1) not in KNOWN_TOKENS
    })


# ── Helpers ───────────────────────────────────────────────────────────────────

def _to_int(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _clean_component(part: str) -> str:
    """Remove dangling separators/empty bracket pairs from one path component.

    Prevents names like ``"Show - S01E01 - "`` or ``"Movie ()"`` when a token
    such as ``{t}`` or ``{y}`` is empty.
    """
    part = re.sub(r"\s+", " ", part)

    # Remove empty (), [], {} (repeatedly for nested leftovers like "() []").
    previous = None
    while previous != part:
        previous = part
        part = re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", " ", part)

    # Leading/trailing separators that no longer have anything to separate.
    part = re.sub(r"(?:\s*[-–—_,;:]\s*)+$", "", part)
    part = re.sub(r"^\s*[-–—_,;:]\s*", "", part)
    # Collapse separator runs left in the middle (e.g. "A - - B").
    part = re.sub(r"(\s*[-–—]\s*){2,}", " - ", part)

    part = re.sub(r"\s{2,}", " ", part)
    return part.strip(" .-–—_,")


def _unique_dest(dest: Path) -> Path:
    """Return a non-conflicting path by appending (1), (2)… before the extension."""
    stem = dest.stem
    suffix = dest.suffix
    parent = dest.parent
    i = 1
    while True:
        candidate = parent / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
        i += 1


class FileRenamer:
    """Handles filename generation and file rename/copy operations."""

    def __init__(self, naming_scheme: str = None):
        self.naming_scheme = naming_scheme or "{n} ({y})"

    # ── Public API ─────────────────────────────────────────────────────────────

    def generate_new_name(
        self,
        file_path: str,
        match_info: Dict,
        naming_scheme: str = None,
    ) -> str:
        """
        Generate a new *relative* filename (with extension) from match_info.

        The returned value may include path separators when the scheme contains
        directory tokens (e.g. ``"{n}/Season {s}/{n} - {s00e00}"``); it is
        always relative and never contains ``..`` segments. Callers should join
        it with an output base via :func:`core.paths.build_destination`.
        """
        scheme = naming_scheme or self.naming_scheme
        if not match_info:
            return Path(file_path).name

        ext = Path(file_path).suffix
        season_num, episodes = _season_episode(match_info)

        if season_num is not None and len(episodes) > 1:
            s_str = f"S{season_num:02d}"
            e_str = f"E{episodes[0]:02d}-E{episodes[-1]:02d}"
            s00e00 = s_str + e_str
        elif season_num is not None and episodes:
            s_str = f"S{season_num:02d}"
            e_str = f"E{episodes[0]:02d}"
            s00e00 = s_str + e_str
        elif season_num is not None:
            s_str = f"S{season_num:02d}"
            e_str = ""
            s00e00 = s_str
        else:
            s_str = e_str = s00e00 = ""

        # Every token value is sanitised — not just the title.
        def safe(value) -> str:
            return sanitize_component(value if value is not None else "")

        raw_title = match_info.get("title") or "Unknown"
        safe_title = safe(raw_title) or "Unknown"
        safe_ep_title = safe(match_info.get("episode_title"))

        # ── Token map ─────────────────────────────────────────────────────────
        # {af} = audio FORMAT  (codec name: AAC, DTS, AC3 …) — FileBot convention
        # {ac} = audio CHANNELS (5.1, 2.0 …)
        replacements = {
            "{n}": safe_title,
            "{y}": safe(match_info.get("year")),
            "{s}": f"{season_num:02d}" if season_num is not None else "",
            "{e}": e_str,
            "{s00e00}": s00e00,
            "{t}": safe_ep_title,
            # Technical — short (FileBot) aliases
            "{vf}": safe(match_info.get("resolution") or match_info.get("vf")),
            "{vc}": safe(match_info.get("video_codec") or match_info.get("vc")),
            "{af}": safe(match_info.get("audio_codec") or match_info.get("af")),
            "{ac}": safe(match_info.get("channels") or match_info.get("ac")),
            "{bit}": safe(match_info.get("bit_depth")),
            # Long aliases
            "{resolution}": safe(match_info.get("resolution")),
            "{video_codec}": safe(match_info.get("video_codec")),
            "{audio_codec}": safe(match_info.get("audio_codec")),
            "{channels}": safe(match_info.get("channels")),
            "{bit_depth}": safe(match_info.get("bit_depth")),
        }

        new_name = scheme if isinstance(scheme, str) else self.naming_scheme
        for token, value in replacements.items():
            new_name = new_name.replace(token, value)

        # Remove any remaining unknown tokens so they never leak into names.
        new_name = _TOKEN_RE.sub("", new_name)

        # ── Build relative components ─────────────────────────────────────────
        raw_parts = re.split(r"[/\\]+", new_name)
        parts = []
        for part in raw_parts:
            part = part.strip()
            if part in ("", ".", ".."):
                continue
            part = sanitize_component(part)
            part = _clean_component(part)
            if part:
                parts.append(part)

        if not parts:
            parts = ["Unknown"]

        # Extension is appended only to the final component.
        last = parts[-1]
        if ext and not last.lower().endswith(ext.lower()):
            last = last + ext
        parts[-1] = last

        return "/".join(parts)

    def rename_file(
        self,
        file_path: str,
        match_info: Dict,
        output_dir: Optional[str] = None,
        operation: str = "move",
        on_conflict: str = "skip",
    ) -> str:
        """
        Rename (or copy) a file using match_info.

        on_conflict: "skip"      — raise FileExistsError if destination exists
                     "overwrite" — replace the existing file
                     "suffix"    — add (1), (2)… to make the name unique

        Returns the destination path.  A copy/move onto the file itself is a
        no-op (it returns the source path instead of raising SameFileError).
        Raises FileExistsError for on_conflict="skip" when destination exists.
        """
        if not match_info:
            raise ValueError("match_info is required")
        if operation not in ("move", "copy"):
            raise ValueError(f"Unknown operation: {operation!r}")

        src = Path(file_path)
        new_name = self.generate_new_name(file_path, match_info)
        base = Path(output_dir) if output_dir else src.parent

        # Shared helper: rejects traversal / absolute names and verifies the
        # destination stays inside the output base.
        dest = build_destination(base, new_name)

        try:
            same_file = dest.resolve() == src.resolve()
        except OSError:
            same_file = False

        if same_file:
            log.info("Skipping %s: destination is the source path", src)
            return str(dest)

        if dest.exists():
            if on_conflict == "skip":
                raise FileExistsError(f"Destination already exists: {dest}")
            if on_conflict == "suffix":
                dest = _unique_dest(dest)
            elif on_conflict == "overwrite":
                if dest.is_dir():
                    raise IsADirectoryError(
                        f"Destination is a directory: {dest}"
                    )
                dest.unlink()
            else:
                raise ValueError(f"Unknown on_conflict policy: {on_conflict!r}")

        dest.parent.mkdir(parents=True, exist_ok=True)

        if operation == "copy":
            shutil.copy2(str(src), str(dest))
        else:
            shutil.move(str(src), str(dest))

        return str(dest)


def _season_episode(match_info: Dict):
    """Return ``(season_number, [episode_numbers])``.

    Season 0 (specials) is preserved — it is a valid season, not "missing".
    """
    season_num = _to_int(match_info.get("season"))

    episodes = []
    raw_episodes = match_info.get("episodes")
    if isinstance(raw_episodes, (list, tuple, set)):
        for value in raw_episodes:
            number = _to_int(value)
            if number is not None:
                episodes.append(number)
    if not episodes:
        single = _to_int(match_info.get("episode"))
        if single is not None:
            episodes.append(single)
    episodes = sorted(episodes)
    return season_num, episodes
