"""
/api/v1/presets  — naming scheme preset management
/api/v1/history  — rename history, undo, redo

Undo/redo replays paths that were persisted to ``history.json``, i.e. data
that is *not* trusted input. Every path is therefore re-validated against the
configured allowed roots before any filesystem operation, destinations are
checked for existing files (undo/redo never overwrite), and a failed replay
rewinds the history cursor with ``revert_undo()`` / ``revert_redo()`` so the
entry can be retried.
"""

from __future__ import annotations
import shutil
from pathlib import Path
from typing import Tuple

from fastapi import APIRouter, HTTPException, Query

from ..models import (
    PresetsResponse, PresetEntry, PresetCreateRequest,
    HistoryResponse, HistoryEntry, UndoRedoResponse,
)
from ..security import validate_destination, validate_path

presets_router = APIRouter(prefix="/presets", tags=["Presets"])
history_router = APIRouter(prefix="/history", tags=["History"])


# Module-level singletons — presets and history load from disk once at startup,
# not on every API request (unnecessary repeated file I/O).
_preset_manager = None
_rename_history = None

def _pm():
    global _preset_manager
    if _preset_manager is None:
        from core.presets import PresetManager
        _preset_manager = PresetManager()
    return _preset_manager

def _hist():
    global _rename_history
    if _rename_history is None:
        from core.history import RenameHistory
        _rename_history = RenameHistory()
    return _rename_history


def _validated_pair(op: dict, src_key: str, dest_key: str) -> Tuple[Path, Path]:
    """Validate the two paths stored in a history entry.

    Both paths must live under an allowed root (``history.json`` is user-
    writable data, so it cannot be trusted). ``HTTPException`` is raised for
    a violation and converted to a failure response by the callers.
    """
    src  = validate_path(op.get(src_key) or "",  label=f"history {src_key}")
    dest = validate_path(op.get(dest_key) or "", label=f"history {dest_key}")
    return src, dest


def _op_kind(op: dict) -> str:
    """Return the recorded operation kind, defaulting to a plain move."""
    return (op.get("operation") or "move").lower()


# ── Presets ───────────────────────────────────────────────────────────────────

@presets_router.get("", response_model=PresetsResponse,
                    summary="List all naming presets")
def list_presets():
    """Return all built-in and user-saved naming scheme presets."""
    pm = _pm()
    return PresetsResponse(
        presets=[PresetEntry(name=n, scheme=s) for n, s in pm.presets.items()]
    )


@presets_router.post("", response_model=PresetEntry, status_code=201,
                     summary="Create or update a named preset")
def create_preset(req: PresetCreateRequest):
    """Save a naming scheme under a custom name. Overwrites if name exists."""
    pm = _pm()
    pm.save_preset(req.name, req.scheme)
    return PresetEntry(name=req.name, scheme=req.scheme)


@presets_router.delete("/{name}", status_code=204, summary="Delete a preset")
def delete_preset(name: str):
    """
    Delete a user-saved preset by name.
    Built-in presets (Plex, Kodi, Jellyfin…) cannot be deleted.
    """
    from core.presets import _BUILTIN_PRESETS
    if name in _BUILTIN_PRESETS:
        raise HTTPException(400, f"Cannot delete built-in preset: {name!r}")
    pm = _pm()
    if name not in pm.presets:
        raise HTTPException(404, f"Preset not found: {name!r}")
    pm.delete_preset(name)


# ── History ───────────────────────────────────────────────────────────────────

@history_router.get("", response_model=HistoryResponse,
                    summary="Get rename history")
def get_history(limit: int = Query(50, ge=1, le=500)):
    """Return the last N rename operations with undo/redo availability."""
    h = _hist()
    ops = h.get_last_operations(limit)
    entries = [HistoryEntry(**op) for op in ops]
    return HistoryResponse(
        entries  = entries,
        total    = len(h.history),
        can_undo = h.can_undo(),
        can_redo = h.can_redo(),
    )


@history_router.post("/undo", response_model=UndoRedoResponse,
                     summary="Undo the last rename operation")
