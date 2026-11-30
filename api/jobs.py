"""
Async job queue for batch rename operations.
Jobs run in background threads; state is held in-memory.
"""

from __future__ import annotations

import os
import json
import shutil
import threading
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional, List

from fastapi import HTTPException

from .models import (
    JobRequest, JobSummary, JobDetail, JobStatus, JobProgress,
    RenameResult, MatchInfo, FileOperation,
)

import sys
sys.path.insert(0, str(Path(__file__).parent.parent))

from core.paths import build_destination  # noqa: E402
from .security import (  # noqa: E402
    allowed_roots,
    is_within,
    safe_post,
    validate_destination,
    validate_path,
)

MEDIA_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".m4v",
    ".mpg", ".mpeg", ".flv", ".wmv",
})

#: Hard cap on how many files a single job may touch after directory expansion.
MAX_EXPANDED_FILES = 5000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _match_info_from_dict(mi: dict) -> MatchInfo:
    allowed = set(MatchInfo.model_fields)
    return MatchInfo(**{k: v for k, v in mi.items() if k in allowed})


class Job:
    """Represents one batch rename job."""

    def __init__(self, job_id: str, request: JobRequest):
        self.job_id            = job_id
        self.request           = request
        self.status            = JobStatus.PENDING
        self.created_at        = _utcnow()
        self.started_at:   Optional[datetime] = None
        self.completed_at: Optional[datetime] = None
        self.progress          = JobProgress(current=0, total=0, percent=0.0)
        self.results:  List[RenameResult]     = []
        self.log:      List[str]              = []
        self.renamed_count  = 0
        self.error_count    = 0
        self.conflict_count = 0
        self.last_message: Optional[str]      = None
        self.error:        Optional[str]      = None
        self._cancelled     = False
        self._lock          = threading.Lock()

    def cancel(self):
        with self._lock:
            if self.status in (JobStatus.PENDING, JobStatus.RUNNING):
                self._cancelled = True
                self.status     = JobStatus.CANCELLED

    def to_summary(self) -> JobSummary:
        return JobSummary(
            job_id         = self.job_id,
            status         = self.status,
            created_at     = self.created_at,
            started_at     = self.started_at,
            completed_at   = self.completed_at,
            progress       = self.progress,
            file_count     = self.progress.total or len(self.request.files),
            renamed_count  = self.renamed_count,
            error_count    = self.error_count,
            conflict_count = self.conflict_count,
            last_message   = self.last_message,
            error          = self.error,
        )

    def to_detail(self) -> JobDetail:
        return JobDetail(
            **self.to_summary().model_dump(),
            request = self.request,
            results = self.results,
            log     = self.log[-200:],
        )

    def _log(self, msg: str):
        self.last_message = msg
        self.log.append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


