"""Protocol-driven durable Key-Value store for PraisonAIUI features & plugins.

Mirrors the thin-protocol + stdlib-SQLite pattern used across ``praisonaiagents``
(``runs/protocols.py``, ``background/sqlite_store.py``): zero external deps,
swappable for Redis/Postgres, thread-safe, and atomic WAL writes in SQLite.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple, Union, runtime_checkable

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def _extract_search_text(value: Any, max_chars: int = 8000) -> str:
    """Flatten JSON-like values into a bounded, searchable plain-text string."""
    parts: List[str] = []
    total = 0

    def _walk(obj: Any) -> None:
        nonlocal total
        if total >= max_chars or obj is None or isinstance(obj, bool):
            return
        if isinstance(obj, (str, int, float)):
            s = str(obj).strip()
            if s:
                take = s[: max_chars - total]
                parts.append(take)
                total += len(take) + 1
        elif isinstance(obj, dict):
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, (list, tuple)):
            for item in obj:
                _walk(item)

    _walk(value)
    return " ".join(parts)


def _fts_query(raw: str) -> str:
    """Convert arbitrary user input into a safe FTS5 prefix-AND query."""
    tokens = _TOKEN_RE.findall(raw or "")
    if not tokens:
        return ""
    return " ".join(f'"{tok}"*' for tok in tokens[:12])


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
        self._search_text: Dict[str, str] = {}
        self._lock = threading.RLock()

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def set(self, key: str, value: Any, *, search_text: Optional[str] = None) -> None:
        with self._lock:
            self._data[key] = value
            self._search_text[key] = (search_text if search_text is not None else _extract_search_text(value)).lower()

    def delete(self, key: str) -> bool:
        with self._lock:
            self._search_text.pop(key, None)
            return self._data.pop(key, None) is not None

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
                self._search_text.clear()
                return n
            keys = [k for k in self._data if k.startswith(prefix)]
            for k in keys:
                del self._data[k]
                self._search_text.pop(k, None)
            return len(keys)

    def search(self, query: str, *, prefix: str = "", limit: int = 20) -> List[Tuple[str, Any]]:
        raw = (query or "").strip()
        cap = max(1, int(limit))
        if not raw:
            return self.list_prefix(prefix)[:cap]
        tokens = [t.lower() for t in _TOKEN_RE.findall(raw)]
        with self._lock:
            hits: List[Tuple[str, Any]] = []
            needle = raw.lower()
            for k, v in self._data.items():
                if prefix and not k.startswith(prefix):
                    continue
                body = self._search_text.get(k, "")
                k_low = k.lower()
                if tokens:
                    if all(t in body or t in k_low for t in tokens):
                        hits.append((k, v))
                elif needle in body or needle in k_low:
                    hits.append((k, v))
            return hits[:cap]


class SQLitePluginStore:
    """Stdlib SQLite-backed ``PluginStoreProtocol`` with WAL durability and FTS5 search."""

    def __init__(self, path: Union[str, Path], *, namespace: str = "default") -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._ns = (namespace or "default").strip() or "default"
        self._lock = threading.RLock()
        self._fts_enabled = False
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._path), timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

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
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS aiui_kv_fts
                    USING fts5(namespace UNINDEXED, key UNINDEXED, body)
                    """
                )
                self._fts_enabled = True
                # Backfill any pre-existing aiui_kv rows from older DBs created before FTS5.
                missing = conn.execute(
                    """
                    SELECT kv.key, kv.value_json
                    FROM aiui_kv kv
                    WHERE kv.namespace = ?
                      AND NOT EXISTS (
                          SELECT 1 FROM aiui_kv_fts f
                          WHERE f.namespace = kv.namespace AND f.key = kv.key
                      )
                    """,
                    (self._ns,),
                ).fetchall()
                for k, v_json in missing:
                    try:
                        parsed = json.loads(v_json)
                    except ValueError:
                        parsed = v_json
                    conn.execute(
                        "INSERT INTO aiui_kv_fts (namespace, key, body) VALUES (?, ?, ?)",
                        (self._ns, k, f"{k} {_extract_search_text(parsed)}"),
                    )
            except sqlite3.OperationalError:
                self._fts_enabled = False

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value_json FROM aiui_kv WHERE namespace = ? AND key = ?",
                (self._ns, key),
            ).fetchone()
            if row is None:
                return default
            return json.loads(row[0])

    def set(self, key: str, value: Any, *, search_text: Optional[str] = None) -> None:
        encoded = json.dumps(value, separators=(",", ":"))
        body = search_text if search_text is not None else _extract_search_text(value)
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
            if self._fts_enabled:
                conn.execute("DELETE FROM aiui_kv_fts WHERE namespace = ? AND key = ?", (self._ns, key))
                conn.execute(
                    "INSERT INTO aiui_kv_fts (namespace, key, body) VALUES (?, ?, ?)",
                    (self._ns, key, f"{key} {body}"),
                )

    def delete(self, key: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM aiui_kv WHERE namespace = ? AND key = ?",
                (self._ns, key),
            )
            if self._fts_enabled:
                conn.execute("DELETE FROM aiui_kv_fts WHERE namespace = ? AND key = ?", (self._ns, key))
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
                like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                cur = conn.execute(
                    "DELETE FROM aiui_kv WHERE namespace = ? AND key LIKE ? ESCAPE '\\'",
                    (self._ns, like),
                )
                if self._fts_enabled:
                    conn.execute(
                        "DELETE FROM aiui_kv_fts WHERE namespace = ? AND key LIKE ? ESCAPE '\\'",
                        (self._ns, like),
                    )
            else:
                cur = conn.execute("DELETE FROM aiui_kv WHERE namespace = ?", (self._ns,))
                if self._fts_enabled:
                    conn.execute("DELETE FROM aiui_kv_fts WHERE namespace = ?", (self._ns,))
            return cur.rowcount

    def search(self, query: str, *, prefix: str = "", limit: int = 20) -> List[Tuple[str, Any]]:
        """Full-text search records in this namespace using SQLite FTS5 (BM25 ranked)."""
        raw = (query or "").strip()
        cap = max(1, min(int(limit), 200))
        if not raw:
            return self.list_prefix(prefix)[:cap]
        fts_q = _fts_query(raw)
        if not fts_q:
            # Non-empty punctuation-only query: literal substring match instead of returning all rows.
            needle = raw.lower()
            out: List[Tuple[str, Any]] = []
            for k, val in self.list_prefix(prefix):
                hay = f"{k} {_extract_search_text(val)}".lower()
                if needle in hay:
                    out.append((k, val))
                    if len(out) >= cap:
                        break
            return out
        with self._lock, self._connect() as conn:
            if self._fts_enabled:
                if prefix:
                    like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                    rows = conn.execute(
                        """
                        SELECT kv.key, kv.value_json
                        FROM aiui_kv_fts f
                        JOIN aiui_kv kv ON kv.namespace = f.namespace AND kv.key = f.key
                        WHERE f.namespace = ? AND f.key LIKE ? ESCAPE '\\' AND f.body MATCH ?
                        ORDER BY bm25(aiui_kv_fts), kv.updated_at DESC
                        LIMIT ?
                        """,
                        (self._ns, like, fts_q, cap),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT kv.key, kv.value_json
                        FROM aiui_kv_fts f
                        JOIN aiui_kv kv ON kv.namespace = f.namespace AND kv.key = f.key
                        WHERE f.namespace = ? AND f.body MATCH ?
                        ORDER BY bm25(aiui_kv_fts), kv.updated_at DESC
                        LIMIT ?
                        """,
                        (self._ns, fts_q, cap),
                    ).fetchall()
                return [(k, json.loads(v)) for k, v in rows]

            # Fallback for SQLite builds compiled without FTS5.
            tokens = [t.lower() for t in _TOKEN_RE.findall(query or "")]
            out: List[Tuple[str, Any]] = []
            for k, val in self.list_prefix(prefix):
                hay = f"{k} {_extract_search_text(val)}".lower()
                if all(t in hay for t in tokens):
                    out.append((k, val))
                    if len(out) >= cap:
                        break
            return out


__all__ = [
    "InMemoryPluginStore",
    "PluginStoreProtocol",
    "SQLitePluginStore",
]
