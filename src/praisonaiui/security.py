"""Reusable security helpers for PraisonAIUI hosts and plugins.

Eliminates duplicated path-containment and bind-address auth checks across
plugins (e.g. ``aiui-code``) while keeping default-deny semantics (R8).
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Any, Optional, Union


class SecurityError(ValueError):
    """Raised when a path containment or bind-security check fails."""


def is_loopback_host(host: Any) -> bool:
    """Return True iff *host* is a loopback address (incl. IPv4-mapped ``::ffff:127.0.0.1``)."""
    clean = str(host or "").strip().strip("[]").lower()
    if not clean:
        return False
    if clean in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool(ip.is_loopback or (mapped is not None and mapped.is_loopback))


def enforce_bind_security(
    host: str,
    *,
    require_auth: bool = False,
    auth_token: Optional[str] = None,
) -> None:
    """Refuse binding to non-loopback interfaces unless auth is enabled."""
    if is_loopback_host(host):
        return
    tok = (
        auth_token
        or os.environ.get("AIUI_URL_TOKEN")
        or os.environ.get("GATEWAY_AUTH_TOKEN")
        or os.environ.get("AIUI_AUTH_SECRET")
        or ""
    ).strip()
    if require_auth or tok:
        return
    raise SecurityError(
        f"Refusing to bind to non-loopback host {host!r} without authentication. "
        "Pass require_auth=True or configure GATEWAY_AUTH_TOKEN / AIUI_AUTH_SECRET."
    )


def resolve_within_root(root: Union[str, Path], candidate: Union[str, Path]) -> Path:
    """Resolve *candidate* inside *root*, blocking ``..`` traversal and symlink escapes."""
    root_real = Path(root).resolve(strict=False)
    cand_path = Path(candidate)
    joined = cand_path if cand_path.is_absolute() else (root_real / cand_path)
    resolved = joined.resolve(strict=False)
    try:
        resolved.relative_to(root_real)
    except ValueError as exc:
        raise SecurityError(f"Path escapes allowed root {root_real}: {candidate!r}") from exc
    return resolved


__all__ = [
    "SecurityError",
    "enforce_bind_security",
    "is_loopback_host",
    "resolve_within_root",
]
