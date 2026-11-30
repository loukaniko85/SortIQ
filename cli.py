#!/usr/bin/env python3
"""
SortIQ CLI — match and rename media files without the GUI.

Usage examples:
  python cli.py --input /downloads/movie.mkv --dry-run
  python cli.py --input /downloads/ --output /media/Movies --recursive
  python cli.py --input /downloads/TV/ --output /media/TV \\
                --scheme "{n}/Season {s}/{n} - {s00e00} - {t}" --recursive
"""

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.duplicate_finder import VIDEO_EXTENSIONS  # single source of truth
from core.matcher import MediaMatcher
from core.paths import build_destination
from core.renamer import FileRenamer, validate_scheme

# Same set the duplicate finder uses, so "media file" means the same thing
# everywhere in the tool.
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS


def collect_files(input_path: Path, recursive: bool) -> list:
    if input_path.is_file():
        return (
            [str(input_path)]
            if input_path.suffix.lower() in MEDIA_EXTENSIONS
            else []
        )
    iterator = input_path.rglob("*") if recursive else input_path.iterdir()
    return sorted(
        str(p) for p in iterator
        if p.is_file() and p.suffix.lower() in MEDIA_EXTENSIONS
    )


def _path_key(path) -> str:
    """Case-normalised, symlink-resolved key used for collision detection."""
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return os.path.normcase(str(path))


def main():
    parser = argparse.ArgumentParser(
        description="SortIQ CLI — match and rename media files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Naming scheme tokens:
  {n}       Title
  {y}       Year
  {s}       Season number only (01, 02 …)
  {e}       Episode number or range (E01, E01-E03)
  {s00e00}  Season+episode combined (S01E01, S01E01-E03)
  {t}       Episode title
  {vf}      Resolution (1080p)
  {vc}      Video codec (x265)
  {af}      Audio codec (AAC)
  {ac}      Channels (5.1)

Examples:
  Movies:   "{n} ({y})"
  TV shows: "{n}/Season {s}/{n} - {s00e00} - {t}"
""",
    )
    parser.add_argument(
        "--input", "-i", required=True,
        help="Input file or directory",
    )
    parser.add_argument(
        "--output", "-o", default=None,
        help="Output directory (default: rename in place)",
    )
    parser.add_argument(
        "--scheme", "-s", default="{n} ({y})",
        help='Naming scheme (default: "{n} ({y})")',
    )
    parser.add_argument(
        "--source",
        choices=["TheMovieDB", "TheTVDB", "AniDB"],
        default="TheMovieDB",
        help=(
            "Metadata source (default: TheMovieDB). AniDB is used when enabled "
            "in settings and falls back to TMDB when unavailable."
        ),
    )
    parser.add_argument(
        "--operation",
        choices=["move", "copy"],
        default="move",
        help="Whether to move or copy files (default: move)",
    )
    parser.add_argument(
        "--recursive", "-r", action="store_true",
        help="Scan input directory recursively",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Preview renames without touching files",
    )
    parser.add_argument(
        "--language", default="en",
        help="Language code for metadata (default: en)",
    )
    args = parser.parse_args()

    unknown = validate_scheme(args.scheme)
    if unknown:
        print(
            "Warning: unknown naming token(s) will be removed: "
            + ", ".join("{" + token + "}" for token in unknown),
            file=sys.stderr,
        )

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"Error: input path does not exist: {input_path}", file=sys.stderr)
        sys.exit(1)

    files = collect_files(input_path, args.recursive)
    if not files:
        print("No media files found.", file=sys.stderr)
        sys.exit(1)

    print(f"Found {len(files)} file(s). Matching against {args.source}…\n")

    matcher = MediaMatcher()
    matcher.set_language(args.language)
    renamer = FileRenamer(args.scheme)

    success = error = skip = 0

    # ── Phase 1: match + plan (no filesystem changes) ─────────────────────────
    planned: List[Dict] = []
    for fp in files:
        basename = os.path.basename(fp)
        try:
            mi = matcher.match_file(fp, args.source, extract_media_info=True)
        except Exception as exc:
            print(f"  ✗  {basename}  →  match error: {exc}", file=sys.stderr)
            error += 1
            continue

        if not mi:
            print(f"  ?  {basename}  →  no match")
            skip += 1
            continue

        try:
            new_name = renamer.generate_new_name(fp, mi, args.scheme)
        except Exception as exc:
            print(f"  ✗  {basename}  →  naming error: {exc}", file=sys.stderr)
            error += 1
            continue

        src = Path(fp)
        dest_base = Path(args.output) if args.output else src.parent
        try:
            dest = build_destination(dest_base, new_name, allowed_roots=[dest_base])
        except ValueError as exc:
            print(f"  ✗  {basename}  →  unsafe destination: {exc}", file=sys.stderr)
            error += 1
            continue

        planned.append({
            "src": src,
            "match_info": mi,
            "dest": dest,
            "basename": basename,
            "same_file": _path_key(dest) == _path_key(src),
            "error": None,
        })

    # ── Intra-batch collision detection (before any move/copy) ────────────────
    dest_counts: Dict[str, int] = {}
    for item in planned:
        key = _path_key(item["dest"])
        dest_counts[key] = dest_counts.get(key, 0) + 1

    source_keys = {_path_key(item["src"]): item["src"] for item in planned}
    for item in planned:
        dest_key = _path_key(item["dest"])
        if not item["same_file"] and dest_counts.get(dest_key, 0) > 1:
            item["error"] = "multiple input files map to the same destination"
        elif (
            not item["same_file"]
            and dest_key in source_keys
            and _path_key(source_keys[dest_key]) != _path_key(item["src"])
        ):
            item["error"] = "destination is another input file in this batch"

    # ── Phase 2: execute ──────────────────────────────────────────────────────
    for item in planned:
        src: Path = item["src"]
        dest: Path = item["dest"]
        tag = "[DRY RUN] " if args.dry_run else ""

        if item["error"]:
            print(f"  ✗  {item['basename']}  →  {item['error']}", file=sys.stderr)
            error += 1
            continue

        if item["same_file"]:
            print(f"  =  {item['basename']}  →  already in place")
            skip += 1
            continue

        print(f"  ✓  {item['basename']}")
        print(f"     → {dest}")

        if args.dry_run:
            success += 1
            continue

        try:
            if dest.exists():
                print(f"     ⚠  skipped — destination exists: {dest.name}")
                skip += 1
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if args.operation == "copy":
                shutil.copy2(str(src), str(dest))
            else:
                shutil.move(str(src), str(dest))
            success += 1
        except Exception as exc:
            print(f"     ✗  {tag}file operation failed: {exc}", file=sys.stderr)
            error += 1

    print(f"\nDone. {success} renamed, {skip} skipped, {error} errors.")
    if args.dry_run:
        print("(dry run — no files were modified)")

    sys.exit(0 if error == 0 else 1)


if __name__ == "__main__":
    main()
