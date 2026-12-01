"""Tests for background-by-default subagents, follow-up messaging, CLI & MCP parity."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from starlette.testclient import TestClient
from typer.testing import CliRunner

from praisonaiui.features import subagents as subagents_mod
from praisonaiui.features.subagents import SubagentManager
from praisonaiui.mcp_server import handle_jsonrpc
from praisonaiui.provider import BaseProvider, RunEvent, RunEventType
from praisonaiui.server import create_app, get_provider, set_provider


class _EchoProvider(BaseProvider):
    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls: list[tuple[str, str, str | None]] = []

    async def run(self, message, *, session_id, agent_name=None, **kwargs):
        self.calls.append((message, session_id, agent_name))
        if self.delay:
            await asyncio.sleep(self.delay)
        reply = f"[{agent_name or 'subagent'}] done: {message}"
        yield RunEvent(type=RunEventType.RUN_CONTENT, token=reply)
        yield RunEvent(type=RunEventType.RUN_COMPLETED, content=reply)


@pytest.fixture()
def fresh_subagent_env():
    prev_mgr = subagents_mod._subagent_manager
    prev_provider = get_provider()
    mgr = SubagentManager()
    subagents_mod._subagent_manager = mgr
    try:
        yield mgr
    finally:
        subagents_mod._subagent_manager = prev_mgr
        set_provider(prev_provider)


def test_subagent_defaults_to_background_and_completes(fresh_subagent_env):
    provider = _EchoProvider(delay=0.08)
    set_provider(provider)
    app = create_app()
    with TestClient(app) as client:
        res = client.post(
            "/api/subagents",
            json={"task": "Audit auth routes", "session_id": "s-bg", "agent_name": "auditor"},
        )
        assert res.status_code == 202
        sub = res.json()["subagent"]
        assert sub["mode"] == "background"
        assert sub["background"] is True
        assert sub["status"] == "running"
        sub_id = sub["id"]

        # Immediately visible in summary while running.
        lst = client.get("/api/subagents?session_id=s-bg")
        assert lst.status_code == 200
        assert lst.json()["default_mode"] == "background"
        assert lst.json()["summary"]["total"] == 1

        # Poll until completed.
        deadline = time.time() + 3.0
        final = None
        while time.time() < deadline:
            g = client.get(f"/api/subagents/item/{sub_id}")
            assert g.status_code == 200
            final = g.json()["subagent"]
            if final["status"] == "completed":
                break
            time.sleep(0.03)
        assert final is not None
        assert final["status"] == "completed"
        assert "[auditor] done: Audit auth routes" in final["output"]
        assert len(final["messages"]) == 2


def test_subagent_foreground_mode_blocks_and_returns_result(fresh_subagent_env):
    provider = _EchoProvider(delay=0.01)
    set_provider(provider)
    app = create_app()
    client = TestClient(app)

    res = client.post(
        "/api/subagents",
        json={
            "task": "Summarize README",
            "session_id": "s-fg",
            "agent_name": "reader",
            "mode": "foreground",
        },
    )
    assert res.status_code == 200
    sub = res.json()["subagent"]
    assert sub["mode"] == "foreground"
    assert sub["background"] is False
    assert sub["status"] == "completed"
    assert "[reader] done: Summarize README" in sub["output"]


def test_subagent_send_followup_message_and_note(fresh_subagent_env):
    provider = _EchoProvider(delay=0.0)
    set_provider(provider)
    app = create_app()
    client = TestClient(app)

    spawn = client.post(
        "/api/subagents",
        json={"task": "Initial scan", "session_id": "s-msg", "background": False},
    )
    sub_id = spawn.json()["subagent"]["id"]

    # Direct follow-up message (foreground so reply is immediate).
    msg = client.post(
        f"/api/subagents/item/{sub_id}/messages",
        json={"content": "Now check tests", "sender": "claude-code", "background": False},
    )
    assert msg.status_code == 200
    sub = msg.json()["subagent"]
    assert sub["status"] == "completed"
    assert "Now check tests" in sub["output"]
    assert len(sub["messages"]) == 4

    # Note-only post (run=False) appends message without running provider.
    note = client.post(
        f"/api/subagents/item/{sub_id}/messages",
        json={"content": "FYI priority=high", "sender": "codex", "run": False},
    )
    assert note.status_code == 200
    assert len(note.json()["subagent"]["messages"]) == 5


def test_subagent_cancel_running_task(fresh_subagent_env):
    provider = _EchoProvider(delay=1.5)
    set_provider(provider)
    app = create_app()
    with TestClient(app) as client:
        spawn = client.post(
            "/api/subagents",
            json={"task": "Long task", "session_id": "s-cancel", "background": True},
        )
        sub_id = spawn.json()["subagent"]["id"]

        cancelled = client.post(f"/api/subagents/item/{sub_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["subagent"]["status"] == "cancelled"


def test_subagent_routes_require_auth_when_enforced(fresh_subagent_env, monkeypatch):
    monkeypatch.setenv("AUTH_ENFORCE", "true")
    monkeypatch.setenv("AIUI_AUTH_SECRET", "test-secret-for-subagents-auth-12345")
    app = create_app()
    client = TestClient(app)

    assert client.get("/api/subagents").status_code == 401
    assert client.post("/api/subagents", json={"task": "Blocked"}).status_code == 401


def test_subagents_mcp_and_cli_parity(fresh_subagent_env, monkeypatch):
    provider = _EchoProvider(delay=0.0)
    set_provider(provider)
    app = create_app()
    client = TestClient(app)

    def _requester(_server, path, *, method="GET", payload=None, token=None, timeout=120.0):
        resp = client.request(method, path, json=payload)
        assert resp.status_code < 400, resp.text
        return resp.json()

    tools_resp = handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in tools_resp["result"]["tools"]}
    assert {
        "aiui_list_subagents",
        "aiui_spawn_subagent",
        "aiui_get_subagent",
        "aiui_send_subagent_message",
        "aiui_cancel_subagent",
    } <= names

    spawn_resp = handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "aiui_spawn_subagent",
                "arguments": {"task": "Check API", "agent_name": "checker", "background": False},
            },
        },
        requester=_requester,
    )
    sub_id = spawn_resp["result"]["structuredContent"]["subagent"]["id"]

    from praisonaiui import cli as cli_mod

    monkeypatch.setattr(cli_mod, "_session_http", _requester)
    runner = CliRunner()
    out = runner.invoke(cli_mod.app, ["subagents", "list", "--json"])
    assert out.exit_code == 0, out.output
    data = json.loads(out.output)
    assert any(s["id"] == sub_id for s in data["subagents"])


def test_cancel_stops_queued_followup_turns():
    async def _slow(rec, prompt):
        await asyncio.sleep(5)
        return "late"

    async def _go():
        mgr = SubagentManager()
        sub = await mgr.spawn("first", runner=_slow)
        await mgr.send_message(sub["id"], "second", runner=_slow)
        assert len(mgr._tasks[sub["id"]]) == 2
        tasks = list(mgr._tasks[sub["id"]])
        assert mgr.cancel(sub["id"])["status"] == "cancelled"
        await asyncio.gather(*tasks, return_exceptions=True)
        assert all(t.cancelled() for t in tasks)
        assert mgr.get(sub["id"])["status"] == "cancelled"
        assert sub["id"] not in mgr._tasks

    asyncio.run(_go())


def test_handoff_hook_still_registers_spawns(monkeypatch):
    import sys
    import types

    hooks: dict = {}
    fake = types.ModuleType("praisonaiagents.hooks")
    fake.add_hook = lambda name, fn: hooks.__setitem__(name, fn)
    monkeypatch.setitem(sys.modules, "praisonaiagents", types.ModuleType("praisonaiagents"))
    monkeypatch.setitem(sys.modules, "praisonaiagents.hooks", fake)
    monkeypatch.setattr(subagents_mod, "_handoff_subscription_attempted", False)
    mgr = SubagentManager()
    subagents_mod._subscribe_sdk_handoff_hooks(mgr)
    assert {"handoff", "subagent_stop"} <= set(hooks)
    hooks["handoff"]({"from_agent": "lead", "to_agent": "writer", "session_id": "h1"})
    assert mgr.get_tree("h1")["roots"][0]["name"] == "lead"
