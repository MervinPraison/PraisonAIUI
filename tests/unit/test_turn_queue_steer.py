"""Tests for protocol-driven TurnQueue & live Steer (REST, CLI, MCP, auth)."""

from __future__ import annotations

import json
import time

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from praisonaiui import server
from praisonaiui.datastore import MemoryDataStore
from praisonaiui.features import sessions_ext
from praisonaiui.mcp_server import handle_jsonrpc
from praisonaiui.provider import BaseProvider, RunEvent, RunEventType
from praisonaiui.server import create_app
from praisonaiui.turn_queue import (
    InMemoryTurnQueue,
    TurnQueueProtocol,
    get_turn_queue,
    set_turn_queue,
)


class _RecordingProvider(BaseProvider):
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def run(self, message, *, session_id=None, agent_name=None, **kwargs):
        self.prompts.append(message)
        yield RunEvent(type=RunEventType.RUN_COMPLETED, content=f"done: {message}")


@pytest.fixture()
def fresh_queue(monkeypatch, tmp_path):
    monkeypatch.setenv("AIUI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUTH_ENFORCE", raising=False)
    monkeypatch.delenv("AIUI_REQUIRE_TOKEN", raising=False)
    server.reset_state()
    server.set_datastore(MemoryDataStore())
    server.set_provider(_RecordingProvider())
    prev = get_turn_queue()
    q = InMemoryTurnQueue()
    set_turn_queue(q)
    try:
        yield q
    finally:
        set_turn_queue(prev)
        sessions_ext._busy_sessions.clear()
        server.reset_state()


def _session(client: TestClient, sid: str) -> None:
    r = client.post(f"/api/sessions/{sid}/messages", json={"content": "x", "run": False, "create_if_missing": True})
    assert r.status_code == 200


def test_turn_queue_protocol_enqueue_steer_remove_promote(fresh_queue):
    assert isinstance(fresh_queue, TurnQueueProtocol)
    received: list[tuple[str, str]] = []
    fresh_queue.register_steer_hook("s1", lambda text, sender: received.append((text, sender)))

    app = create_app()
    with TestClient(app) as client:
        _session(client, "s1")
        sessions_ext._busy_sessions.add("s1")  # a turn is running: items wait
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
    _session(client, "s2")
    sessions_ext._busy_sessions.add("s2")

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


def test_busy_session_messages_follow_busy_mode_and_drain(fresh_queue):
    provider = server.get_provider()
    with TestClient(create_app()) as client:
        _session(client, "s3")
        assert client.post("/api/sessions/missing/steer", json={"instruction": "x"}).status_code == 404

        sessions_ext._busy_sessions.add("s3")
        r = client.post("/api/sessions/s3/messages", json={"content": "follow-up"})
        assert r.status_code == 202 and r.json()["status"] == "queued"

        client.post("/api/sessions/s3/queue", json={"busy_mode": "steer"})
        r = client.post("/api/sessions/s3/messages", json={"content": "use pytest"})
        assert r.status_code == 202 and r.json()["status"] == "steered"
        assert r.json()["entry"]["injected_live"] is False

        # The turn ends: the next turn carries the pending steer, then the queue drains.
        sessions_ext._busy_sessions.discard("s3")
        client.post("/api/sessions/s3/queue", json={"busy_mode": "queue"})
        r = client.post("/api/sessions/s3/messages", json={"content": "now"})
        assert r.status_code == 200
        assert provider.prompts[0] == "[Steering] use pytest\n\nnow"
        for _ in range(100):  # the drain runs as a background task
            msgs = [m["content"] for m in client.get("/api/sessions/s3/messages").json()["messages"]]
            if "done: follow-up" in msgs:
                break
            time.sleep(0.02)
        assert "follow-up" in msgs and "done: follow-up" in msgs
        assert client.get("/api/sessions/s3/queue").json()["queued_count"] == 0
