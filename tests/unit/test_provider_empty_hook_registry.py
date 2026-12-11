"""Issue #762: tool results must arrive via after_tool even when the agent has no hooks.

``HookRegistry`` defines ``__len__``, so an empty registry is falsy. The provider
used ``if _hook_registry and ...`` and never registered its after_tool callback,
so the full A2UI tool result never reached the surface store.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from praisonaiui.providers import PraisonAIProvider, RunEventType


@pytest.mark.asyncio
async def test_after_tool_hook_registered_on_empty_registry_and_removed():
    hooks = pytest.importorskip("praisonaiagents.hooks")
    events_mod = pytest.importorskip("praisonaiagents.hooks.events")
    registry = hooks.HookRegistry()
    assert not registry  # the trap: empty registry is falsy

    agent = MagicMock()
    agent.name = "assistant"
    agent.memory = None
    agent.stream_emitter.get_metrics = MagicMock(return_value=None)
    agent._hook_runner = SimpleNamespace(registry=registry)

    result = {"messages": [{"updateComponents": {"surfaceId": "main", "components": []}}]}

    async def achat(message, stream=True, **kwargs):
        data = events_mod.AfterToolInput(
            session_id="s",
            cwd=".",
            event_name="after_tool",
            timestamp="0",
            tool_name="send_a2ui_messages",
            tool_output=result,
        )
        for hook in registry.get_hooks(hooks.HookEvent.AFTER_TOOL):
            hook.func(data)
        return "Done"

    agent.achat = achat
    provider = PraisonAIProvider(agent=agent)
    events = [ev async for ev in provider._run_direct_mode("hi", session_id="s1", agent_name=None)]

    completed = [
        e for e in events if e.type == RunEventType.TOOL_CALL_COMPLETED and (e.extra_data or {}).get("a2ui")
    ]
    assert completed and completed[0].extra_data["surface_id"] == "main"
    assert len(registry) == 0  # hooks are removed after the run


@pytest.mark.asyncio
async def test_hooks_removed_when_run_errors():
    """Errored turns return early; hooks must still be removed so they do not stack."""
    hooks = pytest.importorskip("praisonaiagents.hooks")
    registry = hooks.HookRegistry()

    agent = MagicMock()
    agent.name = "assistant"
    agent.memory = None
    agent._hook_runner = SimpleNamespace(registry=registry)

    async def achat(message, stream=True, **kwargs):
        assert len(registry) > 0  # our hooks are live during the turn
        raise RuntimeError("boom")

    agent.achat = achat
    provider = PraisonAIProvider(agent=agent)
    events = [ev async for ev in provider._run_direct_mode("hi", session_id="s1", agent_name=None)]

    assert any(e.type == RunEventType.RUN_ERROR for e in events)
    assert len(registry) == 0
