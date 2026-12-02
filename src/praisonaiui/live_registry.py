"""Live local server/session auto-discovery registry (`~/.praisonai/live/<pid>.json`).

Inspired by Claude Code's ``~/.claude/sessions/<pid>.json``: each running
PraisonAIUI / plugin server atomically publishes its local PID, URL, MCP URL,
workspaces, and status (never secrets or tokens), allowing CLIs and external
agents to discover and attach to active sessions without manual ``--url`` flags.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Union


def get_default_live_dir() -> Path:
    """Return ``$PRAISONAI_HOME/live`` or ``~/.praisonai/live``."""
    base = os.environ.get("PRAISONAI_HOME", "").strip()
    root = Path(base).expanduser() if base else (Path.home() / ".praisonai")
    return root / "live"


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) on Windows calls TerminateProcess: probe via the Win32 API.
        import ctypes

        k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return k32.GetLastError() == 5  # ERROR_ACCESS_DENIED: exists, not ours
        code = ctypes.c_ulong()
        try:
            return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(handle)  # 259 == STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


@dataclass
class LiveSessionRecord:
    """Metadata advertised by a live local PraisonAIUI / plugin server."""

    pid: int
    kind: str
    url: str
    mcp_url: str = ""
    workspaces: List[str] = field(default_factory=list)
    active_runs: int = 0
    status: str = "idle"
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class LiveSessionRegistry:
    """Manages atomic registration and pruning of ``<live_dir>/<pid>.json``."""

    def __init__(self, live_dir: Optional[Union[str, Path]] = None) -> None:
        self._dir = Path(live_dir) if live_dir is not None else get_default_live_dir()
        self._owned_path: Optional[Path] = None
        self._record: Optional[LiveSessionRecord] = None

    @property
    def live_dir(self) -> Path:
        return self._dir

    def _write_atomic(self, path: Path, payload: Dict[str, Any]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._dir, 0o700)
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(prefix=".live-", suffix=".tmp", dir=str(self._dir))
        try:
            try:
                os.fchmod(fd, 0o600)
            except (AttributeError, OSError):
                pass
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, separators=(",", ":"))
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def register(
        self,
        *,
        kind: str,
        url: str,
        mcp_url: str = "",
        workspaces: Optional[List[str]] = None,
        status: str = "idle",
        pid: Optional[int] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> LiveSessionRecord:
        proc_pid = os.getpid() if pid is None else int(pid)
        rec = LiveSessionRecord(
            pid=proc_pid,
            kind=(kind or "aiui").strip() or "aiui",
            url=url.rstrip("/"),
            mcp_url=mcp_url.rstrip("/") if mcp_url else "",
            workspaces=list(workspaces or []),
            status=status,
            metadata=dict(metadata or {}),
        )
        path = self._dir / f"{proc_pid}.json"
        self._write_atomic(path, rec.to_dict())
        self._owned_path = path
        self._record = rec
        return rec

    def update(
        self,
        *,
        status: Optional[str] = None,
        active_runs: Optional[int] = None,
        workspaces: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[LiveSessionRecord]:
        if self._record is None or self._owned_path is None:
            return None
        if status is not None:
            self._record.status = status
        if active_runs is not None:
            self._record.active_runs = int(active_runs)
        if workspaces is not None:
            self._record.workspaces = list(workspaces)
        if metadata is not None:
            self._record.metadata.update(metadata)
        self._record.updated_at = datetime.now(timezone.utc).isoformat()
        self._write_atomic(self._owned_path, self._record.to_dict())
        return self._record

    def unregister(self) -> None:
        if self._owned_path is not None:
            try:
                self._owned_path.unlink(missing_ok=True)
            except OSError:
                pass
        self._owned_path = None
        self._record = None


def discover_live_sessions(
    *,
    kind: Optional[str] = None,
    live_dir: Optional[Union[str, Path]] = None,
    prune_stale: bool = True,
) -> List[Dict[str, Any]]:
    """Return active live session manifests sorted newest-first, pruning dead PIDs."""
    root = Path(live_dir) if live_dir is not None else get_default_live_dir()
    if not root.is_dir():
        return []
    found: List[Dict[str, Any]] = []
    for entry in root.glob("*.json"):
        try:
            data = json.loads(entry.read_text(encoding="utf-8"))
            pid = int(data.get("pid") or 0)
        except Exception:
            if prune_stale:
                entry.unlink(missing_ok=True)
            continue
        if not _is_pid_alive(pid):
            if prune_stale:
                entry.unlink(missing_ok=True)
            continue
        if kind and data.get("kind") != kind:
            continue
        found.append(data)
    found.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
    return found


__all__ = [
    "LiveSessionRecord",
    "LiveSessionRegistry",
    "discover_live_sessions",
    "get_default_live_dir",
]
