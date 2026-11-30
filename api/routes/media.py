"""
/api/v1/media — match, rename, auto-rename, parse, scan, checksum, stats
"""

from __future__ import annotations
import hashlib
import shutil
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, List, Tuple

from fastapi import APIRouter, HTTPException

# ``core`` lives one level above ``api/`` — make it importable when this module
# is loaded standalone (e.g. ``uvicorn api.app:app`` from the repo root).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.paths import build_destination  # noqa: E402

from ..security import (  # noqa: E402
    allowed_roots,
    validate_destination,
    validate_file,
    validate_path,
    validate_paths,
)
from ..models import (  # noqa: E402
    MatchRequest, MatchResponse, FileMatchResult, MatchInfo,
    RenameRequest, RenameResponse, RenameResult,
    AutoRenameRequest,
    SearchRequest, SearchResponse, SearchResult,
    ParseRequest, ParseResponse,
    ChecksumRequest, ChecksumResponse, ChecksumResult,
    ScanRequest, ScanResponse,
    LibraryStatsResponse,
    FileOperation,
)

router = APIRouter(prefix="/media", tags=["Media"])

MEDIA_EXTS = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".m4v",
    ".mpg", ".mpeg", ".flv", ".wmv",
})


def _get_matcher():
    from core.matcher import MediaMatcher
    return MediaMatcher()

def _get_renamer(scheme: str):
    from core.renamer import FileRenamer
    return FileRenamer(scheme)

def _match_info_from_dict(mi: dict) -> MatchInfo:
    """Safely build a MatchInfo from a matcher result dict."""
    allowed = set(MatchInfo.model_fields)
    return MatchInfo(**{k: v for k, v in mi.items() if k in allowed})


def _require_dir(raw: str, label: str = "directory") -> Path:
    """Validate that *raw* is an existing directory under an allowed root."""
    d = validate_path(raw, must_exist=True, label=label)
    if not d.is_dir():
        raise HTTPException(400, f"{label} is not a directory: {raw}")
    return d


# ── Scan ──────────────────────────────────────────────────────────────────────

@router.post("/scan", response_model=ScanResponse, summary="Scan directory for media files")
def scan_directory(req: ScanRequest):
    """Recursively scan a directory and return all matching media files."""
    d = _require_dir(req.directory)
    exts = {
        e.lower() if e.startswith(".") else f".{e.lower()}"
        for e in req.extensions
    }
    if req.recursive:
        files = sorted(str(f) for f in d.rglob("*") if f.is_file() and f.suffix.lower() in exts)
    else:
        files = sorted(str(f) for f in d.iterdir() if f.is_file() and f.suffix.lower() in exts)
    return ScanResponse(directory=str(d.resolve()), files=files, count=len(files))


# ── Stats ─────────────────────────────────────────────────────────────────────

@router.post("/stats", response_model=LibraryStatsResponse,
             summary="Library statistics for a directory")
def library_stats(req: ScanRequest):
    """
    Return counts and sizes for all media files in a directory, broken down
    by extension and resolution (resolution requires MediaInfo to be installed).
    """
    d = _require_dir(req.directory)

    exts = {
        e.lower() if e.startswith(".") else f".{e.lower()}"
        for e in req.extensions
    }

    by_extension: dict = {}
    by_resolution: dict = {}
    total_size = 0
    total = 0

    try:
        from core.media_info import MediaInfoExtractor
        mi_extractor = MediaInfoExtractor()
    except Exception:
        mi_extractor = None

    iterator = d.rglob("*") if req.recursive else d.iterdir()
    for f in iterator:
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        if ext not in exts:
            continue
        total += 1
        try:
            total_size += f.stat().st_size
        except OSError:
            pass
        by_extension[ext] = by_extension.get(ext, 0) + 1

        if mi_extractor:
            try:
                info = mi_extractor.extract_info(str(f))
                res = info.get("resolution") or info.get("vf") or "unknown"
                by_resolution[res] = by_resolution.get(res, 0) + 1
            except Exception:
                by_resolution["unknown"] = by_resolution.get("unknown", 0) + 1

    return LibraryStatsResponse(
        directory     = str(d.resolve()),
        total_files   = total,
        total_size_mb = round(total_size / (1024 * 1024), 2),
        by_extension  = dict(sorted(by_extension.items())),
        by_resolution = dict(sorted(by_resolution.items())),
    )


