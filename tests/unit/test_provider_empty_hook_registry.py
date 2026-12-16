"""Issue #762: tool results must arrive via after_tool even when the agent has no hooks.

``HookRegistry`` defines ``__len__``, so an empty registry is falsy. The provider
used ``if _hook_registry and ...`` and never registered its after_tool callback,
so the full A2UI tool result never reached the surface store.
"""

from __future__ import annotations

import asyncio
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
    agent._hook_runner = hooks.HookRunner(registry=registry)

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
        await agent._hook_runner.execute(hooks.HookEvent.AFTER_TOOL, data)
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


@pytest.mark.asyncio
async def test_cancelled_turn_releases_hooks_and_agent_task():
    hooks = pytest.importorskip("praisonaiagents.hooks")
    registry = hooks.HookRegistry()
    started, stopped = asyncio.Event(), asyncio.Event()
    agent = MagicMock()
    agent.name = "assistant"
    agent._hook_runner = SimpleNamespace(registry=registry)

    async def achat(message, stream=True, **kwargs):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    agent.achat = achat
    provider = PraisonAIProvider(agent=agent)

    async def consume():
        async for _ in provider._run_direct_mode("hi", session_id="one", agent_name=None):
            pass

    task = asyncio.create_task(consume())
    await asyncio.wait_for(started.wait(), timeout=1)
    assert len(registry) == 2
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(registry) == 0
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_shared_agent_routes_tool_results_to_their_own_turn():
    hooks = pytest.importorskip("praisonaiagents.hooks")
    events_mod = pytest.importorskip("praisonaiagents.hooks.events")
    registry = hooks.HookRegistry()
    both_started = asyncio.Event()
    started = []
    agent = MagicMock()
    agent.name = "assistant"
    agent.memory = None
    agent.stream_emitter.get_metrics = MagicMock(return_value=None)
    agent._hook_runner = hooks.HookRunner(registry=registry)

    async def achat(message, stream=True, **kwargs):
        started.append(message)
        if len(started) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=1)
        data = events_mod.AfterToolInput(
            session_id="shared-agent",
            cwd=".",
            event_name="after_tool",
            timestamp="0",
            tool_name="send_a2ui_messages",
            tool_output={"messages": [{"updateComponents": {"surfaceId": message, "components": []}}]},
        )
        await agent._hook_runner.execute(hooks.HookEvent.AFTER_TOOL, data)
        return "Done"

    agent.achat = achat
    provider = PraisonAIProvider(agent=agent)

    async def surfaces(session):
        return [
            ev.extra_data["surface_id"]
            async for ev in provider._run_direct_mode(session, session_id=session, agent_name=None)
            if ev.type == RunEventType.TOOL_CALL_COMPLETED and (ev.extra_data or {}).get("a2ui")
        ]

    assert await asyncio.gather(surfaces("one"), surfaces("two")) == [["one"], ["two"]]
    assert len(registry) == 0
