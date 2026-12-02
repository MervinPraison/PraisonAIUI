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


def test_get_falls_back_to_registered_agent(monkeypatch):
    monkeypatch.setattr(server, "_agents", {})
    server.register_agent("helper", object())

    entry = agents.SimpleAgentRegistry().get("helper")

    assert entry is not None and entry["source"] == "gateway"
    assert agents.SimpleAgentRegistry().get("missing") is None