class JobQueue:
    """Thread-safe in-memory job queue with background execution."""

    MAX_JOBS = 200

    def __init__(self):
        self._jobs: Dict[str, Job] = {}
        self._lock = threading.Lock()

    def submit(self, request: JobRequest) -> Job:
        job_id = str(uuid.uuid4())
        job    = Job(job_id, request)
        with self._lock:
            self._jobs[job_id] = job
            self._evict()
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    def get(self, job_id: str) -> Optional[Job]:
        with self._lock:
            return self._jobs.get(job_id)

    def list_all(self) -> List[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job:
            job.cancel()
            return True
        return False

    def delete(self, job_id: str) -> bool:
        with self._lock:
            if job_id in self._jobs:
                del self._jobs[job_id]
                return True
        return False

    # ── Internals ──────────────────────────────────────────────────────────────

    def _evict(self):
        """Drop oldest completed/failed jobs when over the cap."""
        done = [j for j in self._jobs.values()
                if j.status in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED)]
        excess = len(self._jobs) - self.MAX_JOBS
        if excess > 0:
            for old in sorted(done, key=lambda j: j.created_at)[:excess]:
                del self._jobs[old.job_id]

    def _run(self, job: Job):
        from core.matcher import MediaMatcher
        from core.renamer import FileRenamer
        from core.artwork import ArtworkDownloader
        from core.metadata_writer import MetadataWriter

        with job._lock:
            job.status     = JobStatus.RUNNING
            job.started_at = _utcnow()

        try:
            matcher    = MediaMatcher()
            renamer    = FileRenamer(job.request.naming_scheme)
            artwork_dl = ArtworkDownloader() if job.request.download_artwork else None
            meta_wr    = MetadataWriter()    if job.request.write_metadata   else None

            roots    = allowed_roots()
            out_base = (validate_path(job.request.output_dir, label="output_dir")
                        if job.request.output_dir else None)

            files = _expand_paths(job.request.files, log=job._log)
            total = len(files)
            with job._lock:
                job.progress = JobProgress(current=0, total=total, percent=0.0)
            job._log(f"Starting — {total} file(s)")

            processed = 0

            def _tick(current_file: str = ""):
                nonlocal processed
                processed += 1
                with job._lock:
                    job.progress.current      = processed
                    job.progress.percent      = round(processed / max(total, 1) * 100, 1)
                    job.progress.current_file = current_file

            # ── Phase 1: plan every destination before touching the disk ────
            plan: List[tuple] = []            # (source, match_info, destination)
            for fp in files:
                if job._cancelled:
                    break
                try:
                    # FIX: pass data_source.value (string) not the enum object
                    mi = matcher.match_file(
                        fp,
                        job.request.data_source.value,
                        extract_media_info=True,
                    )
                    if not mi:
                        job._log(f"✗  No match: {os.path.basename(fp)}")
                        job.results.append(RenameResult(
                            original=fp, success=False,
                            dry_run=job.request.dry_run, error="No match found",
                        ))
                        with job._lock:
                            job.error_count += 1
                        _tick(os.path.basename(fp))
                        continue

                    new_name  = renamer.generate_new_name(fp, mi, job.request.naming_scheme)
                    dest_base = out_base if out_base is not None else Path(fp).parent
                    # build_destination sanitises components, rejects absolute
                    # paths/traversal and validates membership of the roots.
                    dest = build_destination(dest_base, new_name, roots)
                    dest = validate_destination(dest, label="destination")
                except Exception as exc:
                    job._log(f"✗  Invalid destination: {os.path.basename(fp)} — {exc}")
                    job.results.append(RenameResult(
                        original=fp, success=False,
                        dry_run=job.request.dry_run, error=str(exc),
                    ))
                    with job._lock:
                        job.error_count += 1
                    _tick(os.path.basename(fp))
                    continue
                plan.append((fp, mi, dest))

            source_paths = {str(Path(fp).resolve()) for fp in files}
            dest_counts  = Counter(str(dest) for _, _, dest in plan)
            collisions   = {d for d, n in dest_counts.items() if n > 1}

            # ── Phase 2: execute ────────────────────────────────────────────
            for fp, mi, dest in plan:
                if job._cancelled:
                    break

                key = str(dest)
                src = Path(fp)

                if key in collisions:
                    job._log(f"⚠  Two files map to {dest.name} — skipped")
                    job.results.append(RenameResult(
                        original=fp, destination=key, success=False,
                        dry_run=job.request.dry_run, conflict=True,
                        error="Multiple files map to the same destination",
                    ))
                    with job._lock:
                        job.conflict_count += 1
                    _tick(src.name)
                    continue

                if key != str(src.resolve()) and key in source_paths:
                    job._log(f"⚠  Destination is another source file — skipped: {dest.name}")
                    job.results.append(RenameResult(
                        original=fp, destination=key, success=False,
                        dry_run=job.request.dry_run, conflict=True,
                        error="Destination is another source file in this batch",
                    ))
                    with job._lock:
                        job.conflict_count += 1
                    _tick(src.name)
                    continue

                if dest.exists() and dest != src and not job.request.overwrite:
                    job._log(f"⚠  Conflict: {dest.name}")
                    job.results.append(RenameResult(
                        original=fp, destination=key,
                        success=False, dry_run=job.request.dry_run, conflict=True,
                    ))
                    with job._lock:
                        job.conflict_count += 1
                    _tick(src.name)
                    continue

                try:
                    if not job.request.dry_run and dest != src:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        # Re-resolve right before writing: a symlinked parent
                        # must not be able to move the file out of the roots.
                        dest = validate_destination(dest, label="destination")
                        if job.request.operation == FileOperation.COPY:
                            shutil.copy2(str(src), str(dest))
                        else:
                            shutil.move(str(src), str(dest))

                        if artwork_dl:
                            try:
                                artwork_dl.download_poster(mi, str(dest.parent))
                            except Exception as e:
                                job._log(f"  ⚠ Artwork failed: {e}")
                        if meta_wr:
                            try:
                                meta_wr.write_metadata(str(dest), mi)
                            except Exception as e:
                                job._log(f"  ⚠ Metadata write failed: {e}")

                    mode = "DRY-RUN" if job.request.dry_run else job.request.operation.value.upper()
                    job._log(f"✓  [{mode}] {os.path.basename(fp)} → {dest.name}")
                    with job._lock:
                        job.renamed_count += 1
                    job.results.append(RenameResult(
                        original    = fp,
                        destination = str(dest),
                        success     = True,
                        dry_run     = job.request.dry_run,
                        match_info  = _match_info_from_dict(mi),
                    ))

                except Exception as exc:
                    job._log(f"✗  Error: {os.path.basename(fp)} — {exc}")
                    job.results.append(RenameResult(
                        original=fp, success=False,
                        dry_run=job.request.dry_run, error=str(exc),
                    ))
                    with job._lock:
                        job.error_count += 1

                _tick(src.name)

            with job._lock:
                job.progress.current = total
                job.progress.percent = 100.0
                job.status = JobStatus.CANCELLED if job._cancelled else JobStatus.COMPLETED
            job._log(
                f"Done — {job.renamed_count} renamed, "
                f"{job.error_count} errors, {job.conflict_count} conflicts"
            )

            if job.request.webhook_url and job.status == JobStatus.COMPLETED:
                _fire_webhook(job)

        except Exception as exc:
            job.status = JobStatus.FAILED
            job.error  = str(exc)
            job._log(f"Job failed: {exc}")
        finally:
            job.completed_at = _utcnow()


