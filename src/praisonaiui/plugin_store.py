"""Protocol-driven durable Key-Value store for PraisonAIUI features & plugins.

Mirrors the thin-protocol + stdlib-SQLite pattern used across ``praisonaiagents``
(``runs/protocols.py``, ``background/sqlite_store.py``): zero external deps,
swappable for Redis/Postgres, thread-safe, and atomic WAL writes in SQLite.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Protocol, Tuple, Union, runtime_checkable


@runtime_checkable
class PluginStoreProtocol(Protocol):
    """Minimal key-value persistence contract for features and UI plugins."""

    def get(self, key: str, default: Any = None) -> Any: ...
    def set(self, key: str, value: Any) -> None: ...
    def delete(self, key: str) -> bool: ...
    def list_prefix(self, prefix: str = "") -> List[Tuple[str, Any]]: ...
    def clear(self, prefix: str = "") -> int: ...


class InMemoryPluginStore:
    """Zero-I/O in-memory ``PluginStoreProtocol`` (default for ephemeral apps/tests)."""

    def __init__(self) -> None:
        self._data: Dict[str, Any] = {}
        self._lock = threading.RLock()

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = value

    def delete(self, key: str) -> bool:
        with self._lock:
            if key not in self._data:
                return False
            del self._data[key]
            return True

    def list_prefix(self, prefix: str = "") -> List[Tuple[str, Any]]:
        with self._lock:
            return sorted(
                ((k, v) for k, v in self._data.items() if not prefix or k.startswith(prefix)),
                key=lambda kv: kv[0],
            )

    def clear(self, prefix: str = "") -> int:
        with self._lock:
            if not prefix:
                n = len(self._data)
                self._data.clear()
                return n
            keys = [k for k in self._data if k.startswith(prefix)]
            for k in keys:
                del self._data[k]
            return len(keys)


class SQLitePluginStore:
    """Stdlib SQLite-backed ``PluginStoreProtocol`` with WAL durability."""

    def __init__(self, path: Union[str, Path], *, namespace: str = "default") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._ns = (namespace or "default").strip() or "default"
        self._lock = threading.RLock()
        # One connection per store, serialized by ``_lock`` (a fresh connection per
        # call leaked file handles: ``with conn`` commits but never closes).
        self._conn = sqlite3.connect(str(self._path), timeout=10.0, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS aiui_kv (
                    namespace TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (namespace, key)
                )
                """
            )

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM aiui_kv WHERE namespace = ? AND key = ?",
                (self._ns, key),
            ).fetchone()
            if row is None:
                return default
            return json.loads(row[0])

    def set(self, key: str, value: Any) -> None:
        encoded = json.dumps(value, separators=(",", ":"))
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO aiui_kv (namespace, key, value_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(namespace, key)
                DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (self._ns, key, encoded, now),
            )

    def delete(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM aiui_kv WHERE namespace = ? AND key = ?",
                (self._ns, key),
            )
            return cur.rowcount > 0

    def list_prefix(self, prefix: str = "") -> List[Tuple[str, Any]]:
        with self._lock, self._connect() as conn:
            if prefix:
                rows = conn.execute(
                    "SELECT key, value_json FROM aiui_kv WHERE namespace = ? AND key LIKE ? ESCAPE '\\' ORDER BY key",
                    (self._ns, prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT key, value_json FROM aiui_kv WHERE namespace = ? ORDER BY key",
                    (self._ns,),
                ).fetchall()
            return [(k, json.loads(v)) for k, v in rows]

    def clear(self, prefix: str = "") -> int:
        with self._lock, self._connect() as conn:
            if prefix:
                cur = conn.execute(
                    "DELETE FROM aiui_kv WHERE namespace = ? AND key LIKE ? ESCAPE '\\'",
                    (self._ns, prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"),
                )
            else:
                cur = conn.execute("DELETE FROM aiui_kv WHERE namespace = ?", (self._ns,))
            return cur.rowcount


__all__ = [
    "InMemoryPluginStore",
    "PluginStoreProtocol",
    "SQLitePluginStore",
]
