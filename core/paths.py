"""
Path-safety helpers shared by the CLI, the API and the GUI.

All user/database-controlled strings that end up in a filename must pass
through :func:`sanitize_component`, and every generated relative destination
must pass through :func:`build_destination` before touching the filesystem.

The helpers are deliberately dependency-free so ``api/`` and ``main.py`` can
import them without pulling in optional packages.
"""

import os
import re
from pathlib import Path
from typing import Iterable, List, Optional, Union

__all__ = ["sanitize_component", "is_within", "build_destination"]

# Characters that are illegal (or dangerous) in filenames on at least one of
# Windows / macOS / Linux.  ``/`` and ``\`` are handled separately because they
# are path separators, not just "bad characters".
_ILLEGAL_CHARS = re.compile(r'[<>:"|?*\x00-\x1f\x7f]')

# Windows reserved device names (case-insensitive, with or without extension).
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

_MAX_COMPONENT_LEN = 180


def _as_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def sanitize_component(value: Union[str, None]) -> str:
    """Return a single path component safe for every supported filesystem.

    * path separators are replaced by spaces (``"Face/Off"`` → ``"Face Off"``)
    * control characters and ``<>:"|?*`` are removed
    * runs of whitespace are collapsed
    * leading/trailing dots and spaces are stripped (Windows compatibility)
    * Windows device names are prefixed with ``_``

    The result may be an empty string (e.g. for ``".."`` or ``"???"``); callers
    that require a name must handle that case explicitly.

    >>> sanitize_component("../evil")
    'evil'
    >>> sanitize_component("..")
    ''
    """
    text = _as_text(value)
    if not text:
        return ""

    # Treat both separators as "not allowed in a component".  Replacing with a
    # space keeps readable titles ("Face/Off" -> "Face Off").
    text = text.replace("/", " ").replace("\\", " ")
    text = _ILLEGAL_CHARS.sub("", text)
    text = re.sub(r"\s+", " ", text)
    # A component that is only dots/whitespace ("..", " . ") is traversal.
    text = text.strip()
    text = re.sub(r"^[.\s]+|[.\s]+$", "", text)
    text = text.strip()

    if not text:
        return ""

    if len(text) > _MAX_COMPONENT_LEN:
        text = text[:_MAX_COMPONENT_LEN].rstrip(" .")

    stem = text.split(".", 1)[0].strip().upper()
    if stem in _RESERVED_NAMES:
        text = "_" + text

    return text


def is_within(path: Union[str, os.PathLike], root: Union[str, os.PathLike]) -> bool:
    """Return True when *path* resolves to *root* or a location below it."""
    try:
        candidate = Path(path).resolve()
        base = Path(root).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if candidate == base:
        return True
    return base in candidate.parents


def _looks_absolute(name: str) -> bool:
    if not name:
        return False
    if name.startswith(("/", "\\")):
        return True
    if os.path.isabs(name):
        return True
    # Windows drive / UNC forms, even when running on POSIX.
    if re.match(r"^[A-Za-z]:", name):
        return True
    return False


def _split_relative(relative_name: Union[str, os.PathLike]) -> List[str]:
    """Split a user-supplied relative name into validated components.

    Raises :class:`ValueError` for absolute paths, traversal segments and any
    segment that sanitises down to nothing.
    """
    if isinstance(relative_name, os.PathLike):
        relative_name = os.fspath(relative_name)
    if not isinstance(relative_name, str):
        raise ValueError(f"Destination name must be a string, got {type(relative_name)!r}")

    text = relative_name.replace("\\", "/")
    if _looks_absolute(text):
        raise ValueError(f"Destination must be relative, got absolute path: {relative_name!r}")

    components: List[str] = []
    for raw in text.split("/"):
        raw = raw.strip()
        if raw in ("", "."):
            continue
        if raw == "..":
            raise ValueError(f"Destination may not contain '..': {relative_name!r}")

        safe = sanitize_component(raw)
        if not safe:
            raise ValueError(
                f"Destination component is empty after sanitising: {raw!r}"
            )
        components.append(safe)

    if not components:
        raise ValueError(f"Destination name is empty: {relative_name!r}")
    return components


def build_destination(
    base: Union[str, os.PathLike],
    relative_name: Union[str, os.PathLike],
    allowed_roots: Optional[Iterable[Union[str, os.PathLike]]] = None,
) -> Path:
    """Join *relative_name* onto *base* and prove the result stays inside.

    * absolute paths and ``..`` segments are rejected (``ValueError``)
    * every component is sanitised with :func:`sanitize_component`
    * the final path is resolved and checked to be inside *base*
    * when *allowed_roots* is supplied, the result must also be inside one of
      those roots

    Returns the resolved destination path; the parent directory is *not*
    created — callers decide when to touch the filesystem.
    """
    base_path = Path(base)
    components = _split_relative(relative_name)

    dest = base_path.joinpath(*components)

    # Resolve before the containment checks so symlinked bases/segments cannot
    # smuggle the destination outside the allowed roots.
    try:
        resolved = dest.resolve()
    except (OSError, RuntimeError):
        resolved = dest

    if not is_within(resolved, base_path):
        raise ValueError(f"Destination escapes the base directory: {dest}")

    if allowed_roots is not None:
        roots = [Path(r) for r in allowed_roots]
        if not any(is_within(resolved, root) for root in roots):
            raise ValueError(
                f"Destination {dest} is outside the allowed roots "
                f"({', '.join(str(r) for r in roots)})"
            )

    return resolved