def undo_rename():
    """
    Reverse the most recent rename operation.

    * ``move`` — the file is moved back to its original path.
    * ``copy`` — the copy is deleted; the original file is never touched.

    The source must still exist, and the destination must not already exist
    (undo never overwrites a file). On failure the history cursor is restored
    with ``revert_undo()`` so the operation can be retried.
    """
    h = _hist()
    op = h.undo()
    if not op:
        return UndoRedoResponse(success=False, message="Nothing to undo")

    def _fail(message: str) -> UndoRedoResponse:
        h.revert_undo()
        return UndoRedoResponse(
            success=False, operation=HistoryEntry(**op), message=message,
        )

    try:
        src, dest = _validated_pair(op, "new_path", "original_path")
    except HTTPException as exc:
        return _fail(f"Undo refused: {exc.detail}")

    try:
        if _op_kind(op) == "copy":
            # Undo of a copy removes the copy; the original stays where it is.
            if not src.is_file():
                return _fail(f"Copy no longer exists at: {src}")
            src.unlink()
            return UndoRedoResponse(
                success=True,
                operation=HistoryEntry(**op),
                message=f"Removed copy: {src.name}",
            )

        if not src.is_file():
            return _fail(f"File no longer exists at renamed path: {src}")

        if dest.exists() and dest != src:
            return _fail(f"Refusing to overwrite existing file: {dest}")

        dest.parent.mkdir(parents=True, exist_ok=True)
        # Re-validate the final resolved destination just before the move.
        dest = validate_destination(dest, label="destination")
        if dest.exists() and dest != src:
            return _fail(f"Refusing to overwrite existing file: {dest}")

        shutil.move(str(src), str(dest))
        return UndoRedoResponse(
            success=True,
            operation=HistoryEntry(**op),
            message=f"Undone: {src.name} → {dest.name}",
        )
    except HTTPException as exc:
        return _fail(f"Undo refused: {exc.detail}")
    except Exception as exc:
        return _fail(f"Undo failed: {exc}")


@history_router.post("/redo", response_model=UndoRedoResponse,
                     summary="Redo a previously undone rename")
def redo_rename():
    """
    Re-apply a rename that was previously undone.

    * ``move`` — the file is moved to the recorded destination again.
    * ``copy`` — the file is copied again, leaving the original in place.

    The source must still exist and the destination must not already exist
    (redo never overwrites a file). On failure the history cursor is restored
    with ``revert_redo()`` so the operation can be retried.
    """
    h = _hist()
    op = h.redo()
    if not op:
        return UndoRedoResponse(success=False, message="Nothing to redo")

    def _fail(message: str) -> UndoRedoResponse:
        h.revert_redo()
        return UndoRedoResponse(
            success=False, operation=HistoryEntry(**op), message=message,
        )

    try:
        src, dest = _validated_pair(op, "original_path", "new_path")
    except HTTPException as exc:
        return _fail(f"Redo refused: {exc.detail}")

    try:
        if not src.is_file():
            return _fail(f"File no longer exists at original path: {src}")

        if dest.exists() and dest != src:
            return _fail(f"Refusing to overwrite existing file: {dest}")

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest = validate_destination(dest, label="destination")
        if dest.exists() and dest != src:
            return _fail(f"Refusing to overwrite existing file: {dest}")

        if _op_kind(op) == "copy":
            shutil.copy2(str(src), str(dest))
            return UndoRedoResponse(
                success=True,
                operation=HistoryEntry(**op),
                message=f"Redone (copy): {src.name} → {dest.name}",
            )

        shutil.move(str(src), str(dest))
        return UndoRedoResponse(
            success=True,
            operation=HistoryEntry(**op),
            message=f"Redone: {src.name} → {dest.name}",
        )
    except HTTPException as exc:
        return _fail(f"Redo refused: {exc.detail}")
    except Exception as exc:
        return _fail(f"Redo failed: {exc}")


@history_router.delete("", status_code=204, summary="Clear all rename history")
def clear_history():
    """Permanently delete the entire rename history file and reset in-memory state."""
    h = _hist()
    try:
        Path(h.history_file).unlink(missing_ok=True)
        # Reset in-memory state so GET /history reflects the cleared state
        with h._lock:
            h.history.clear()
            h.current_index = -1
    except Exception as exc:
        raise HTTPException(500, f"Could not clear history: {exc}")
