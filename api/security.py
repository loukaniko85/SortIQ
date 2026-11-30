"""
Security utilities for the SortIQ API — path validation and URL sanitisation.

Two independent defences live here:

* **Path containment** — :func:`validate_path` / :func:`allowed_roots` make sure
  every user-supplied path stays under one of the configured roots.
  :func:`is_within` is re-exported from :mod:`core.paths` for callers that need
  to re-validate a fully resolved destination just before touching the disk.

* **SSRF protection** — :func:`validate_webhook_url` and :func:`safe_post` stop
  outbound HTTP requests (webhooks) from reaching loopback, RFC1918,
  link-local, CGNAT, benchmarking or otherwise non-routable addresses —
  including when the host is given as an IPv4-mapped IPv6 literal
  (``::ffff:127.0.0.1``) and when a redirect would bounce the request
  somewhere else.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import sys
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

import requests as _requests
from fastapi import HTTPException

# ``core`` lives one level above ``api/`` — make it importable when this module
# is loaded from an arbitrary working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.paths import is_within  # noqa: E402


# ── Allowed roots ────────────────────────────────────────────────────────────
# File-operation endpoints only accept paths under these directories.
# SORTIQ_ALLOWED_ROOTS: comma-separated list of absolute directory paths.
# Defaults to /media + user home so local and Docker both work out of the box.

def allowed_roots() -> List[Path]:
    """Return the resolved list of directories file operations may touch."""
    env = os.environ.get("SORTIQ_ALLOWED_ROOTS", "").strip()
    if env:
        return [Path(p.strip()).resolve() for p in env.split(",") if p.strip()]
    return [
        Path("/media").resolve(),
        Path.home().resolve(),
    ]


# Backwards-compatible private alias (older call sites).
_allowed_roots = allowed_roots


def validate_path(raw: str, *, must_exist: bool = False, label: str = "path") -> Path:
    """Resolve *raw* and verify it falls under an allowed root.

    Raises HTTPException(400/403/404) on violation.
    """
    if not raw or not raw.strip():
        raise HTTPException(400, f"Empty {label}")

    # ``Path.resolve()`` follows symlinks, so this also catches symlink escapes.
    resolved = Path(raw).resolve()

    # Block obvious traversal even before root check
    if ".." in Path(raw).parts:
        raise HTTPException(400, f"Path traversal not allowed in {label}: {raw}")

    roots = allowed_roots()
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise HTTPException(
            403,
            f"{label} '{raw}' is outside the allowed directories. "
            f"Allowed roots: {[str(r) for r in roots]}",
        )

    if must_exist and not resolved.exists():
        raise HTTPException(404, f"{label} not found: {raw}")

    return resolved


def validate_file(raw: str, *, label: str = "file") -> Path:
    """Validate that *raw* is an existing **regular file** under an allowed root.

    Directories, sockets, FIFOs and dangling symlinks are rejected — several
    endpoints call ``shutil.move``/``shutil.copy2`` on the result, which would
    otherwise operate on something that is not a media file.
    """
    resolved = validate_path(raw, must_exist=True, label=label)
    if not resolved.is_file():
        raise HTTPException(400, f"{label} is not a regular file: {raw}")
    return resolved


def validate_paths(paths: List[str], *, label: str = "file",
                   must_exist: bool = False) -> List[Path]:
    """Validate a list of file/directory paths."""
    return [validate_path(p, label=label, must_exist=must_exist) for p in paths]


def validate_destination(dest: Path, *, label: str = "destination") -> Path:
    """Re-validate a **constructed** destination path against the allowed roots.

    ``core.paths.build_destination`` already sanitises the relative name; this
    is the belt-and-braces check performed on the final resolved path right
    before ``mkdir``/``move``/``copy`` so that symlinked parents cannot move a
    destination out of the sandbox.
    """
    resolved = Path(dest).resolve()
    roots = allowed_roots()
    if not any(is_within(resolved, root) for root in roots):
        raise HTTPException(
            403,
            f"{label} '{resolved}' is outside the allowed directories. "
            f"Allowed roots: {[str(r) for r in roots]}",
        )
    return resolved


# ── Webhook URL validation (SSRF) ────────────────────────────────────────────

_BLOCKED_NETS = [
    ipaddress.ip_network("0.0.0.0/8"),          # "this network"
    ipaddress.ip_network("10.0.0.0/8"),         # RFC1918
    ipaddress.ip_network("100.64.0.0/10"),      # CGNAT / shared address space
    ipaddress.ip_network("127.0.0.0/8"),        # loopback
    ipaddress.ip_network("169.254.0.0/16"),     # link-local (cloud metadata)
    ipaddress.ip_network("172.16.0.0/12"),      # RFC1918
    ipaddress.ip_network("192.0.0.0/24"),       # IETF protocol assignments
    ipaddress.ip_network("192.168.0.0/16"),     # RFC1918
    ipaddress.ip_network("198.18.0.0/15"),      # benchmarking
    ipaddress.ip_network("224.0.0.0/4"),        # multicast
    ipaddress.ip_network("240.0.0.0/4"),        # reserved (incl. 255.255.255.255)
    ipaddress.ip_network("::/128"),             # unspecified
    ipaddress.ip_network("::1/128"),            # loopback
    ipaddress.ip_network("64:ff9b::/96"),       # NAT64
    ipaddress.ip_network("2001:db8::/32"),      # documentation
    ipaddress.ip_network("fc00::/7"),           # unique local
    ipaddress.ip_network("fe80::/10"),          # link-local
]


def _normalise_ip(ip: "ipaddress.IPv4Address | ipaddress.IPv6Address"):
    """Unwrap IPv4-mapped IPv6 addresses (``::ffff:127.0.0.1`` → ``127.0.0.1``).

    Without this, ``::ffff:127.0.0.1`` is not a member of ``127.0.0.0/8`` and
    would slip past the block list.
    """
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return mapped
        # 6to4 (2002::/16) embeds an IPv4 address in bytes 2..6
        if ip.sixtofour is not None:
            return ip.sixtofour
    return ip


def _is_blocked_address(ip) -> bool:
    """Return True if *ip* is private, loopback, link-local or otherwise unsafe."""
    ip = _normalise_ip(ip)
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return True
    return any(ip in net for net in _BLOCKED_NETS)


def _resolve_and_validate(hostname: str, port: Optional[int]) -> None:
    """Resolve *hostname* and reject it if **any** address is unsafe.

    Resolving (rather than trusting the literal string) defeats DNS names that
    point at internal infrastructure.
    """
    try:
        addr_infos = socket.getaddrinfo(
            hostname, port, proto=socket.IPPROTO_TCP,
        )
    except socket.gaierror:
        raise HTTPException(400, f"Cannot resolve webhook hostname: {hostname}")

    if not addr_infos:
        raise HTTPException(400, f"Webhook hostname did not resolve: {hostname}")

    for _family, _type, _proto, _canon, sockaddr in addr_infos:
        try:
            ip = ipaddress.ip_address(sockaddr[0].split("%", 1)[0])
        except ValueError:
            continue
        if _is_blocked_address(ip):
            raise HTTPException(
                400,
                f"Webhook URL resolves to a private/loopback address "
                f"({_normalise_ip(ip)}). Use a publicly routable URL.",
            )


def _check_url(url: str) -> str:
    """Validate scheme/host and the resolved addresses; return *url*."""
    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise HTTPException(
            400,
            f"Webhook URL must use http:// or https:// (got {parsed.scheme!r})",
        )

    hostname = parsed.hostname
    if not hostname:
        raise HTTPException(400, "Webhook URL has no hostname")

    # Credentials in the URL are a red flag and are never needed for webhooks.
    if parsed.username or parsed.password:
        raise HTTPException(400, "Webhook URL must not contain credentials")

    try:
        port = parsed.port
    except ValueError:
        raise HTTPException(400, "Webhook URL has an invalid port")

    # Validate the literal first when it is an IP (covers ::ffff:127.0.0.1).
    try:
        _resolve_and_validate(hostname, port)
    except HTTPException:
        raise
    return url


def validate_webhook_url(url: Optional[str]) -> Optional[str]:
    """Validate that *url* is a safe HTTP(S) webhook destination.

    Returns the URL unchanged if valid, or None if url is None/empty.
    Raises HTTPException(400) if the URL is invalid or targets a private network.
    """
    if not url:
        return None
    return _check_url(url)


def safe_post(url: Optional[str], **kwargs) -> "_requests.Response":
    """POST to a validated webhook URL without following redirects.

    Re-validates the URL (including a fresh DNS resolution) immediately before
    the request, so a hostname change between request submission and job
    completion cannot point the callback at internal infrastructure.

    ``allow_redirects`` is forced to ``False``; a 3xx response is returned to
    the caller as a failure instead of being followed to an unvalidated host.

    Raises ``HTTPException(400)`` for an invalid/missing URL and
    ``ValueError`` when the server answers with a redirect.
    """
    if not url:
        raise HTTPException(400, "Webhook URL is not configured")

    validated = _check_url(url)

    # Never let requests follow a redirect to an unvalidated destination.
    kwargs.pop("allow_redirects", None)
    timeout = kwargs.pop("timeout", 10)
    response = _requests.post(
        validated, timeout=timeout, allow_redirects=False, **kwargs
    )

    # Defence in depth: validate whatever the server claims as its final URL.
    final_url = getattr(response, "url", None) or validated
    if final_url != validated:
        _check_url(final_url)

    if 300 <= response.status_code < 400:
        location = response.headers.get("Location", "")
        if location:
            _check_url(location if location.startswith("http") else final_url)
        raise ValueError(
            f"Webhook endpoint answered with redirect ({response.status_code}); "
            "redirects are not followed."
        )

    return response
