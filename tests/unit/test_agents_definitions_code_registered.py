"""GET /api/agents/definitions lists register_agent() agents (#735)."""

import asyncio
import json

from praisonaiui import server
from praisonaiui.features import agents


class _Req:
    query_params: dict = {}


class _Agent:
    llm = "gpt-4o"
    instructions = "Be helpful."


def _list(monkeypatch, crud):
    monkeypatch.setattr(agents, "list_agents_definitions", lambda: list(crud))
    res = asyncio.run(agents.AgentsCrudFeature()._list(_Req()))
    return json.loads(res.body)["agents"]


def test_register_agent_appears_as_read_only_row(monkeypatch):
    monkeypatch.setattr(server, "_agents", {})
    server.register_agent("assistant", _Agent())

    rows = _list(monkeypatch, [])

    row = next(a for a in rows if a["id"] == "assistant")
    assert row["source"] == "gateway"  # rendered read-only by the Agents page
    assert row["model"] == "gpt-4o"
    assert row["instructions"] == "Be helpful."


def test_crud_definition_wins_over_code_agent_with_same_id(monkeypatch):
    monkeypatch.setattr(server, "_agents", {})
    server.register_agent("assistant", _Agent())
    crud = [{"id": "assistant", "name": "Stored", "status": "active", "created_at": 1}]

    rows = [a for a in _list(monkeypatch, crud) if a["id"] == "assistant"]

    assert len(rows) == 1 and rows[0]["name"] == "Stored"


class _LLMObj:
    model = "claude-3-5-sonnet-20241022"


class _ToolObj:
    name = "send_a2ui_messages"


class _RichAgent:
    llm = _LLMObj()
    instructions = "Build UIs."
    role = "UI builder"
    tools = [_ToolObj(), lambda: None, "search"]


def test_get_falls_back_to_registered_agent(monkeypatch):
    monkeypatch.setattr(server, "_agents", {})
    server.register_agent("helper", object())

    reg = agents.SimpleAgentRegistry()
    entry = reg.get("helper")

    assert entry is not None and entry["source"] == "gateway"
    assert reg.get("missing") is None
    # Code-registered agents remain read-only for update/delete
    assert reg.update("helper", {"name": "Changed"}) is None
    assert reg.delete("helper") is False


def test_code_agent_extracts_llm_model_role_and_tools(monkeypatch):
    monkeypatch.setattr(server, "_agents", {})
    server.register_agent("canvas", _RichAgent())

    rows = _list(monkeypatch, [])
    row = next(a for a in rows if a["id"] == "canvas")
    assert row["model"] == "claude-3-5-sonnet-20241022"
    assert row["description"] == "UI builder"
    assert "send_a2ui_messages" in row["tools"]
    assert "search" in row["tools"]


def test_duplicate_code_registered_agent_creates_stored_copy(monkeypatch):
    monkeypatch.setattr(server, "_agents", {})
    server.register_agent("assistant", _Agent())
    reg = agents.SimpleAgentRegistry()
    reg._config_loaded = True
    monkeypatch.setattr(reg, "_save", lambda: None)
    monkeypatch.setattr(agents, "_sync_to_gateway", lambda _d: None)
    monkeypatch.setattr(agents, "get_agent_registry", lambda: reg)

    class _DupReq:
        path_params = {"agent_id": "assistant"}

    res = asyncio.run(agents.AgentsCrudFeature()._duplicate(_DupReq()))
    assert res.status_code == 201
    copy = json.loads(res.body)
    assert copy["name"] == "assistant (Copy)"
    assert copy.get("source") != "gateway"
    assert reg.get(copy["id"]) is not None


def test_run_uses_registered_agent_object(monkeypatch):
    class _Runnable:
        def start(self, prompt):
            return f"registered:{prompt}"

    monkeypatch.setattr(server, "_agents", {})
    server.register_agent("runner", _Runnable())
    monkeypatch.setattr(agents, "get_agent_registry", lambda: agents.SimpleAgentRegistry())

    class _RunReq:
        path_params = {"agent_id": "runner"}

        async def json(self):
            return {"prompt": "hi"}

    res = asyncio.run(agents.AgentsCrudFeature()._run(_RunReq()))
    assert res.status_code == 200
    assert json.loads(res.body)["result"] == "registered:hi"
