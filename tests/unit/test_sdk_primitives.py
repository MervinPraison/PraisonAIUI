"""Unit tests for core SDK primitives: EventBusProtocol, PluginStoreProtocol, security, and shell isolation."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from praisonaiui.event_bus import (
    EventBusProtocol,
    InMemoryEventBus,
    ws_event_route,
    ws_global_route,
)
from praisonaiui.plugin_store import (
    InMemoryPluginStore,
    PluginStoreProtocol,
    SQLitePluginStore,
)
from praisonaiui.security import (
    SecurityError,
    enforce_bind_security,
    is_loopback_host,
    resolve_within_root,
)
from praisonaiui.shell_app import create_shell_app


def test_event_bus_protocol_replay_and_ws_stream():
    bus = InMemoryEventBus(max_history=10, topic_key="run_id")
    assert isinstance(bus, EventBusProtocol)

    seen_sinks: list[dict] = []
    rm_sink = bus.add_sink(seen_sinks.append)
    e1 = bus.publish("r1", "step.one", {"n": 1})
    e2 = bus.publish("r1", "step.two", {"n": 2})
    assert e2["seq"] > e1["seq"]
    assert len(seen_sinks) == 2
    rm_sink()

    app = Starlette(
        routes=[
            ws_event_route(bus, "/ws/runs/{run_id}", topic_param="run_id"),
            ws_global_route(bus, "/ws/events"),
        ]
    )
    with TestClient(app) as client:
        # Replay strictly after e1["seq"] receives only e2, then live e3.
        with client.websocket_connect(f"/ws/runs/r1?after_seq={e1['seq']}") as ws:
            got2 = ws.receive_json()
            assert got2["seq"] == e2["seq"]
            assert got2["type"] == "step.two"
            e3 = bus.publish("r1", "step.three", {"n": 3})
            got3 = ws.receive_json()
            assert got3["seq"] == e3["seq"]
            assert got3["payload"]["n"] == 3

        with client.websocket_connect("/ws/events") as gws:
            e4 = bus.publish("r2", "global.ping", {"ok": True})
            got4 = gws.receive_json()
            assert got4["seq"] == e4["seq"]
            assert got4["run_id"] == "r2"


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_plugin_store_protocol_memory_and_sqlite(tmp_path: Path, kind: str):
    db_path = tmp_path / "state" / "plugin.db"
    store: PluginStoreProtocol = (
        InMemoryPluginStore() if kind == "memory" else SQLitePluginStore(db_path, namespace="demo")
    )
    assert isinstance(store, PluginStoreProtocol)

    assert store.get("missing", "fallback") == "fallback"
    store.set("runs/1", {"status": "running", "n": 1})
    store.set("runs/2", {"status": "completed", "n": 2})
    store.set("other/x", {"k": "v"})

    assert store.get("runs/1") == {"status": "running", "n": 1}
    assert [k for k, _ in store.list_prefix("runs/")] == ["runs/1", "runs/2"]
    assert store.delete("runs/1") is True
    assert store.delete("runs/1") is False

    # SQLite survives a fresh handle reopen.
    if kind == "sqlite":
        reopened = SQLitePluginStore(db_path, namespace="demo")
        assert reopened.get("runs/2") == {"status": "completed", "n": 2}
        assert reopened.get("runs/1") is None

    assert store.clear("runs/") == 1
    assert store.list_prefix("runs/") == []
    assert store.get("other/x") == {"k": "v"}


def test_security_helpers_containment_and_bind(tmp_path: Path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    ok = resolve_within_root(root, "sub/file.txt")
    assert str(ok).startswith(str(root.resolve()))

    with pytest.raises(SecurityError):
        resolve_within_root(root, "../outside.txt")

    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")
    link = root / "escape"
    link.symlink_to(outside)
    with pytest.raises(SecurityError):
        resolve_within_root(root, "escape")

    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("0.0.0.0") is False

    for var in ("AIUI_URL_TOKEN", "GATEWAY_AUTH_TOKEN", "AIUI_AUTH_SECRET"):
        monkeypatch.delenv(var, raising=False)
    enforce_bind_security("127.0.0.1")
    with pytest.raises(SecurityError):
        enforce_bind_security("0.0.0.0")
    enforce_bind_security("0.0.0.0", require_auth=True)
    enforce_bind_security("0.0.0.0", auth_token="secret-tok")


def test_create_shell_app_autoload_plugins_false_leaves_env_clean(monkeypatch):
    from praisonaiui import server as srv

    monkeypatch.delenv("AIUI_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    prev_pages = srv._enabled_pages

    class _MiniPlugin:
        name = "mini"
        version = "0.1.0"
        sdk = 1

        def pages(self):
            return [{"id": "mini", "title": "Mini", "kind": "blocks"}]

    try:
        app = create_shell_app(plugins=[_MiniPlugin()], autoload_plugins=False)
        assert "AIUI_DISABLE_PLUGIN_AUTOLOAD" not in os.environ
        with TestClient(app) as client:
            manifest = client.get("/api/shell/manifest").json()
            ids = {p["id"] for p in manifest.get("pages", [])}
            assert "mini" in ids
    finally:
        srv.reset_state()
