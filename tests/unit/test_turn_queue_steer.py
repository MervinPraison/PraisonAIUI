"""Tests for protocol-driven TurnQueue & live Steer (REST, CLI, MCP, auth)."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from praisonaiui.mcp_server import handle_jsonrpc
from praisonaiui.server import create_app
from praisonaiui.turn_queue import (
    InMemoryTurnQueue,
    TurnQueueProtocol,
    get_turn_queue,
    set_turn_queue,
)


@pytest.fixture()
def fresh_queue():
    prev = get_turn_queue()
    q = InMemoryTurnQueue()
    set_turn_queue(q)
    try:
        yield q
    finally:
        set_turn_queue(prev)


def test_turn_queue_protocol_enqueue_steer_remove_promote(fresh_queue):
    assert isinstance(fresh_queue, TurnQueueProtocol)
    received: list[tuple[str, str]] = []
    fresh_queue.register_steer_hook("s1", lambda text, sender: received.append((text, sender)))

    app = create_app()
    with TestClient(app) as client:
        # Enqueue two follow-up tasks.
        r1 = client.post("/api/sessions/s1/queue", json={"content": "Add unit tests", "sender": "user"})
        assert r1.status_code == 201
        id1 = r1.json()["item"]["id"]
        r2 = client.post("/api/sessions/s1/queue", json={"content": "Update README", "sender": "user"})
        assert r2.status_code == 201
        id2 = r2.json()["item"]["id"]

        # List queue returns FIFO order and busy_mode.
        lst = client.get("/api/sessions/s1/queue")
        assert lst.status_code == 200
        assert lst.json()["busy_mode"] == "queue"
        assert [i["id"] for i in lst.json()["queued"]] == [id1, id2]

        # Switch busy_mode dynamically to steer.
        sw = client.post("/api/sessions/s1/queue", json={"busy_mode": "steer"})
        assert sw.status_code == 200
        assert sw.json()["busy_mode"] == "steer"

        # Promote item 1 directly to live steer hook.
        prom = client.post(f"/api/sessions/s1/queue/{id1}/promote")
        assert prom.status_code == 200
        assert prom.json()["steered"]["injected_live"] is True
        assert prom.json()["queued_count"] == 1
        assert received == [("Add unit tests", "user")]

        # Direct live steer endpoint injects immediately.
        st = client.post("/api/sessions/s1/steer", json={"instruction": "Prefer pytest fixtures", "sender": "codex"})
        assert st.status_code == 200
        assert st.json()["entry"]["injected_live"] is True
        assert received[-1] == ("Prefer pytest fixtures", "codex")

        # Delete remaining queued item.
        rm = client.delete(f"/api/sessions/s1/queue/{id2}")
        assert rm.status_code == 200
        assert rm.json()["queued_count"] == 0


def test_turn_queue_routes_require_auth_when_enforced(fresh_queue, monkeypatch):
    monkeypatch.setenv("AUTH_ENFORCE", "true")
    monkeypatch.setenv("AIUI_AUTH_SECRET", "test-secret-turn-queue-12345")
    app = create_app()
    client = TestClient(app)

    assert client.get("/api/sessions/s1/queue").status_code == 401
    assert client.post("/api/sessions/s1/queue", json={"content": "hi"}).status_code == 401
    assert client.post("/api/sessions/s1/steer", json={"instruction": "hi"}).status_code == 401


def test_turn_queue_mcp_and_cli_parity(fresh_queue, monkeypatch):
    app = create_app()
    client = TestClient(app)

    def _requester(_server, path, *, method="GET", payload=None, token=None, timeout=120.0):
        resp = client.request(method, path, json=payload)
        assert resp.status_code < 400, resp.text
        return resp.json()

    tools = {t["name"] for t in handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]}
    assert {"aiui_steer_session", "aiui_queue_message", "aiui_list_queue"} <= tools

    q_resp = handle_jsonrpc(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "aiui_queue_message", "arguments": {"session_id": "s2", "content": "Next task"}}},
        requester=_requester,
    )
    assert q_resp["result"]["structuredContent"]["queued_count"] == 1

    from praisonaiui import cli as cli_mod

    monkeypatch.setattr(cli_mod, "_session_http", _requester)
    runner = CliRunner()
    res = runner.invoke(cli_mod.app, ["sessions", "queue", "s2", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["queued_count"] == 1