# ── Module-level singleton ────────────────────────────────────────────────────
queue = JobQueue()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _expand_paths(paths: List[str], log=None) -> List[str]:
    """Expand directory paths to individual media files; validate file paths.

    Every entry (and every file found by the expansion) must resolve to an
    existing regular file inside one of the allowed roots; anything else is
    skipped and reported through *log*.
    """
    roots = allowed_roots()
    result: List[str] = []
    seen: set = set()

    def _add(candidate: Path) -> bool:
        try:
            resolved = candidate.resolve()
        except OSError:
            return True
        if not resolved.is_file():
            return True
        if resolved.suffix.lower() not in MEDIA_EXTENSIONS:
            return True
        if not any(is_within(resolved, root) for root in roots):
            return True
        key = str(resolved)
        if key in seen:
            return True
        if len(result) >= MAX_EXPANDED_FILES:
            return False
        seen.add(key)
        result.append(key)
        return True

    for raw in paths:
        try:
            path = validate_path(raw, must_exist=True, label="file")
        except HTTPException as exc:
            if log:
                log(f"✗  Skipping {raw}: {exc.detail}")
            continue

        if path.is_dir():
            for candidate in sorted(path.rglob("*")):
                if not _add(candidate):
                    if log:
                        log(f"!  File limit ({MAX_EXPANDED_FILES}) reached — "
                            f"ignoring the rest of {path}")
                    return result
        elif path.is_file():
            _add(path)
        else:
            if log:
                log(f"✗  Not a regular file: {raw}")

    return result


def _fire_webhook(job: Job):
    try:
        payload = job.to_summary().model_dump(mode="json")
        # safe_post re-validates the URL (and its resolved addresses) right
        # before the request and refuses to follow redirects.
        safe_post(job.request.webhook_url, json=payload, timeout=10)
    except Exception as exc:
        job._log(f"Webhook failed: {exc}")
