"""Subagent lifecycle status and running_count reporting (issue #725)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from praisonaiui.features import subagents as sa


def test_lifecycle_transitions_update_running_count():
    mgr = sa.SubagentManager()
    a = mgr.register_spawn("p", "c1", "s1")
    b = mgr.register_spawn("p", "c2", "s1")
    mgr.register_spawn("p", "c3", "s2")
    assert mgr.summary()["running"] == 3
    assert mgr.fail(a, "boom")["status"] == "failed"
    assert mgr.complete(b, "ok")["status"] == "completed"
    assert mgr.complete("missing") is None
    tree = mgr.get_tree("s1")
    assert tree["running_count"] == 0 and tree["total_spawns"] == 2
    assert tree["summary"]["failed"] == 1 and tree["summary"]["completed"] == 1
    assert mgr.summary()["running"] == 1


def test_list_route_reports_running_count(monkeypatch):
    mgr = sa.SubagentManager()
    mgr.register_spawn("p", "c", "s1")
    monkeypatch.setattr(sa, "_subagent_manager", mgr)
    resp = asyncio.run(sa._subagent_list(SimpleNamespace(query_params={})))
    body = json.loads(resp.body)
    assert body["running_count"] == 1 and len(body["spawns"]) == 1
