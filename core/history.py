"""
Rename history manager - tracks rename operations for undo/redo.

On-disk format (schema version 2)::

    {
      "version": 2,
      "history": [ {..., "operation": "move"|"copy"}, ... ],
      "current_index": 3
    }

Older files contained a bare JSON list; they are migrated on load (each
operation gets ``"operation": "move"``) and rewritten in the new format.
The file is written atomically with mode 0600.
"""

import json
import logging
import os
import threading
from typing import Dict, List, Optional
from datetime import datetime

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
MAX_HISTORY = 100
_FILE_MODE = 0o600


class RenameHistory:
    """Manages rename history for undo/redo operations"""

    def __init__(self, history_file: str = None):
        self.history_file = history_file or os.path.join(
            os.path.expanduser("~"), ".sortiq", "history.json"
        )
        self.history: List[Dict] = []
        self.current_index = -1
        self._lock = threading.Lock()
        self._ensure_history_dir()
        self._load_history()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _ensure_history_dir(self):
        """Ensure history directory exists"""
        history_dir = os.path.dirname(self.history_file)
        if history_dir:
            os.makedirs(history_dir, exist_ok=True)

    def _load_history(self):
        """Load history from file, migrating the old bare-list format."""
        if not os.path.exists(self.history_file):
            return

        try:
            with open(self.history_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as exc:
            # Do not silently reset: leave the file alone, but make the failure
            # visible in the logs so it can be inspected / recovered manually.
            log.error(
                "Corrupt history file %s — starting with empty history: %s",
                self.history_file, exc, exc_info=True,
            )
            return

        try:
            needs_rewrite = False
            if isinstance(raw, list):
                # Legacy format: bare list, current index implied at the end.
                operations = raw
                index = len(operations) - 1
                needs_rewrite = True
            elif isinstance(raw, dict):
                operations = raw.get("history") or []
                if not isinstance(operations, list):
                    raise TypeError("'history' is not a list")
                index = raw.get("current_index", len(operations) - 1)
                needs_rewrite = raw.get("version") != SCHEMA_VERSION
            else:
                raise TypeError(f"unexpected JSON root: {type(raw).__name__}")

            clean: List[Dict] = []
            for op in operations:
                if not isinstance(op, dict):
                    log.warning("Ignoring malformed history entry: %r", op)
                    continue
                op = dict(op)
                if op.get("operation") not in ("move", "copy"):
                    op["operation"] = "move"
                    needs_rewrite = True
                clean.append(op)

            try:
                index = int(index)
            except (TypeError, ValueError):
                index = len(clean) - 1
                needs_rewrite = True

            self.history = clean
            self.current_index = self._clamp(index, len(clean))

            # Cap oversized files on load as well, keeping the cursor valid.
            if len(self.history) > MAX_HISTORY:
                overflow = len(self.history) - MAX_HISTORY
                self.history = self.history[overflow:]
                self.current_index = self._clamp(
                    self.current_index - overflow, len(self.history)
                )
                needs_rewrite = True
        except Exception as exc:
            log.error(
                "Unreadable history structure in %s — starting empty: %s",
                self.history_file, exc, exc_info=True,
            )
            self.history = []
            self.current_index = -1
            return

        if needs_rewrite:
            with self._lock:
                self._save_history()

    def _save_history(self):
        """Save history atomically with mode 0600. Must hold ``self._lock``."""
        tmp_path = self.history_file + ".tmp"
        payload = {
            "version": SCHEMA_VERSION,
            "history": self.history,
            "current_index": self.current_index,
        }
        try:
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, _FILE_MODE)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            os.replace(tmp_path, self.history_file)
            try:
                os.chmod(self.history_file, _FILE_MODE)
            except OSError as exc:
                log.debug("Could not chmod history file: %s", exc)
        except Exception as exc:
            log.error("Error saving history: %s", exc)
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass

    # ── Cursor ────────────────────────────────────────────────────────────────

    @staticmethod
    def _clamp(index: int, length: int) -> int:
        """Clamp *index* into ``[-1, length - 1]``."""
        if length <= 0:
            return -1
        return max(-1, min(int(index), length - 1))

    def set_current_index(self, idx: int):
        """Set the undo/redo cursor (locked, persisted)."""
        try:
            idx = int(idx)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"current_index must be an integer, got {idx!r}") from exc
        with self._lock:
            self.current_index = self._clamp(idx, len(self.history))
            self._save_history()

    # ── Mutation ──────────────────────────────────────────────────────────────

    def add_operation(
        self,
        original_path: str,
        new_path: str,
        match_info: Dict = None,
        operation: str = "move",
    ):
        """Add a rename/copy operation to history."""
        if operation not in ("move", "copy"):
            operation = "move"

        entry = {
            "timestamp": datetime.now().isoformat(),
            "original_path": original_path,
            "new_path": new_path,
            "operation": operation,
            "match_info": match_info or {},
        }
        with self._lock:
            # Remove any operations after current index (when undoing)
            if self.current_index < len(self.history) - 1:
                self.history = self.history[:self.current_index + 1]

            self.history.append(entry)
            self.current_index = len(self.history) - 1

            self._truncate_to_cap()
            self._save_history()

    def _truncate_to_cap(self):
        """Keep only the newest ``MAX_HISTORY`` entries without breaking the cursor."""
        overflow = len(self.history) - MAX_HISTORY
        if overflow <= 0:
            return
        self.history = self.history[overflow:]
        self.current_index -= overflow
        self.current_index = self._clamp(self.current_index, len(self.history))

    # ── Undo / redo ───────────────────────────────────────────────────────────

    def can_undo(self) -> bool:
        """Check if undo is possible"""
        with self._lock:
            return self.current_index >= 0

    def can_redo(self) -> bool:
        """Check if redo is possible"""
        with self._lock:
            return self.current_index < len(self.history) - 1

    def undo(self) -> Optional[Dict]:
        """Get the last operation to undo"""
        with self._lock:
            if self.current_index < 0:
                return None
            operation = self.history[self.current_index]
            self.current_index -= 1
            self._save_history()
        return operation

    def redo(self) -> Optional[Dict]:
        """Get the next operation to redo"""
        with self._lock:
            if self.current_index >= len(self.history) - 1:
                return None
            self.current_index += 1
            operation = self.history[self.current_index]
            self._save_history()
        return operation

    def revert_undo(self):
        """Restore index after a failed undo (file missing / move failed).

        Call this instead of directly incrementing current_index so that
        the lock is held and the history file is updated consistently.
        """
        with self._lock:
            self.current_index = self._clamp(
                self.current_index + 1, len(self.history)
            )
            self._save_history()

    def revert_redo(self):
        """Restore index after a failed redo (source file missing / move failed)."""
        with self._lock:
            self.current_index = self._clamp(
                self.current_index - 1, len(self.history)
            )
            self._save_history()

    def get_last_operations(self, count: int = 10) -> List[Dict]:
        """Get last N operations"""
        with self._lock:
            start = max(0, len(self.history) - count)
            return list(self.history[start:])
