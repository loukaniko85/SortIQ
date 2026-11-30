"""
Duplicate media file detector.

Two modes:

* **exact** — SHA-256 over the *entire* file content.  Files in the same group
  are byte-for-byte identical (hash collision odds aside).
* **probable** — heuristic: files whose parsed title matches, whose parsed
  year/resolution agree when both are known, and whose sizes are within 5%.
  This finds "same encode, different container/path" pairs without claiming
  byte-identical content.
"""

import hashlib
import os
import re
from pathlib import Path
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

try:  # reuse the matcher's filename parser
    from .matcher import parse_filename
except ImportError:  # pragma: no cover - direct/standalone import
    from core.matcher import parse_filename


VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".m4v", ".wmv",
    ".flv", ".webm", ".ts", ".m2ts", ".mpg", ".mpeg",
})

_RESOLUTION_RE = re.compile(r"(?i)\b(2160p|1440p|1080p|720p|480p|\d{3,4}p)\b")


def _file_hash(path: str, chunk: int = 1 << 20) -> str:
    """SHA-256 of the complete file, read in chunks.

    Reading the whole file is what makes the "exact" mode honest — a
    first+last-chunk hash can report different files as identical.
    """
    h = hashlib.sha256()
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
    # Include the size so truncated/re-padded files still differ.
    h.update(size.to_bytes(8, "little"))
    return h.hexdigest()


def find_exact_duplicates(paths: List[str]) -> List[List[str]]:
    """
    Group files by full-content hash.  Returns groups of 2+ byte-identical
    files (within SHA-256 precision).
    """
    by_size: Dict[int, List[str]] = defaultdict(list)
    for p in paths:
        if Path(p).suffix.lower() in VIDEO_EXTENSIONS and os.path.isfile(p):
            try:
                by_size[os.path.getsize(p)].append(p)
            except OSError:
                continue

    groups: List[List[str]] = []
    for _size, candidates in by_size.items():
        if len(candidates) < 2:
            continue
        by_hash: Dict[str, List[str]] = defaultdict(list)
        for p in candidates:
            try:
                by_hash[_file_hash(p)].append(p)
            except OSError:
                pass
        for _h, files in by_hash.items():
            if len(files) >= 2:
                groups.append(sorted(files))

    return groups


def _resolution_from_name(name: str) -> Optional[str]:
    match = _RESOLUTION_RE.search(name)
    return match.group(1).lower() if match else None


def _size_compatible(size_a: int, size_b: int, tolerance: float = 0.05) -> bool:
    if size_a <= 0 or size_b <= 0:
        return False
    return abs(size_a - size_b) / max(size_a, size_b) <= tolerance


def _probable_match(a: Dict, b: Dict) -> bool:
    """Two parsed files are probable duplicates when their metadata agrees."""
    if not a["title"] or a["title"] != b["title"]:
        return False
    # Year: compare when both are known.
    if a["year"] is not None and b["year"] is not None and a["year"] != b["year"]:
        return False
    # Resolution: compare when both are known.
    if (a["resolution"] is not None and b["resolution"] is not None
            and a["resolution"] != b["resolution"]):
        return False
    # Same encode → comparable size.  Prevents a 4K remux and a 2 GB encode of
    # the same title being reported as duplicates.
    return _size_compatible(a["size"], b["size"])


def find_probable_duplicates(paths: List[str]) -> List[List[str]]:
    """
    Heuristic duplicate detection.

    Files are grouped when the parsed title matches, the parsed year and
    resolution agree (when both are known), and the sizes are within 5%.
    This finds e.g. ``movie.mkv`` and ``movie_copy.mp4`` while avoiding
    size-only false positives.
    """
    candidates: List[Dict] = []
    for p in paths:
        if Path(p).suffix.lower() not in VIDEO_EXTENSIONS or not os.path.isfile(p):
            continue
        try:
            size = os.path.getsize(p)
        except OSError:
            continue
        name = Path(p).name
        try:
            info = parse_filename(name)
        except Exception:
            info = {}
        title = str(info.get("title") or "").strip().casefold()
        if not title:
            continue
        candidates.append({
            "path": p,
            "size": size,
            "title": title,
            "year": info.get("year"),
            "resolution": info.get("resolution") or _resolution_from_name(name),
        })

    by_title: Dict[str, List[Dict]] = defaultdict(list)
    for item in candidates:
        by_title[item["title"]].append(item)

    groups: List[List[str]] = []
    for _title, items in by_title.items():
        if len(items) < 2:
            continue
        consumed = [False] * len(items)
        for i, item in enumerate(items):
            if consumed[i]:
                continue
            group = [item["path"]]
            for j in range(i + 1, len(items)):
                if consumed[j]:
                    continue
                if _probable_match(item, items[j]):
                    group.append(items[j]["path"])
                    consumed[j] = True
            if len(group) >= 2:
                consumed[i] = True
                groups.append(sorted(group))

    return groups


def scan_directory_for_duplicates(
    directory: str,
    mode: str = "exact"   # "exact" | "probable"
) -> Tuple[List[List[str]], int]:
    """
    Recursively scan *directory* for video files, then detect duplicates.

    Returns (groups, total_files_scanned).
    """
    all_files: List[str] = []
    for root, _, files in os.walk(directory):
        for f in files:
            fp = os.path.join(root, f)
            if Path(fp).suffix.lower() in VIDEO_EXTENSIONS:
                all_files.append(fp)

    if mode == "probable":
        groups = find_probable_duplicates(all_files)
    else:
        groups = find_exact_duplicates(all_files)

    return groups, len(all_files)


def wasted_space(groups: List[List[str]]) -> int:
    """Return bytes that could be freed by keeping one file per group."""
    total = 0
    for group in groups:
        sizes = []
        for p in group:
            try:
                sizes.append(os.path.getsize(p))
            except OSError:
                sizes.append(0)
        if sizes:
            total += sum(sizes) - max(sizes)   # keep the largest
    return total


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"