# ── Parse ─────────────────────────────────────────────────────────────────────

@router.post("/parse", response_model=ParseResponse,
             summary="Parse filename into structured metadata")
def parse_filename(req: ParseRequest):
    """Extract title, year, season, episode from a filename without any API calls."""
    matcher = _get_matcher()
    info = matcher._parse_filename(req.filename)
    return ParseResponse(
        filename = req.filename,
        title    = info["title"],
        year     = info.get("year"),
        season   = info.get("season"),
        episode  = info.get("episode"),
        is_tv    = info.get("is_tv", False),
    )


# ── Search ────────────────────────────────────────────────────────────────────

@router.post("/search", response_model=SearchResponse,
             summary="Search TMDB for movies or TV shows")
def search(req: SearchRequest):
    """Search TheMovieDB for matching titles. Useful for manual match correction."""
    matcher = _get_matcher()
    results: List[SearchResult] = []
    if req.type in (None, "movie"):
        for r in matcher.search_movies(req.query, req.year):
            results.append(SearchResult(
                title    = r.get("title") or "",
                year     = r.get("year"),
                type     = "movie",
                tmdb_id  = r.get("tmdb_id"),
                overview = r.get("overview"),
            ))
    if req.type in (None, "tv"):
        for r in matcher.search_tv_shows(req.query):
            results.append(SearchResult(
                title    = r.get("title") or "",
                year     = r.get("year"),
                type     = "tv",
                tmdb_id  = r.get("tmdb_id"),
                overview = r.get("overview"),
            ))
    return SearchResponse(results=results, query=req.query, total=len(results))


# ── Match ─────────────────────────────────────────────────────────────────────

@router.post("/match", response_model=MatchResponse,
             summary="Match files against TMDB/TVDB")
def match_files(req: MatchRequest):
    """
    Match a list of media files against an online database and return proposed
    new names. **Synchronous** — for large batches use POST /jobs instead.
    """
    t0 = time.monotonic()
    matcher = _get_matcher()
    renamer = _get_renamer(req.naming_scheme)
    results: List[FileMatchResult] = []

    validate_paths(req.files, label="file")
    for fp in req.files:
        try:
            src = validate_file(fp, label="file")
        except HTTPException as exc:
            results.append(FileMatchResult(file=fp, matched=False,
                                           error=str(exc.detail)))
            continue
        if not src.exists():
            results.append(FileMatchResult(file=fp, matched=False,
                                           error=f"File not found: {fp}"))
            continue
        try:
            # data_source is a DataSource enum — pass its .value (string) to match_file
            mi = matcher.match_file(str(src), req.data_source.value, req.extract_media_info)
            if mi:
                new_name = renamer.generate_new_name(str(src), mi, req.naming_scheme)
                results.append(FileMatchResult(
                    file       = fp,
                    matched    = True,
                    new_name   = new_name,
                    match_info = _match_info_from_dict(mi),
                ))
            else:
                results.append(FileMatchResult(file=fp, matched=False,
                                               error="No match found"))
        except Exception as exc:
            results.append(FileMatchResult(file=fp, matched=False, error=str(exc)))

    matched = sum(1 for r in results if r.matched)
    return MatchResponse(
        results       = results,
        matched_count = matched,
        total         = len(results),
        duration_ms   = round((time.monotonic() - t0) * 1000, 1),
    )


# ── Rename ────────────────────────────────────────────────────────────────────

@router.post("/rename", response_model=RenameResponse,
             summary="Match and rename files (synchronous)")
