"""Tests for direct cross-agent session messaging, CLI parity, and core MCP server."""

from __future__ import annotations

import json
from typing import Any, AsyncIterator, Dict, List

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from praisonaiui import mcp_server, server
from praisonaiui.cli import app as cli_app
from praisonaiui.datastore import MemoryDataStore
from praisonaiui.provider import BaseProvider, RunEvent, RunEventType


class _EchoTestProvider(BaseProvider):
    async def run(
        self,
        message: str,
        *,
        session_id: str | None = None,
        agent_name: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[RunEvent]:
        prefix = f"[{agent_name}] " if agent_name else ""
        reply = f"{prefix}Echo({session_id}): {message}"
        yield RunEvent(type=RunEventType.RUN_STARTED)
        yield RunEvent(type=RunEventType.RUN_CONTENT, token=reply)
        yield RunEvent(type=RunEventType.RUN_COMPLETED, content=reply)


@pytest.fixture()
def app_client(monkeypatch, tmp_path):
    monkeypatch.setenv("AIUI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUTH_ENFORCE", raising=False)
    monkeypatch.delenv("AIUI_REQUIRE_TOKEN", raising=False)
    server.reset_state()
    ds = MemoryDataStore()
    server.set_datastore(ds)
    server.set_provider(_EchoTestProvider())
    try:
        yield TestClient(server.create_app())
    finally:
        server.reset_state()


def test_direct_session_messaging_and_incremental_read(app_client: TestClient):
    created = app_client.post("/sessions").json()
    sid = created["session_id"]

    # Send a message with run=True -> invokes provider and persists both user + assistant turns
    r = app_client.post(
        f"/api/sessions/{sid}/messages",
        json={"content": "Review my PR", "sender": "claude-code", "agent": "reviewer"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "completed"
    assert body["reply"] == f"[reviewer] Echo({sid}): Review my PR"
    assert body["user_message"]["metadata"]["sender"] == "claude-code"

    # Post a note with run=False -> appends directly without invoking provider
    r2 = app_client.post(
        f"/api/sessions/{sid}/messages",
        json={"content": "External agent handoff note", "role": "system", "sender": "codex", "run": False},
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "posted"
    assert r2.json()["reply"] is None

    # Read full history and incremental ?after=2 slice
    full = app_client.get(f"/api/sessions/{sid}/messages").json()
    assert full["total"] == 3
    assert [m["role"] for m in full["messages"]] == ["user", "assistant", "system"]

    inc = app_client.get(f"/api/sessions/{sid}/messages?after=2").json()
    assert inc["count"] == 1
    assert inc["messages"][0]["content"] == "External agent handoff note"

    # Unknown session returns 404 unless create_if_missing=True
    assert app_client.post("/api/sessions/missing-id/messages", json={"content": "hi"}).status_code == 404
    auto = app_client.post(
        "/api/sessions/auto-created/messages",
        json={"content": "hello", "create_if_missing": True, "run": False},
    )
    assert auto.status_code == 200
    assert auto.json()["session_id"] == "auto-created"

    # Validation errors
    assert app_client.post(f"/api/sessions/{sid}/messages", json={"content": ""}).status_code == 400
    assert app_client.post(f"/api/sessions/{sid}/messages", json={"content": "hi", "role": "bad"}).status_code == 400


@pytest.mark.parametrize("mode", ["enforce", "require_auth", "token"])
def test_session_messages_routes_require_auth_in_every_mode(mode, monkeypatch, tmp_path):
    """R8: GET/POST /api/sessions/{id}/messages sit behind auth in every auth mode."""
    monkeypatch.setenv("AIUI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUTH_ENFORCE", raising=False)
    monkeypatch.delenv("AIUI_REQUIRE_TOKEN", raising=False)
    kwargs: Dict[str, Any] = {}
    if mode == "enforce":
        monkeypatch.setenv("AUTH_ENFORCE", "true")
    elif mode == "require_auth":
        kwargs["require_auth"] = True
    else:
        monkeypatch.setenv("GATEWAY_AUTH_TOKEN", "tok-secret")
        monkeypatch.setenv("AIUI_REQUIRE_TOKEN", "1")

    server.reset_state()
    server.set_datastore(MemoryDataStore())
    server.set_provider(_EchoTestProvider())
    try:
        client = TestClient(server.create_app(**kwargs), raise_server_exceptions=False)
        assert client.get("/api/sessions/s1/messages").status_code in (401, 403)
        assert client.post("/api/sessions/s1/messages", json={"content": "hi"}).status_code in (401, 403)
        if mode == "token":
            hdr = {"Authorization": "Bearer tok-secret"}
            res = client.post(
                "/api/sessions/s1/messages",
                json={"content": "hi", "create_if_missing": True},
                headers=hdr,
            )
            assert res.status_code == 200
            assert "Echo(s1): hi" in res.json()["reply"]
    finally:
        server.reset_state()


def test_core_mcp_server_jsonrpc_and_cli_parity(monkeypatch):
    calls: List[tuple] = []

    def fake_requester(srv: str, path: str, *, method: str = "GET", payload: Any = None, token: Any = None, **kw):
        calls.append((method, path, payload, token))
        if path.startswith("/api/sessions/s1/messages") and method == "POST":
            return {"session_id": "s1", "status": "completed", "reply": "Agent reply!"}
        if path.startswith("/api/sessions/s1/messages"):
            return {"session_id": "s1", "messages": [{"role": "user", "content": "hi"}], "total": 1}
        return {"sessions": [{"id": "s1", "message_count": 1}]}

    init = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init["result"]["serverInfo"]["name"] == "praisonaiui"

    listed = mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tool_names = {t["name"] for t in listed["result"]["tools"]}
    assert {"aiui_list_sessions", "aiui_get_messages", "aiui_send_message"}.issubset(tool_names)

    sent = mcp_server.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "aiui_send_message",
                "arguments": {"session_id": "s1", "content": "check status", "sender": "claude"},
            },
        },
        requester=fake_requester,
        token="secret-1",
    )
    assert sent["result"]["isError"] is False
    assert sent["result"]["structuredContent"]["reply"] == "Agent reply!"
    assert calls[-1] == ("POST", "/api/sessions/s1/messages", {"content": "check status", "sender": "claude"}, "secret-1")

    # CLI parity via CliRunner
    monkeypatch.setattr(mcp_server, "http_json", fake_requester)
    runner = CliRunner()
    res_send = runner.invoke(cli_app, ["sessions", "send", "s1", "hello from cli", "--sender", "codex", "--json"])
    assert res_send.exit_code == 0, res_send.output
    assert json.loads(res_send.output)["reply"] == "Agent reply!"

    res_cfg = runner.invoke(cli_app, ["mcp", "config", "--server", "http://127.0.0.1:8766"])
    assert res_cfg.exit_code == 0
    assert json.loads(res_cfg.output)["mcpServers"]["praisonaiui"]["command"] == "aiui"
