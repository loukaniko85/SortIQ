"""
API key authentication for the SortIQ REST API.

Security model
--------------
Authentication is **enabled by default**.  Every request must present the
configured API key, either as an ``X-Api-Key`` header or as an
``Authorization: Bearer <key>`` header.

The expected key is read from (in order):

1. the ``SORTIQ_API_KEY`` environment variable,
2. the ``sortiq_api_key`` entry in ``~/.sortiq/settings.json``.

When no key is configured anywhere the middleware **fails closed**: every
non-public request is answered with ``401`` and a JSON body explaining how to
configure one.  (The Docker entrypoint generates a random key automatically
and prints it once to the container log.)

Authentication can only be turned off *explicitly*, by setting
``SORTIQ_AUTH_DISABLED`` to a truthy value (``1``, ``true``, ``yes``, ``on``).
That escape hatch is meant for isolated/trusted networks only — never expose a
``SORTIQ_AUTH_DISABLED`` instance to the internet.

Implementation notes
--------------------
* The middleware answers with a :class:`JSONResponse` instead of raising
  ``HTTPException``.  Raising inside ``BaseHTTPMiddleware.dispatch`` bypasses
  Starlette's exception middleware and surfaces as an opaque ``500``.
* ``OPTIONS`` pre-flight requests are exempt, otherwise the CORS middleware
  (which sits *inside* this one) never gets a chance to answer them.
* Key comparison uses :func:`secrets.compare_digest`, so an attacker cannot
  learn the key byte-by-byte from response timing.
"""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

# Paths that are always accessible without authentication.
# Only static/documentation endpoints and the unauthenticated health probe.
_PUBLIC_PATHS = frozenset({
    "/",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/api/v1/health",
    "/docs/oauth2-redirect",
})

# Values of SORTIQ_AUTH_DISABLED that are considered "true".
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def auth_disabled() -> bool:
    """Return True only if auth was *explicitly* disabled via the environment."""
    return os.environ.get("SORTIQ_AUTH_DISABLED", "").strip().lower() in _TRUTHY


def _read_api_key() -> str:
    """Read the API key from env var, falling back to settings.json."""
    key = os.environ.get("SORTIQ_API_KEY", "").strip()
    if key:
        return key
    try:
        settings = json.loads(
            (Path.home() / ".sortiq" / "settings.json").read_text()
        )
        return (settings.get("sortiq_api_key") or "").strip()
    except Exception:
        return ""


def _extract_token(request: Request) -> Optional[str]:
    """Extract the API key from the request headers."""
    # X-Api-Key header (preferred)
    key = request.headers.get("X-Api-Key")
    if key:
        return key.strip()

    # Authorization: Bearer <key>
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()

    return None


def _unauthorized(detail: str) -> JSONResponse:
    return JSONResponse(status_code=401, content={"detail": detail})


def _forbidden(detail: str) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": detail})


class ApiKeyMiddleware(BaseHTTPMiddleware):
    """Enforce API key authentication (enabled by default, fail-closed)."""

    async def dispatch(self, request: Request, call_next):
        # CORS pre-flight requests never touch a route handler and carry no
        # credentials, so let them through to the CORS middleware.
        if request.method == "OPTIONS":
            return await call_next(request)

        path = request.url.path

        # Documentation / health endpoints stay reachable so operators can
        # diagnose an instance without knowing the key.
        if path in _PUBLIC_PATHS or path.startswith(("/docs", "/redoc")):
            return await call_next(request)

        # Explicit opt-out for isolated/trusted networks only.
        if auth_disabled():
            return await call_next(request)

        required_key = _read_api_key()
        if not required_key:
            return _unauthorized(
                "No API key is configured. Set SORTIQ_API_KEY (or the "
                "'sortiq_api_key' entry in ~/.sortiq/settings.json), or set "
                "SORTIQ_AUTH_DISABLED=1 to consciously disable authentication "
                "on a trusted network."
            )

        token = _extract_token(request)
        if not token:
            return _unauthorized(
                "API key required. Send it as an 'X-Api-Key' header or as "
                "'Authorization: Bearer <key>'."
            )

        # compare_digest is timing-safe; compare bytes so non-ASCII input
        # cannot raise TypeError.
        if not secrets.compare_digest(
            token.encode("utf-8", "replace"),
            required_key.encode("utf-8", "replace"),
        ):
            return _forbidden("Invalid API key.")

        return await call_next(request)
