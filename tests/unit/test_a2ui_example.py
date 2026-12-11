"""Smoke test for Example 30 (A2UI Canvas, Settings & Action handlers)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


def _load_example30():
    path = (
        Path(__file__).resolve().parents[2]
        / "examples"
        / "python"
        / "30-a2ui-canvas"
        / "app.py"
    )
    spec = importlib.util.spec_from_file_location("example30_a2ui", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio
async def test_a2ui_example_pages_and_actions():
    mod = _load_example30()

    canvas = await mod.agent_canvas_page()
    assert "_surface" in canvas
    assert canvas["_surface"]["id"] == "main"

    settings = await mod.a2ui_settings_page()
    assert "_components" in settings
    assert len(settings["_components"]) >= 4

    res = await mod.on_surface_action({"action": "increment"})
    assert res["counter"] >= 2


def test_a2ui_example_tool_accepts_message_kwargs():
    """Issue #759: models pass A2UI keys as top-level tool kwargs, not ``messages``."""
    pytest.importorskip("praisonaiagents")
    mod = _load_example30()
    agent = mod._build_assistant_agent()
    tool_fn = next(t for t in agent.tools if getattr(t, "__name__", "") == "send_a2ui_messages")

    comps = {"surfaceId": "main", "components": [{"id": "root", "component": "Text", "text": "Status"}]}
    from_kwargs = tool_fn(updateComponents=comps)
    from_messages = tool_fn(messages=[{"updateComponents": comps}])
    assert from_kwargs["messages"] == from_messages["messages"]
    assert from_kwargs["messages"][0]["createSurface"]["surfaceId"] == "main"


def test_a2ui_example_tool_result_lands_on_surface():
    """Issue #762: the tool must work without a2ui-agent-sdk and its result must reach the surface store."""
    pytest.importorskip("praisonaiagents")
    from praisonaiui.a2ui_utils import build_a2ui_extra

    mod = _load_example30()
    agent = mod._build_assistant_agent()
    tool_fn = next(t for t in agent.tools if getattr(t, "__name__", "") == "send_a2ui_messages")

    result = tool_fn(updateComponents={"components": [{"id": "root", "component": "Text", "text": "aiui test"}]})
    extra = build_a2ui_extra(result)
    assert extra is not None
    assert extra["surface_id"] == "main"
    assert any("updateComponents" in m for m in extra["a2ui"])
