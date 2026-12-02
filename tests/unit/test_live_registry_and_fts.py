"""Unit tests for SQLitePluginStore FTS5 search and LiveSessionRegistry."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from praisonaiui.live_registry import LiveSessionRegistry, discover_live_sessions
from praisonaiui.plugin_store import InMemoryPluginStore, SQLitePluginStore


def test_sqlite_plugin_store_fts5_search_and_sync(tmp_path: Path):
    db = tmp_path / "store.sqlite"
    store = SQLitePluginStore(db, namespace="code")
    store.set("run:1", {"title": "Fix OAuth redirect bug", "workspace": "praisonaiui"})
    store.set("run:2", {"title": "Add dark mode toggle", "workspace": "aiui-code"})
    store.set("note:1", {"title": "OAuth architecture notes"}, search_text="OAuth PKCE token refresh")

    hits = store.search("oauth")
    keys = [k for k, _ in hits]
    assert "run:1" in keys
    assert "note:1" in keys
    assert "run:2" not in keys

    # Prefix filter narrows results cleanly.
    run_hits = store.search("oauth", prefix="run:")
    assert [k for k, _ in run_hits] == ["run:1"]

    # Punctuation / quotes never break FTS5 parser.
    assert [k for k, _ in store.search('OAuth: "redirect" --bug!')] == ["run:1"]

    # Delete removes from FTS5 index too.
    assert store.delete("run:1") is True
    assert store.search("redirect") == []

    # Clear with prefix keeps other prefixes indexed.
    assert store.clear("run:") == 1
    assert [k for k, _ in store.search("PKCE")] == ["note:1"]

    # Punctuation-only queries must not return unrelated rows.
    assert store.search("???") == []
    assert store.search("()") == []


def test_sqlite_plugin_store_backfills_fts5_for_legacy_db(tmp_path: Path):
    import json
    import sqlite3

    db = tmp_path / "legacy.sqlite"
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            """
            CREATE TABLE aiui_kv (
                namespace TEXT NOT NULL,
                key TEXT NOT NULL,
                value_json TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (namespace, key)
            )
            """
        )
        conn.execute(
            "INSERT INTO aiui_kv VALUES (?, ?, ?, ?)",
            ("code", "run:legacy", json.dumps({"title": "Legacy migration record"}), 1.0),
        )

    store = SQLitePluginStore(db, namespace="code")
    assert [k for k, _ in store.search("migration")] == ["run:legacy"]


def test_in_memory_plugin_store_search_parity():
    store = InMemoryPluginStore()
    store.set("run:a", {"title": "Refactor WebSocket cursor"})
    store.set("run:b", {"title": "Update README"})
    assert [k for k, _ in store.search("websocket cursor")] == ["run:a"]
    assert store.search("???") == []
    assert store.delete("run:a") is True
    assert store.search("websocket") == []


def test_default_live_dir_ignores_server_praisonaiui_default(tmp_path: Path, monkeypatch):
    from praisonaiui.live_registry import get_default_live_dir

    monkeypatch.delenv("AIUI_DATA_DIR", raising=False)
    # server.py calls os.environ.setdefault("PRAISONAI_HOME", str(Path.home() / ".praisonaiui"))
    monkeypatch.setenv("PRAISONAI_HOME", str(Path.home() / ".praisonaiui"))
    assert get_default_live_dir() == Path.home() / ".praisonai" / "live"

    # Explicit custom PRAISONAI_HOME still works.
    monkeypatch.setenv("PRAISONAI_HOME", str(tmp_path / "custom"))
    assert get_default_live_dir() == tmp_path / "custom" / "live"

    # AIUI_DATA_DIR alone (CLI without server import) resolves the same dir as the server.
    monkeypatch.delenv("PRAISONAI_HOME")
    monkeypatch.setenv("AIUI_DATA_DIR", str(tmp_path / "data"))
    assert get_default_live_dir() == tmp_path / "data" / "live"


def test_live_session_registry_atomic_discovery_and_stale_pruning(tmp_path: Path):
    live_dir = tmp_path / "live"
    reg = LiveSessionRegistry(live_dir)
    rec = reg.register(
        kind="aiui-code",
        url="http://127.0.0.1:8766",
        mcp_url="http://127.0.0.1:8766/api/plugins/code/mcp",
        workspaces=["/tmp/repo-a"],
        status="idle",
    )
    assert rec.pid == os.getpid()
    manifest_file = live_dir / f"{os.getpid()}.json"
    assert manifest_file.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(manifest_file.stat().st_mode) == 0o600

    # Plant a stale dead-PID entry and confirm discover_live_sessions prunes it.
    stale_file = live_dir / "99999999.json"
    stale_file.write_text('{"pid": 99999999, "kind": "aiui-code", "url": "http://127.0.0.1:9999"}', encoding="utf-8")

    reg.update(status="running", active_runs=2)
    found = discover_live_sessions(kind="aiui-code", live_dir=live_dir)
    assert len(found) == 1
    assert found[0]["url"] == "http://127.0.0.1:8766"
    assert found[0]["active_runs"] == 2
    assert not stale_file.exists()

    assert discover_live_sessions(kind="other", live_dir=live_dir) == []
    reg.unregister()
    assert not manifest_file.exists()


def test_cli_resolve_session_server_auto_discovers_live_aiui(tmp_path: Path, monkeypatch):
    from praisonaiui.cli import _live_host, _resolve_session_server

    assert _live_host("0.0.0.0") == "127.0.0.1"
    assert _live_host("::") == "127.0.0.1"
    assert _live_host("::1") == "[::1]"
    assert _live_host("127.0.0.1") == "127.0.0.1"

    monkeypatch.setenv("PRAISONAI_HOME", str(tmp_path))
    monkeypatch.delenv("AIUI_SERVER_URL", raising=False)

    # No live server -> default
    assert _resolve_session_server("http://127.0.0.1:8000") == "http://127.0.0.1:8000"

    # Explicit custom URL always wins
    reg = LiveSessionRegistry(tmp_path / "live")
    reg.register(kind="aiui", url="http://127.0.0.1:8099")
    try:
        assert _resolve_session_server("http://127.0.0.1:9999") == "http://127.0.0.1:9999"
        # Default/omitted server auto-discovers live instance
        assert _resolve_session_server("http://127.0.0.1:8000") == "http://127.0.0.1:8099"
        assert _resolve_session_server("http://127.0.0.1:8000/") == "http://127.0.0.1:8099"
        assert _resolve_session_server(None) == "http://127.0.0.1:8099"
        # AIUI_SERVER_URL overrides live discovery when using default --server
        monkeypatch.setenv("AIUI_SERVER_URL", "http://127.0.0.1:8123")
        assert _resolve_session_server("http://127.0.0.1:8000") == "http://127.0.0.1:8123"
    finally:
        reg.unregister()