def rename_files(req: RenameRequest):
    """
    Match and rename files in one step (synchronous).
    For large batches prefer **POST /jobs** which runs asynchronously.
    """
    t0 = time.monotonic()
    matcher = _get_matcher()
    renamer = _get_renamer(req.naming_scheme)

    if req.download_artwork:
        from core.artwork import ArtworkDownloader
        artwork_dl = ArtworkDownloader()
    else:
        artwork_dl = None

    if req.write_metadata:
        from core.metadata_writer import MetadataWriter
        meta_wr = MetadataWriter()
    else:
        meta_wr = None

    results: List[RenameResult] = []
    renamed = skipped = conflicts = 0

    roots = allowed_roots()
    out_base = validate_path(req.output_dir, label="output_dir") if req.output_dir else None

    # ── Phase 1: validate every source is an existing regular file ──────────
    sources: List[Tuple[str, Path]] = []
    for fp in req.files:
        try:
            sources.append((fp, validate_file(fp, label="file")))
        except HTTPException as exc:
            results.append(RenameResult(original=fp, success=False,
                                        dry_run=req.dry_run, error=str(exc.detail)))
            skipped += 1

    source_paths = {str(p) for _, p in sources}

    # ── Phase 2: plan *all* destinations before touching the filesystem ─────
    # Planning first lets us detect intra-batch collisions (two sources mapping
    # to the same destination, or a destination that is another source file)
    # instead of silently overwriting a file the batch still has to move.
    planned: List[Tuple[str, Path, Any, Path]] = []
    for fp, p in sources:
        try:
            mi = matcher.match_file(str(p), req.data_source.value)
            if not mi:
                results.append(RenameResult(original=fp, success=False,
                                            dry_run=req.dry_run, error="No match found"))
                skipped += 1
                continue

            new_name  = renamer.generate_new_name(str(p), mi, req.naming_scheme)
            dest_base = out_base if out_base is not None else p.parent
            # build_destination sanitises each component, blocks absolute
            # paths/traversal and checks membership of the allowed roots.
            dest = build_destination(dest_base, new_name, roots)
            dest = validate_destination(dest, label="destination")
        except HTTPException as exc:
            results.append(RenameResult(original=fp, success=False,
                                        dry_run=req.dry_run, error=str(exc.detail)))
            skipped += 1
            continue
        except Exception as exc:
            results.append(RenameResult(original=fp, success=False,
                                        dry_run=req.dry_run, error=str(exc)))
            skipped += 1
            continue
        planned.append((fp, p, mi, dest))

    dest_counts = Counter(str(dest) for _, _, _, dest in planned)
    collisions = {d for d, n in dest_counts.items() if n > 1}

    # ── Phase 3: execute ────────────────────────────────────────────────────
    for fp, p, mi, dest in planned:
        key = str(dest)

        if key in collisions:
            results.append(RenameResult(original=fp, destination=key,
                                        success=False, dry_run=req.dry_run,
                                        conflict=True,
                                        error="Multiple files map to the same destination"))
            conflicts += 1
            continue

        # Never let a rename clobber a different file that this batch still
        # has to move — even when overwrite=True was requested.
        if key != str(p) and key in source_paths:
            results.append(RenameResult(original=fp, destination=key,
                                        success=False, dry_run=req.dry_run,
                                        conflict=True,
                                        error="Destination is another source file in this batch"))
            conflicts += 1
            continue

        if dest.exists() and dest != p and not req.overwrite:
            results.append(RenameResult(original=fp, destination=key,
                                        success=False, dry_run=req.dry_run,
                                        conflict=True))
            conflicts += 1
            continue

        try:
            if not req.dry_run:
                if dest != p:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    # Re-resolve immediately before the write so a symlinked
                    # parent cannot move the file outside the sandbox.
                    dest = validate_destination(dest, label="destination")
                    if req.operation == FileOperation.COPY:
                        shutil.copy2(str(p), str(dest))
                    else:
                        shutil.move(str(p), str(dest))

                if artwork_dl:
                    try:
                        artwork_dl.download_poster(mi, str(dest.parent))
                    except Exception:
                        pass
                if meta_wr:
                    try:
                        meta_wr.write_metadata(str(dest), mi)
                    except Exception:
                        pass

            results.append(RenameResult(
                original    = fp,
                destination = str(dest),
                success     = True,
                dry_run     = req.dry_run,
                match_info  = _match_info_from_dict(mi),
            ))
            renamed += 1

        except Exception as exc:
            results.append(RenameResult(original=fp, success=False,
                                        dry_run=req.dry_run, error=str(exc)))
            skipped += 1

    return RenameResponse(
        results        = results,
        renamed_count  = renamed,
        skipped_count  = skipped,
        conflict_count = conflicts,
        total          = len(results),
        dry_run        = req.dry_run,
        duration_ms    = round((time.monotonic() - t0) * 1000, 1),
    )


