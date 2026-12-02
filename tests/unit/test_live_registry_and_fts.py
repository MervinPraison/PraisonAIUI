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


def test_in_memory_plugin_store_search_parity():
    store = InMemoryPluginStore()
    store.set("run:a", {"title": "Refactor WebSocket cursor"})
    store.set("run:b", {"title": "Update README"})
    assert [k for k, _ in store.search("websocket cursor")] == ["run:a"]
    assert store.delete("run:a") is True
    assert store.search("websocket") == []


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


def test_sqlite_plugin_store_backfills_fts_for_pre_upgrade_rows(tmp_path: Path):
    import sqlite3

    db = tmp_path / "old.sqlite"
    store = SQLitePluginStore(db, namespace="code")
    store.set("run:1", {"title": "Legacy OAuth run"})
    # Simulate a store written before the FTS table existed.
    with sqlite3.connect(str(db)) as conn:
        conn.execute("DROP TABLE aiui_kv_fts")
    reopened = SQLitePluginStore(db, namespace="code")
    assert [k for k, _ in reopened.search("oauth")] == ["run:1"]


def test_discover_prunes_malformed_manifests(tmp_path: Path):
    live_dir = tmp_path / "live"
    live_dir.mkdir()
    bad_pid = live_dir / "1.json"
    bad_pid.write_text('{"pid": "not-a-pid"}', encoding="utf-8")
    not_dict = live_dir / "2.json"
    not_dict.write_text("[1, 2]", encoding="utf-8")
    assert discover_live_sessions(live_dir=live_dir) == []
    assert not bad_pid.exists() and not not_dict.exists()