# ── Auto-rename ───────────────────────────────────────────────────────────────

@router.post("/auto-rename", response_model=RenameResponse,
             summary="Scan directory + match + rename in one call")
def auto_rename(req: AutoRenameRequest):
    """
    Convenience endpoint: scan a directory for media files, match each against
    TMDB/TVDB, and rename them — all in one synchronous call.

    For large directories use **POST /jobs** with a directory path instead,
    which runs asynchronously and doesn't block the HTTP connection.
    """
    d = _require_dir(req.directory)
    if req.output_dir:
        validate_path(req.output_dir, label="output_dir")

    exts = {
        e.lower() if e.startswith(".") else f".{e.lower()}"
        for e in req.extensions
    }
    if req.recursive:
        files = [str(f) for f in sorted(d.rglob("*"))
                 if f.is_file() and f.suffix.lower() in exts]
    else:
        files = [str(f) for f in sorted(d.iterdir())
                 if f.is_file() and f.suffix.lower() in exts]

    if not files:
        return RenameResponse(
            results=[], renamed_count=0, skipped_count=0,
            conflict_count=0, total=0, dry_run=req.dry_run,
            duration_ms=0.0,
        )

    # Delegate to rename_files using a compatible RenameRequest
    rename_req = RenameRequest(
        files            = files,
        data_source      = req.data_source,
        naming_scheme    = req.naming_scheme,
        output_dir       = req.output_dir,
        operation        = req.operation,
        dry_run          = req.dry_run,
        download_artwork = req.download_artwork,
        write_metadata   = req.write_metadata,
        overwrite        = req.overwrite,
    )
    return rename_files(rename_req)


# ── Checksums ─────────────────────────────────────────────────────────────────

@router.post("/checksum", response_model=ChecksumResponse,
             summary="Generate checksums (MD5/SHA1/SHA256) for files")
def generate_checksums(req: ChecksumRequest):
    """
    Compute file checksums. Optionally write an SFV/MD5/SHA256 sidecar file
    alongside each media file — useful for verifying archive integrity.
    """
    alg = req.algorithm.value
    results: List[ChecksumResult] = []

    validate_paths(req.files, label="file")
    for fp in req.files:
        try:
            p = validate_file(fp, label="file")
        except HTTPException as exc:
            results.append(ChecksumResult(file=fp, algorithm=req.algorithm,
                                          error=str(exc.detail)))
            continue
        try:
            h = hashlib.new(alg)
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
            checksum = h.hexdigest()
            sfv_file = None
            if req.save_sfv:
                ext_map = {"md5": ".md5", "sha1": ".sha1", "sha256": ".sha256"}
                sfv_path = validate_destination(
                    p.with_suffix(ext_map.get(alg, f".{alg}")), label="sfv_file"
                )
                sfv_path.write_text(f"{checksum}  {p.name}\n")
                sfv_file = str(sfv_path)
            results.append(ChecksumResult(
                file=fp, checksum=checksum,
                algorithm=req.algorithm, sfv_file=sfv_file,
            ))
        except Exception as exc:
            results.append(ChecksumResult(file=fp, algorithm=req.algorithm,
                                          error=str(exc)))

    return ChecksumResponse(results=results, algorithm=req.algorithm)
