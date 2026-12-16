"""PraisonAI provider — default backend with full feature integration.

Bridges PraisonAI Agents (streaming, tools, memory, knowledge, hooks, approval)
to the PraisonAIUI ``RunEvent`` protocol.

Two operating modes:
1. **Callback mode** (default): Uses ``@aiui.reply`` handler + queue system
2. **Direct mode**: When no callback registered, uses PraisonAI Agent directly

The provider attaches to PraisonAI's ``StreamEventEmitter`` for real-time
token-by-token streaming and ``HookRegistry`` for tool/agent lifecycle events.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import sys
import uuid
from contextvars import ContextVar
from typing import Any, AsyncIterator, Dict, List, Optional

from praisonaiui.provider import BaseProvider, ReplyText, RunEvent, RunEventType

logger = logging.getLogger(__name__)

_direct_tool_scope: ContextVar[Optional[object]] = ContextVar("aiui_direct_tool_scope", default=None)


def element_dict(el: Any) -> Optional[Dict[str, Any]]:
    """A message element as a plain dict: a dict, a typed element (pydantic
    ``ImageElement`` and the rest) or any object with ``to_dict()``."""
    if isinstance(el, dict):
        return {k: v for k, v in el.items() if v is not None}
    dump = getattr(el, "model_dump", None) or getattr(el, "to_dict", None)
    if not callable(dump):
        return None
    try:
        d = dump(exclude_none=True, by_alias=True) if hasattr(el, "model_dump") else dump()
    except Exception:  # noqa: BLE001 - a broken element is skipped, not the reply
        logger.warning("could not serialise message element %r", el, exc_info=True)
        return None
    return d if isinstance(d, dict) else None


def _author(event: Dict[str, Any]) -> Optional[str]:
    """The message's author when it is not the agent's own default."""
    author = event.get("author")
    return author if isinstance(author, str) and author and author != "assistant" else None


def _message_events(event: Dict[str, Any], reply: ReplyText) -> List[RunEvent]:
    """The wire events for one ``message`` / ``message_update`` queue event.

    The text goes as ``run_content`` with the whole ``content`` and the
    message id (it sets that message's text), only when the text changed: the
    final ``send()`` of a streamed message repeats nothing. Elements (typed
    or dict) follow as ``message_element`` and actions as ``message_actions``.
    """
    mid = event.get("message_id") or uuid.uuid4().hex
    author = _author(event)
    update = event.get("type") == "message_update"
    out: List[RunEvent] = []
    content = event.get("content")
    content = "" if content is None else str(content)
    if reply.message(mid, content, author):
        out.append(
            RunEvent(
                type=RunEventType.MESSAGE_UPDATE if update else RunEventType.RUN_CONTENT,
                content=content,
                message_id=mid,
                author=author,
            )
        )
    for raw in event.get("elements") or []:
        el = element_dict(raw)
        if el:
            out.append(
                RunEvent(
                    type=RunEventType.MESSAGE_ELEMENT,
                    message_id=mid,
                    extra_data={"element": {**el, "message_id": mid}},
                )
            )
    actions = [a for a in (element_dict(a) for a in event.get("actions") or []) if a]
    if actions:
        out.append(
            RunEvent(type=RunEventType.MESSAGE_ACTIONS, message_id=mid, extra_data={"actions": actions})
        )
    return out

#: Seconds a ``@reply`` callback may send nothing before its run fails with
#: a timeout. ``AIUI_REPLY_IDLE_TIMEOUT`` overrides it; ``0`` turns it off.
DEFAULT_REPLY_IDLE_TIMEOUT_S = 600.0
#: How long a cancelled ``@reply`` callback gets to unwind.
CALLBACK_CANCEL_GRACE_S = 5.0


#: The ``MessageContext`` of each live ``@reply`` run, by chat run id, so an
#: ``ask_response`` from the chat can answer the callback's pending ask.
_live_reply_contexts: Dict[str, Any] = {}


def _pending_ask_future(ctx: Any) -> Any:
    """The future a callback is awaiting for the user's answer, if any.

    ``aiui.ask`` / ``aiui.prompt`` / ``AskUserMessage`` wait on
    ``ctx._pending_ask``; ``AskActionMessage`` / ``AskFileMessage`` /
    ``AskElementMessage`` on an entry of ``ctx._pending_asks`` (latest wins).
    """
    fut = getattr(ctx, "_pending_ask", None)
    if fut is not None and not fut.done():
        return fut
    for fut in reversed(list((getattr(ctx, "_pending_asks", None) or {}).values())):
        if fut is not None and not fut.done():
            return fut
    return None


async def answer_reply_ask(
    session_id: Optional[str], run_id: Optional[str], response: Any
) -> bool:
    """Give the user's answer to the ``@reply`` callback waiting on it.

    Called by the chat WebSocket for an ``ask_response`` frame, whatever the
    provider (any provider can run a callback through ``_run_callback_mode``).
    The run is found by its chat run id, else by session (the latest run there
    that is waiting). Returns False when nothing is waiting for an answer.
    """
    ctx = _live_reply_contexts.get(run_id) if run_id else None
    if ctx is None and session_id:
        for candidate in reversed(list(_live_reply_contexts.values())):
            if candidate.session_id == session_id and _pending_ask_future(candidate):
                ctx = candidate
                break
    fut = _pending_ask_future(ctx) if ctx is not None else None
    if fut is None:
        return False
    fut.set_result(response)
    queue = getattr(ctx, "_stream_queue", None)
    if queue is not None:
        await queue.put({"type": "ask_answered"})  # restarts the idle clock
    return True


def reply_idle_timeout() -> Optional[float]:
    """The ``@reply`` inactivity timeout in seconds, or None for no limit."""
    raw = os.environ.get("AIUI_REPLY_IDLE_TIMEOUT", "").strip()
    if not raw:
        return DEFAULT_REPLY_IDLE_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        logger.warning("AIUI_REPLY_IDLE_TIMEOUT=%r is not a number; using %gs",
                       raw, DEFAULT_REPLY_IDLE_TIMEOUT_S)
        return DEFAULT_REPLY_IDLE_TIMEOUT_S
    return value if value > 0 else None

# ---------------------------------------------------------------------------
# StreamEvent → RunEvent bridge
# ---------------------------------------------------------------------------

# Module-level cached mapping (built once on first call, avoids per-event overhead)
_STREAM_EVENT_MAPPING = None
_MAPPING_WARNED_TYPES: set = set()  # Track already-warned unknown types


def _tool_completed_extra_from_result(
    result: Any,
    *,
    has_complete_args: bool = True,
) -> Optional[Dict[str, Any]]:
    try:
        from praisonaiui.a2ui_utils import tool_completed_extra

        extra = tool_completed_extra(result, has_complete_args=has_complete_args)
        return extra or None
    except ImportError:
        return {"has_complete_args": True} if has_complete_args else None


def _build_stream_event_mapping():
    """Build the StreamEvent → RunEvent mapping dict.

    Uses hasattr() guards for SDK enum members that may not exist in all
    versions (e.g. TOOL_CALL_START, TOOL_CALL_RESULT added in SDK >= 1.6).
    This prevents AttributeError crashes that silently kill ALL streaming.
    """
    from praisonaiagents.streaming import StreamEventType as SET

    mapping = {
        SET.DELTA_TEXT: lambda e: RunEvent(
            type=RunEventType.REASONING_STEP if e.is_reasoning else RunEventType.RUN_CONTENT,
            token=e.content,
            step=e.content if e.is_reasoning else None,
        ),
        SET.DELTA_TOOL_CALL: lambda e: (
            # Only emit TOOL_CALL_STARTED for the first delta that carries
            # the tool name.  Subsequent deltas are just argument-JSON chunks
            # (name=None, id=None) and must be suppressed to avoid flooding
            # the UI with hundreds of "Step N: 🔧 Using" entries.
            RunEvent(
                type=RunEventType.TOOL_CALL_STARTED,
                name=e.tool_call.get("name"),
                args=e.tool_call.get("arguments"),
                tool_call_id=e.tool_call.get("id") or str(uuid.uuid4()),
            )
            if e.tool_call and e.tool_call.get("name")
            else None
        ),
        SET.TOOL_CALL_END: lambda e: RunEvent(
            type=RunEventType.TOOL_CALL_COMPLETED,
            name=e.tool_call.get("name") if e.tool_call else None,
            result=e.tool_call.get("result") if e.tool_call else None,
            tool_call_id=e.tool_call.get("id") if e.tool_call else None,
            extra_data=_tool_completed_extra_from_result(
                e.tool_call.get("result") if e.tool_call else None,
                has_complete_args=False,
            ),
        ),
        SET.FIRST_TOKEN: lambda e: RunEvent(
            type=RunEventType.RUN_CONTENT,
            token=e.content or "",
            extra_data={"ttft": True},
        ),
        SET.REQUEST_START: lambda e: RunEvent(
            type=RunEventType.RUN_STARTED,
        ),
        SET.STREAM_END: lambda e: None,  # Handled separately
        SET.ERROR: lambda e: RunEvent(
            type=RunEventType.RUN_ERROR,
            error=e.error or "Streaming error",
        ),
    }

    # Conditionally add newer event types (SDK >= 1.6)
    # These provide richer tool-call data with complete parsed args/results.
    if hasattr(SET, "TOOL_CALL_START"):
        mapping[SET.TOOL_CALL_START] = lambda e: RunEvent(
            type=RunEventType.TOOL_CALL_STARTED,
            name=e.tool_call.get("name") if e.tool_call else None,
            args=e.tool_call.get("arguments") if e.tool_call else None,
            tool_call_id=e.tool_call.get("id") if e.tool_call else None,
            extra_data={"has_complete_args": True},
        )
    if hasattr(SET, "TOOL_CALL_RESULT"):
        def _tool_call_result(e):
            result = e.tool_call.get("result") if e.tool_call else None
            return RunEvent(
                type=RunEventType.TOOL_CALL_COMPLETED,
                name=e.tool_call.get("name") if e.tool_call else None,
                args=e.tool_call.get("arguments") if e.tool_call else None,
                result=result,
                tool_call_id=e.tool_call.get("id") if e.tool_call else None,
                extra_data=_tool_completed_extra_from_result(result),
            )

        mapping[SET.TOOL_CALL_RESULT] = _tool_call_result

    return mapping


class _ReasoningCoalescer:
    """Joins streamed reasoning deltas into one reasoning block.

    A reasoning model streams its thinking as ``DELTA_TEXT`` pieces with
    ``is_reasoning`` (a few characters each, mapped to ``REASONING_STEP``
    events with a ``token``), and both chat UIs draw one row per
    ``REASONING_STEP``. Consecutive pieces are held back and sent as
    ``REASONING_STARTED``, a single ``REASONING_STEP`` with the joined text and
    ``REASONING_COMPLETED`` when the next other event arrives or the run ends.
    Whole reasoning steps (``ThoughtStep``, no ``token``) pass through as before.
    """

    def __init__(self) -> None:
        self._pieces: List[str] = []

    def feed(self, evt: RunEvent) -> List[RunEvent]:
        if evt.type == RunEventType.REASONING_STEP and evt.token is not None:
            self._pieces.append(evt.token)
            return []
        return [*self.flush(), evt]

    def flush(self) -> List[RunEvent]:
        text = "".join(self._pieces).strip()
        self._pieces = []
        if not text:
            return []
        return [
            RunEvent(type=RunEventType.REASONING_STARTED),
            RunEvent(type=RunEventType.REASONING_STEP, step=text),
            RunEvent(type=RunEventType.REASONING_COMPLETED),
        ]


def _stream_event_to_run_event(stream_event) -> Optional[RunEvent]:
    """Translate a praisonaiagents StreamEvent to a RunEvent."""
    global _STREAM_EVENT_MAPPING
    if _STREAM_EVENT_MAPPING is None:
        _STREAM_EVENT_MAPPING = _build_stream_event_mapping()

    handler = _STREAM_EVENT_MAPPING.get(stream_event.type)
    if handler:
        return handler(stream_event)

    # Log once per unknown event type (avoids log spam)
    evt_type = getattr(stream_event.type, "value", str(stream_event.type))
    if evt_type not in _MAPPING_WARNED_TYPES:
        _MAPPING_WARNED_TYPES.add(evt_type)
        logger.debug("Unmapped StreamEventType: %s (ignored)", evt_type)
    return None


# ---------------------------------------------------------------------------
# Approval helpers
# ---------------------------------------------------------------------------

# Module-level cache for approval manager
_approval_manager_cache = None
_approval_manager_load_attempted = False

def _get_approval_manager_cached():
    """Lazy load and cache the approval manager."""
    global _approval_manager_cache, _approval_manager_load_attempted
    if not _approval_manager_load_attempted:
        try:
            from praisonaiui.features.approvals import get_approval_manager
            _approval_manager_cache = get_approval_manager()
        except ImportError:
            _approval_manager_cache = None
        _approval_manager_load_attempted = True
    return _approval_manager_cache

# High-risk tools that should require approval
HIGH_RISK_TOOLS = {
    "execute_command", "run_shell", "bash", "shell", "cmd",
    "write_file", "delete_file", "modify_file",
    "send_email", "make_api_call", "http_request",
    "database_query", "sql_execute",
}

def _should_check_approval(tool_name: str) -> bool:
    """Check if a tool requires approval before execution."""
    if not tool_name:
        return False
    # Check if tool is in high-risk list
    tool_lower = tool_name.lower()
    return any(risk in tool_lower for risk in HIGH_RISK_TOOLS)

def _get_tool_risk_level(tool_name: str) -> str:
    """Determine risk level of a tool."""
    if not tool_name:
        return "medium"
    tool_lower = tool_name.lower()
    if any(word in tool_lower for word in ["delete", "remove", "drop", "destroy"]):
        return "critical"
    if any(word in tool_lower for word in ["write", "modify", "execute", "send", "sql"]):
        return "high"
    if any(word in tool_lower for word in ["read", "get", "list", "search"]):
        return "low"
    return "medium"

def _request_tool_approval(tool_name: str, arguments: Any, agent_name: str, risk_level: str) -> Optional[str]:
    """Request approval for tool execution via the approval feature."""
    try:
        # Import is at module level via _get_approval_manager_cached
        mgr = _get_approval_manager_cached()
        if mgr is None:
            return None

        entry = mgr.request_approval({
            "tool_name": tool_name,
            "arguments": arguments,
            "agent_name": agent_name,
            "risk_level": risk_level,
            "description": f"Tool {tool_name} requires approval for execution",
        })
        return entry.get("id")
    except Exception as e:
        logger.debug("Failed to request approval: %s", e)
        return None

# ---------------------------------------------------------------------------
# Hook → RunEvent bridge
# ---------------------------------------------------------------------------


def _hook_event_to_run_events(hook_event_name: str, event_data) -> List[RunEvent]:
    """Translate HookRegistry lifecycle events to RunEvent list."""
    events = []

    if hook_event_name == "before_tool":
        tool_name = getattr(event_data, "tool_name", None)
        args = getattr(event_data, "arguments", None)
        # Hook inputs do not carry the LLM tool-call id today; use it when a
        # future SDK adds one. ``_run_direct_mode`` fills it in otherwise
        # from the streamed tool call (see _fill_approval_tool_call_id).
        tool_call_id = getattr(event_data, "tool_call_id", None)

        # Check if this tool requires approval
        should_check_approval = _should_check_approval(tool_name)
        if should_check_approval:
            # Create approval request
            approval_id = _request_tool_approval(
                tool_name=tool_name,
                arguments=args,
                agent_name=getattr(event_data, "agent_name", None),
                risk_level=_get_tool_risk_level(tool_name),
            )
            if approval_id:
                # Emit approval required event - using RUN_PAUSED as closest match
                # The extra_data contains the approval info for frontend handling
                approval_extra: Dict[str, Any] = {
                    "type": "approval_required",
                    "id": approval_id,
                    "tool_name": tool_name,
                    "arguments": args,
                    "risk_level": _get_tool_risk_level(tool_name),
                }
                if tool_call_id:
                    approval_extra["tool_call_id"] = tool_call_id
                events.append(
                    RunEvent(
                        type=RunEventType.RUN_PAUSED,
                        extra_data=approval_extra,
                    )
                )

        events.append(
            RunEvent(
                type=RunEventType.TOOL_CALL_STARTED,
                name=tool_name,
                args=args,
                tool_call_id=tool_call_id,
            )
        )
    elif hook_event_name == "after_tool":
        # praisonaiagents' AfterToolInput names them tool_output / tool_error;
        # result / error are the older names.
        result = getattr(event_data, "tool_output", getattr(event_data, "result", None))
        events.append(
            RunEvent(
                type=RunEventType.TOOL_CALL_COMPLETED,
                name=getattr(event_data, "tool_name", None),
                result=result,
                error=getattr(event_data, "tool_error", getattr(event_data, "error", None)),
                extra_data=_tool_completed_extra_from_result(result),
            )
        )
    elif hook_event_name == "before_agent":
        events.append(
            RunEvent(
                type=RunEventType.RUN_STARTED,
                agent_name=getattr(event_data, "agent_name", None),
                agent_id=getattr(event_data, "agent_id", None),
            )
        )
    elif hook_event_name == "after_agent":
        events.append(
            RunEvent(
                type=RunEventType.RUN_COMPLETED,
                agent_name=getattr(event_data, "agent_name", None),
                content=getattr(event_data, "result", None),
            )
        )

    return events


def _fill_approval_tool_call_id(run_evt: RunEvent, pending: Dict[str, RunEvent]) -> None:
    """Add the gated call's ``tool_call_id`` to an approval ``RUN_PAUSED``.

    The ``before_tool`` hook does not know the LLM tool-call id, but the
    streamed ``TOOL_CALL_STARTED`` for the same call arrived earlier and is
    still pending. Use the newest pending call with the same tool name, so
    the client can attach the approval to the right tool card.
    """
    if run_evt.type != RunEventType.RUN_PAUSED:
        return
    extra = run_evt.extra_data
    if not isinstance(extra, dict) or extra.get("type") != "approval_required":
        return
    if extra.get("tool_call_id"):
        return
    tool_name = extra.get("tool_name")
    if not tool_name:
        return
    for started in reversed(list(pending.values())):
        if started.name == tool_name and started.tool_call_id:
            extra["tool_call_id"] = started.tool_call_id
            return


# Map legacy queue event types → RunEventType
_LEGACY_MAP: Dict[str, RunEventType] = {
    "token": RunEventType.RUN_CONTENT,
    "message": RunEventType.RUN_CONTENT,
    "thinking": RunEventType.REASONING_STEP,
    "tool_call": RunEventType.TOOL_CALL_STARTED,
    "ask": RunEventType.RUN_PAUSED,
    "error": RunEventType.RUN_ERROR,
    "cancelled": RunEventType.RUN_CANCELLED,
}


# Provider keys an agent reads from the environment, and base URLs that point
# at a local or self-hosted model (no key needed).
_API_KEY_ENV = (
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
    "GROQ_API_KEY", "MISTRAL_API_KEY", "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY",
    "XAI_API_KEY", "AZURE_OPENAI_API_KEY", "AZURE_API_KEY", "COHERE_API_KEY",
    "TOGETHER_API_KEY", "TOGETHERAI_API_KEY", "FIREWORKS_API_KEY", "PERPLEXITYAI_API_KEY",
)
_LOCAL_MODEL_ENV = ("OLLAMA_HOST", "OLLAMA_BASE_URL", "OLLAMA_API_BASE", "OPENAI_BASE_URL", "OPENAI_API_BASE")


def api_key_state(environ: Optional[Dict[str, str]] = None, runtime_key: Optional[str] = None) -> str:
    """``"set"`` when the built-in provider has a model key (an env key, a
    local base URL, or one saved in Settings), else ``"missing"``.

    Reported by ``/api/provider/health`` so the UI can say "Add an API key to
    start" before the first message fails. Additive: other providers report
    nothing, which the UI reads as unknown.
    """
    env = os.environ if environ is None else environ
    if any((env.get(k) or "").strip() for k in _API_KEY_ENV + _LOCAL_MODEL_ENV):
        return "set"
    if runtime_key is None:
        try:
            from praisonaiui.features.config_runtime import _runtime_config

            runtime_key = ((_runtime_config.get("provider") or {}).get("api_key") or "").strip()
        except Exception:  # noqa: BLE001 - the feature may be off; the env decides then
            runtime_key = ""
    return "set" if runtime_key else "missing"


class PraisonAIProvider(BaseProvider):
    """Default provider with full PraisonAI Agents integration.

    Features surfaced:
    - **Streaming**: Real-time token-by-token via StreamEventEmitter
    - **Tool calls**: Start/complete lifecycle with args and results
    - **Reasoning**: Thinking/chain-of-thought steps (is_reasoning flag)
    - **Memory**: Read/write events via hooks
    - **Approval**: Human-in-the-loop via ask events
    - **Multi-agent**: Team run start/complete with agent_name/agent_id
    - **Metrics**: TTFT, stream duration, tokens/sec via StreamMetrics

    Two modes:
    1. Callback mode: ``@aiui.reply`` handler registered → wraps queue events
    2. Direct mode: No handler → uses PraisonAI Agent directly with streaming
    """

    # Name of a lazily created agent with no CRUD definition or ``name=``.
    DEFAULT_AGENT_NAME = "Assistant"

    def __init__(self, agent=None, agents=None, **agent_kwargs):
        """Initialize with optional pre-configured agent(s).

        Args:
            agent: Single pre-configured Agent instance.
            agents: List of Agent instances for multi-agent scenarios.
            **agent_kwargs: Passed to Agent() if no agent provided.
        """
        self._agent = agent
        self._agents = agents or []
        self._agent_kwargs = agent_kwargs
        # Per-session agent cache: each session gets its own Agent
        # so chat_history is isolated between sessions
        self._session_agents: Dict[str, Any] = {}
        # Shared memory backend across sessions so cross-session recall works
        # without clobbering SDKMemoryManager on every new session.
        self._shared_memory: Any = None

    def _get_shared_memory(self) -> Any:
        """Return a single persistent memory instance shared across sessions.

        Passing ``memory=True`` to ``Agent()`` causes ``praisonaiagents`` to
        generate a random per-agent ``user_id`` so every session gets its own
        empty directory and cannot recall facts from prior sessions. Reusing
        the active ``SDKMemoryManager`` backend (or a single ``FileMemory``
        scoped to ``configured_data_dir()``) keeps per-session ``chat_history``
        isolated while sharing long/short-term memory across sessions and the
        UI ``/api/memory`` routes.
        """
        try:
            from praisonaiui.features.memory import get_memory_manager

            mgr = get_memory_manager()
            get_sdk = getattr(mgr, "_get_sdk_memory", None)
            if callable(get_sdk):
                sdk_mem = get_sdk()
                if sdk_mem is not None:
                    self._shared_memory = sdk_mem
                    return sdk_mem
        except Exception as exc:
            logger.debug("Shared memory lookup skipped: %s", exc)

        if self._shared_memory is not None:
            return self._shared_memory

        try:
            from praisonaiagents.memory.file_memory import FileMemory

            from praisonaiui.features._paths import configured_data_dir

            base = configured_data_dir()
            base_path = str(base / "memory") if base is not None else None
            user_id = os.environ.get("PRAISONAI_MEMORY_USER_ID", "").strip() or "default"
            self._shared_memory = FileMemory(user_id=user_id, base_path=base_path)
            return self._shared_memory
        except Exception as exc:
            logger.debug("Shared FileMemory init skipped: %s", exc)
            return True

    def _get_or_create_agent(
        self,
        agent_name: Optional[str] = None,
        session_id: Optional[str] = None,
    ):
        """Get or lazily create a PraisonAI Agent.

        Priority order:
          1. Pre-configured agent matching name (from __init__)
          2. Gateway-registered agent (has memory, history, tools)
          3. Per-session cached agent
          4. Lazy-create new agent (with CRUD definition if matched)
        """
        existing = self._find_existing_agent(agent_name, session_id)
        if existing is not None:
            return existing
        return self._create_session_agent(agent_name, session_id)

    @staticmethod
    def _crud_agent_def(agent_name: Optional[str]) -> Optional[Dict[str, Any]]:
        """The CRUD-defined agent (Agents page) named *agent_name*, if any."""
        if not agent_name:
            return None
        try:
            from praisonaiui.features.agents import get_agent_registry

            for _def in get_agent_registry().list_all():
                if _def.get("name") == agent_name:
                    return _def
        except ImportError:  # SDK registry missing its optional deps
            pass
        return None

    def _new_agent_name(self, agent_name: Optional[str]) -> Optional[str]:
        """The name ``_create_session_agent`` gives a new agent (no build)."""
        name: Optional[str] = self.DEFAULT_AGENT_NAME
        _def = self._crud_agent_def(agent_name)
        if _def is not None:
            name = _def["name"]
        if "name" in self._agent_kwargs:
            name = self._agent_kwargs["name"]
        return name

    def _find_existing_agent(
        self,
        agent_name: Optional[str] = None,
        session_id: Optional[str] = None,
    ):
        """Steps 1-3 of ``_get_or_create_agent``: never builds an agent."""
        # 1. If specific agent requested and we have a pre-configured list
        if agent_name and self._agents:
            for a in self._agents:
                if getattr(a, "name", None) == agent_name:
                    return a

        # Use provided single agent (backward compat)
        if self._agent is not None:
            return self._agent

        # 2. Check gateway-registered agents (they have memory/history)
        try:
            from praisonaiui.features._gateway_ref import get_gateway

            gw = get_gateway()
            if gw is not None:
                # Try to find by agent_name first
                if agent_name:
                    for aid in gw.list_agents():
                        gw_agent = gw.get_agent(aid)
                        if gw_agent and getattr(gw_agent, "name", None) == agent_name:
                            return gw_agent
                # If session_id matches a gateway agent ID, use it
                if session_id:
                    gw_agent = gw.get_agent(session_id)
                    if gw_agent is not None:
                        return gw_agent
        except (ImportError, Exception):
            pass

        # 2b. Agents registered via praisonaiui.register_agent()
        try:
            from praisonaiui.server import _agents

            if agent_name and agent_name in _agents:
                return _agents[agent_name]["agent"]
            if len(_agents) == 1:
                return next(iter(_agents.values()))["agent"]
            if _agents and not agent_name:
                return next(iter(_agents.values()))["agent"]
        except ImportError:
            pass

        # 3. Per-session agent: return cached if available
        # Key includes agent_name so switching agents creates a new instance
        cache_key = f"{session_id}:{agent_name or ''}"
        if session_id and cache_key in self._session_agents:
            return self._session_agents[cache_key]
        return None

    def _create_session_agent(
        self,
        agent_name: Optional[str] = None,
        session_id: Optional[str] = None,
    ):
        """Step 4 of ``_get_or_create_agent``: build and cache a new agent."""
        cache_key = f"{session_id}:{agent_name or ''}"
        try:
            from praisonaiagents import Agent
        except ImportError:
            return None

        kwargs = {
            "name": self.DEFAULT_AGENT_NAME,
            "instructions": (
                "You are a helpful assistant with access to tools for file operations, "
                "command execution, and web search. Use markdown formatting. "
                "For multi-step tasks, use the appropriate tools to complete each step."
            ),
            "memory": self._get_shared_memory()
            if "memory" not in self._agent_kwargs
            else self._agent_kwargs["memory"],
            "reflection": False,
            "approval": True,  # Auto-approve tool calls (no TTY in server context; container is sandboxed)
        }

        # G2: Resolve default tools via SDK profiles + praisonai wrapper
        try:
            from praisonai.tool_resolver import ToolResolver
            from praisonaiagents.tools.profiles import resolve_profiles

            # SDK profiles: auto-syncs with SDK tool updates
            tool_names = resolve_profiles("autonomy")
            resolver = ToolResolver()
            default_tools = resolver.resolve_many(tool_names)
            if default_tools:
                kwargs["tools"] = default_tools
        except ImportError:
            pass  # praisonai/praisonaiagents not installed — no tools

        # Check CRUD-defined agents for matching name
        # (``_new_agent_name`` mirrors this naming without building)
        _def = self._crud_agent_def(agent_name)
        if _def is not None:
            kwargs["name"] = _def["name"]
            kwargs["instructions"] = (
                _def.get("instructions") or _def.get("system_prompt") or kwargs["instructions"]
            )
            if _def.get("model"):
                kwargs["llm"] = _def["model"]
            # Also get tools from CRUD definition if specified
            if _def.get("tools"):
                try:
                    from praisonai.tool_resolver import ToolResolver

                    resolver = ToolResolver()
                    crud_tools = resolver.resolve_many(_def["tools"])
                    if crud_tools:
                        kwargs["tools"] = crud_tools
                except ImportError:
                    pass

        kwargs.update(self._agent_kwargs)
        agent = Agent(**kwargs)

        # ── Memory bridge: share agent's memory with UI memory page ──
        # When an agent was created with a custom memory instance and
        # SDKMemoryManager does not yet hold one, bridge them so both sides
        # share a single source of truth without clobbering an existing store.
        try:
            agent_mem = getattr(agent, "_memory_instance", None)
            if agent_mem is not None:
                from praisonaiui.features.memory import get_memory_manager

                mgr = get_memory_manager()
                if hasattr(mgr, "_sdk_memory") and mgr._sdk_memory is None:
                    mgr._sdk_memory = agent_mem
                    logger.debug(
                        "Memory bridge: injected agent's %s into SDKMemoryManager",
                        type(agent_mem).__name__,
                    )
        except Exception as exc:
            logger.debug("Memory bridge skipped: %s", exc)

        # Disable the Responses API on the OpenAI client so the Chat
        # Completions streaming path is used instead.  The Responses API
        # returns the full text at once and only emits FIRST_TOKEN[:50],
        # preventing real token-by-token streaming in the UI.
        _client = getattr(agent, "_openai_client", None)
        if _client and not _client.base_url:
            _client.base_url = "https://api.openai.com/v1"

        # Cache per session+agent if session_id provided
        if session_id:
            self._session_agents[cache_key] = agent
        else:
            # No session — store as singleton fallback
            self._agent = agent

        return agent

    def rewind_last_turn(
        self,
        agent_name: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> bool:
        """Forget the session's last exchange before a regenerate.

        Drops the last user message and everything after it from the agent's
        ``chat_history``, so the regenerated answer is not produced with the
        question (and the old answer) in context twice. Only a per-session
        agent is touched: pre-configured, registered and gateway agents may
        be shared across sessions, so their history is left alone. Returns
        True when something was dropped.
        """
        cache_key = f"{session_id}:{agent_name or ''}"
        agent = self._session_agents.get(cache_key) if session_id else None
        history = getattr(agent, "chat_history", None)
        if not isinstance(history, list):
            return False
        for i in range(len(history) - 1, -1, -1):
            entry = history[i]
            role = entry.get("role") if isinstance(entry, dict) else getattr(entry, "role", None)
            if role == "user":
                del history[i:]
                return True
        return False

    def resolve_agent_name(
        self,
        agent_name: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> Optional[str]:
        """Return the name of the agent ``run()`` will use for this turn.

        The WS chat route calls this before announcing ``run_started`` so the
        announcement carries the real agent name (the provider's own
        ``run_started`` is not forwarded there). It mirrors ``run()``:
        callback mode answers with the requested name; direct mode looks the
        agent up exactly as ``_get_or_create_agent`` does.

        It never builds an agent (that can take seconds on a session's first
        turn and would hold back the run id and the Stop button): when the
        agent does not exist yet, it returns the name it will be created
        with.
        """
        try:
            from praisonaiui.server import _callbacks

            if _callbacks.get("reply"):
                return agent_name
        except ImportError:
            pass
        agent = self._find_existing_agent(agent_name, session_id)
        if agent is not None:
            return getattr(agent, "name", None) or agent_name
        # Checked without importing it (the import is slow; run() does it).
        if sys.modules.get("praisonaiagents") is not None:
            installed = True
        else:
            try:
                installed = importlib.util.find_spec("praisonaiagents") is not None
            except (ImportError, ValueError):
                installed = False
        if not installed:
            return agent_name  # run() falls back to an unnamed echo
        return self._new_agent_name(agent_name) or agent_name

    async def run(
        self,
        message: str,
        *,
        session_id: Optional[str] = None,
        agent_name: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncIterator[RunEvent]:
        # Lazy import to avoid circular deps
        from praisonaiui.server import _callbacks

        reply_callback = _callbacks.get("reply")
        if reply_callback:
            # --- Callback mode: use existing @aiui.reply handler ---
            async for event in self._run_callback_mode(
                message, reply_callback, session_id, agent_name
            ):
                yield event
        else:
            # --- Direct mode: use PraisonAI Agent directly ---
            async for event in self._run_direct_mode(message, session_id, agent_name, **kwargs):
                yield event

    async def _run_callback_mode(
        self,
        message: str,
        reply_callback,
        session_id: Optional[str],
        agent_name: Optional[str],
    ) -> AsyncIterator[RunEvent]:
        """Execute via @aiui.reply callback, translating queue events → RunEvent."""
        from praisonaiui.server import MessageContext, _active_tasks

        yield RunEvent(type=RunEventType.RUN_STARTED, agent_name=agent_name)

        msg = MessageContext(
            text=message,
            session_id=session_id,
            agent_name=agent_name,
        )
        stream_queue: asyncio.Queue = asyncio.Queue()
        msg._stream_queue = stream_queue
        try:
            from praisonaiui.features.attachments import current_attachments

            msg.attachments = [dict(f) for f in current_attachments.get()]
        except ImportError:
            pass
        try:
            from praisonaiui.features.chat import current_run_id

            run_key = current_run_id.get() or str(uuid.uuid4())
        except ImportError:
            run_key = str(uuid.uuid4())
        from praisonaiui import context as handler_context

        chat_session = await handler_context.prepare_run(session_id, message)
        _live_reply_contexts[run_key] = msg

        async def _run_cb():
            try:
                # The reply task's own context: aiui.context.session,
                # user_session and chat_context resolve to this chat.
                handler_context.enter(chat_session)
                if handler_context.begin_chat(chat_session.id):
                    from praisonaiui.callbacks import _start_chat

                    try:
                        await _start_chat(msg)  # @on_chat_start, before the first reply
                    except BaseException:
                        handler_context.end_chat(chat_session.id)  # retried next turn
                        raise
                result = reply_callback(msg)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:
                logger.exception("@reply callback failed (session %s)", session_id)
                await stream_queue.put(
                    {"type": "error", "error": str(exc) or type(exc).__name__}
                )
            finally:
                await stream_queue.put({"type": "done"})

        task = asyncio.create_task(_run_cb())
        if session_id:
            _active_tasks[session_id] = task

        idle_timeout = reply_idle_timeout()
        reply = ReplyText()  # the reply's text, per message
        # Exactly one terminal event per run: once an error or cancel is
        # yielded, no RUN_COMPLETED follows (it overwrote the error in the
        # chat, the saved history and the run ledger).
        ended = False
        drained = False  # the callback finished and its queue is read
        try:
            while True:
                try:
                    event = await asyncio.wait_for(stream_queue.get(), timeout=idle_timeout)
                except asyncio.TimeoutError:
                    if _pending_ask_future(msg) is not None:
                        continue  # waiting on the user is not inactivity
                    ended = True
                    yield RunEvent(
                        type=RunEventType.RUN_ERROR,
                        error=f"Timeout: the reply sent nothing for {idle_timeout:g} s",
                    )
                    break

                evt_type = event.get("type", "")
                if evt_type == "done":
                    drained = True
                    break
                if evt_type == "ask_answered":
                    continue  # restarts the idle clock; nothing to forward
                if evt_type == "cancelled":
                    ended = True
                    yield RunEvent(type=RunEventType.RUN_CANCELLED)
                    break

                # Map queue events → RunEvent. Every piece of reply text
                # names its message (message_id), so each message sent is
                # its own on the wire, in the chat and in the saved reply.
                if evt_type == "token":
                    tok = str(event.get("token") or "")
                    if tok:
                        mid = reply.token(tok, event.get("message_id"))
                        yield RunEvent(type=RunEventType.RUN_CONTENT, token=tok, message_id=mid)
                elif evt_type in ("message", "message_update"):
                    for out in _message_events(event, reply):
                        yield out
                elif evt_type == "run_started" and event.get("message_id"):
                    # A streamed Message's first send(): open it (its author shows).
                    if reply.message(event["message_id"], "", _author(event)):
                        yield RunEvent(
                            type=RunEventType.RUN_CONTENT,
                            content="",
                            message_id=event["message_id"],
                            author=_author(event),
                        )
                elif evt_type == "message_remove" and event.get("message_id"):
                    reply.remove(event["message_id"])
                    yield RunEvent(type=RunEventType.MESSAGE_REMOVE, message_id=event["message_id"])
                elif evt_type == "action_remove":
                    yield RunEvent(
                        type=RunEventType.ACTION_REMOVE,
                        message_id=event.get("message_id"),
                        extra_data={"action_id": event.get("action_id")},
                    )
                elif evt_type == "actions":  # aiui.actions(buttons)
                    actions = [a for a in (element_dict(b) for b in event.get("buttons") or []) if a]
                    if actions:  # extra_data keeps the old {type, buttons} for SSE readers
                        yield RunEvent(
                            type=RunEventType.MESSAGE_ACTIONS, extra_data={**event, "actions": actions}
                        )
                elif evt_type in ("image", "video", "audio", "file"):
                    from praisonaiui.media_utils import queue_event_to_element

                    element = queue_event_to_element(event)
                    if element:
                        yield RunEvent(
                            type=RunEventType.MESSAGE_ELEMENT,
                            extra_data={"element": element},
                        )
                elif evt_type == "block":
                    block_data = event.get("block")
                    if isinstance(block_data, dict) and block_data:
                        element = {
                            "type": "block",
                            "id": event.get("id") or f"blk_{uuid.uuid4().hex[:12]}",
                            "block": block_data,
                        }
                        if event.get("name"):
                            element["name"] = str(event["name"])
                        yield RunEvent(
                            type=RunEventType.MESSAGE_ELEMENT,
                            extra_data={"element": element},
                        )
                elif evt_type == "thinking":
                    yield RunEvent(type=RunEventType.REASONING_STEP, step=event.get("step", ""))
                elif evt_type in ("step_start", "step_update", "step_end"):  # aiui.Step
                    yield RunEvent(type=RunEventType(evt_type), extra_data=event)
                elif evt_type == "tool_call":
                    yield RunEvent(
                        type=RunEventType.TOOL_CALL_STARTED,
                        name=event.get("name"),
                        args=event.get("args"),
                        result=event.get("result"),
                    )
                elif evt_type == "tool_result":
                    result = event.get("result")
                    yield RunEvent(
                        type=RunEventType.TOOL_CALL_COMPLETED,
                        name=event.get("name"),
                        result=result,
                        error=event.get("error"),
                        extra_data=_tool_completed_extra_from_result(result),
                    )
                elif evt_type == "ask":
                    yield RunEvent(
                        type=RunEventType.RUN_PAUSED,
                        extra_data={
                            "question": event.get("question", ""),
                            "options": event.get("options", []),
                        },
                    )
                elif evt_type == "error":
                    ended = True
                    yield RunEvent(type=RunEventType.RUN_ERROR, error=event.get("error", "Unknown"))
                    break
                elif evt_type == "toast":
                    yield RunEvent(
                        type=RunEventType.TOAST,
                        extra_data={k: event[k] for k in ("message", "variant", "duration") if k in event},
                    )
                elif evt_type == "memory_start":
                    yield RunEvent(type=RunEventType.MEMORY_UPDATE_STARTED)
                elif evt_type == "memory_done":
                    yield RunEvent(type=RunEventType.MEMORY_UPDATE_COMPLETED)
                elif evt_type == "memory":
                    yield RunEvent(type=RunEventType.UPDATING_MEMORY, extra_data=event)
                else:
                    mapped = _LEGACY_MAP.get(evt_type)
                    if mapped:
                        yield RunEvent(type=mapped, extra_data=event)
                    else:
                        yield RunEvent(type=RunEventType.RUN_CONTENT, extra_data=event)
            if drained:
                handler_context.record_reply(chat_session, reply.text)
        finally:
            _live_reply_contexts.pop(run_key, None)
            if session_id and _active_tasks.get(session_id) is task:
                _active_tasks.pop(session_id, None)
            if not drained and not task.done():
                # Stop, a timeout, an error or a consumer that went away
                # (abort cancels the chat run, which lands here): the
                # callback must not keep running and spending tokens.
                task.cancel()
                await asyncio.wait({task}, timeout=CALLBACK_CANCEL_GRACE_S)

        if ended:
            return
        if not task.done():
            await task

        yield RunEvent(type=RunEventType.RUN_COMPLETED, content=reply.text)

    async def submit_ask_response(
        self, session_id: Optional[str], run_id: Optional[str], response: Any
    ) -> bool:
        """Give the user's answer to the ``@reply`` callback waiting on it."""
        return await answer_reply_ask(session_id, run_id, response)

    async def _run_direct_mode(
        self,
        message: str,
        session_id: Optional[str],
        agent_name: Optional[str],
        **kwargs: Any,
    ) -> AsyncIterator[RunEvent]:
        """Execute via PraisonAI Agent directly with streaming bridge."""
        agent = self._get_or_create_agent(agent_name, session_id)
        if agent is None:
            # No praisonaiagents installed — echo fallback
            yield RunEvent(type=RunEventType.RUN_STARTED)
            yield RunEvent(type=RunEventType.RUN_CONTENT, token=f"Echo: {message}")
            yield RunEvent(type=RunEventType.RUN_COMPLETED, content=f"Echo: {message}")
            return

        yield RunEvent(
            type=RunEventType.RUN_STARTED,
            agent_name=getattr(agent, "name", agent_name),
            agent_id=getattr(agent, "agent_id", None),
        )

        # Set up a queue to bridge streaming events → RunEvent
        event_queue: asyncio.Queue = asyncio.Queue()
        tool_scope = object()
        _loop = asyncio.get_running_loop()

        # Attach streaming callback to the agent's emitter
        try:
            from praisonaiagents.streaming import StreamEventType as SET  # noqa: F811, F401

            def _on_stream_event(stream_event):
                """Sync callback from StreamEventEmitter → queue (thread-safe)."""
                try:
                    run_evt = _stream_event_to_run_event(stream_event)
                    if run_evt:
                        _loop.call_soon_threadsafe(event_queue.put_nowait, run_evt)
                except Exception:
                    # Log once to avoid spam — mapping errors must be visible
                    logger.warning(
                        "Stream event mapping error for %s",
                        getattr(stream_event, "type", "unknown"),
                        exc_info=True,
                    )

            emitter = agent.stream_emitter
            emitter.add_callback(_on_stream_event)
            emitter.enable_metrics()
            _has_streaming = True
        except (ImportError, AttributeError):
            _has_streaming = False
            _on_stream_event = None

        # Attach hook callbacks; ids are kept so they are removed after the run.
        _hook_registry = None
        _hook_ids: List[str] = []
        try:
            from praisonaiagents.hooks import HookEvent

            # Resolve the hook registry — Agent exposes _hook_runner.registry
            # (no public .hooks attribute). Try multiple paths for compatibility.
            if hasattr(agent, "_hook_runner") and agent._hook_runner:
                _hook_registry = getattr(agent._hook_runner, "registry", None)
            if _hook_registry is None and hasattr(agent, "hooks") and agent.hooks is not None:
                _hook_registry = agent.hooks  # Future SDK compat

            # ``is not None``: an empty HookRegistry defines __len__ and is falsy,
            # which skipped registration and dropped full tool results (#762).
            register_hook = getattr(_hook_registry, "register_function", None)
            unregister_hook = getattr(_hook_registry, "unregister", None)
            if callable(register_hook) and callable(unregister_hook):

                def _on_hook(event_data, event_name):
                    """Only queue events from the task that owns this turn."""
                    if _direct_tool_scope.get() is tool_scope:
                        for run_evt in _hook_event_to_run_events(event_name, event_data):
                            try:
                                _loop.call_soon_threadsafe(event_queue.put_nowait, run_evt)
                            except Exception:
                                pass

                # Register hooks for key lifecycle events
                for hook_name in ["before_tool", "after_tool"]:
                    try:
                        hook_event = getattr(HookEvent, hook_name.upper(), None)
                        if hook_event:
                            async def callback(data, name=hook_name):
                                _on_hook(data, name)

                            _hook_ids.append(register_hook(event=hook_event, func=callback, is_async=True))
                    except Exception:
                        pass
        except ImportError:
            pass

        # Register llm_content callback to capture intermediate narrative text
        _prev_llm_content_cb = None
        try:
            from praisonaiagents.main import register_display_callback, sync_display_callbacks

            _prev_llm_content_cb = sync_display_callbacks.get("llm_content")

            def _on_llm_content(content=None, **kw):
                """llm_content callback → queue (thread-safe)."""
                if content:
                    run_evt = RunEvent(
                        type=RunEventType.LLM_CONTENT,
                        content=content,
                    )
                    try:
                        _loop.call_soon_threadsafe(event_queue.put_nowait, run_evt)
                    except Exception:
                        pass

            register_display_callback("llm_content", _on_llm_content)
        except ImportError:
            pass

        # Run agent.achat (async unified dispatch) while draining the
        # event queue concurrently so tokens stream in real-time.
        full_response = ""
        _chat_error = None
        _raw_chat_response: Any = None
        _streamed_tokens = 0
        _streamed_text = ""  # Track actual text content from stream
        # Track tool calls that were started but not yet completed,
        # so we can synthesize COMPLETED events if the SDK omits them.
        _pending_tool_calls: Dict[str, RunEvent] = {}

        def _normalise_chat_response(response: Any, streamed: str) -> str:
            """Avoid showing literal 'None' when SDK returns no text."""
            if response is not None:
                text = response if isinstance(response, str) else str(response)
                if text and text != "None":
                    return text
            streamed = (streamed or "").strip()
            if streamed and streamed != "None":
                return streamed
            return ""

        async def _run_chat():
            nonlocal full_response, _chat_error, _raw_chat_response
            scope_token = _direct_tool_scope.set(tool_scope)
            try:
                chat_kwargs: Dict[str, Any] = {}
                if "attachments" in kwargs and kwargs["attachments"]:
                    chat_kwargs["attachments"] = kwargs["attachments"]
                # Media agents return one payload — streaming breaks litellm image API.
                _MEDIA_AGENT_TYPES = frozenset({"ImageAgent", "VideoAgent", "AudioAgent"})
                is_media_agent = type(agent).__name__ in _MEDIA_AGENT_TYPES
                if hasattr(agent, "achat") and not is_media_agent:
                    response = await agent.achat(
                        message, stream=True, **chat_kwargs
                    )
                elif hasattr(agent, "achat"):
                    response = await agent.achat(
                        message, stream=False, **chat_kwargs
                    )
                else:
                    response = await asyncio.to_thread(
                        agent.chat, message, stream=False, **chat_kwargs
                    )
                _raw_chat_response = response
                full_response = _normalise_chat_response(response, _streamed_text)
            except Exception as exc:
                _chat_error = exc
            finally:
                _direct_tool_scope.reset(scope_token)
                await event_queue.put(None)

        chat_task = asyncio.create_task(_run_chat())
        _reasoning = _ReasoningCoalescer()

        try:
            # Drain tokens as they arrive from the streaming callback
            while True:
                try:
                    run_evt = await asyncio.wait_for(event_queue.get(), timeout=120.0)
                except asyncio.TimeoutError:
                    break
                if run_evt is None:  # Sentinel — chat finished
                    break
                _streamed_tokens += 1
                # Track actual streamed text content (ignore bogus None tokens from SDK)
                if run_evt.type == RunEventType.RUN_CONTENT:
                    tok = run_evt.token or run_evt.content or ""
                    if tok and tok != "None":
                        _streamed_text += tok
                _fill_approval_tool_call_id(run_evt, _pending_tool_calls)
                # Track pending tool calls
                if run_evt.type == RunEventType.TOOL_CALL_STARTED and run_evt.name:
                    key = run_evt.tool_call_id or run_evt.name
                    _pending_tool_calls[key] = run_evt
                elif run_evt.type == RunEventType.TOOL_CALL_COMPLETED:
                    key = run_evt.tool_call_id or run_evt.name or ""
                    _pending_tool_calls.pop(key, None)
                    # Also try name as secondary key
                    if run_evt.name:
                        _pending_tool_calls.pop(run_evt.name, None)
                for out_evt in _reasoning.feed(run_evt):
                    yield out_evt

            # Drain any remaining events that arrived after sentinel
            while not event_queue.empty():
                try:
                    run_evt = event_queue.get_nowait()
                    if run_evt is not None:
                        if run_evt.type == RunEventType.RUN_CONTENT:
                            tok = run_evt.token or run_evt.content or ""
                            if tok and tok != "None":
                                _streamed_text += tok
                        _fill_approval_tool_call_id(run_evt, _pending_tool_calls)
                        # Track pending tool calls in drain phase too
                        if run_evt.type == RunEventType.TOOL_CALL_STARTED and run_evt.name:
                            key = run_evt.tool_call_id or run_evt.name
                            _pending_tool_calls[key] = run_evt
                        elif run_evt.type == RunEventType.TOOL_CALL_COMPLETED:
                            key = run_evt.tool_call_id or run_evt.name or ""
                            _pending_tool_calls.pop(key, None)
                            if run_evt.name:
                                _pending_tool_calls.pop(run_evt.name, None)
                        for out_evt in _reasoning.feed(run_evt):
                            yield out_evt
                except asyncio.QueueEmpty:
                    break
            for out_evt in _reasoning.flush():
                yield out_evt

            await chat_task
        finally:
            for hook_id in _hook_ids:
                try:
                    unregister_hook(hook_id)
                except Exception:
                    logger.warning("Could not remove agent tool hook", exc_info=True)
            if not chat_task.done():
                chat_task.cancel()
                await asyncio.wait({chat_task}, timeout=CALLBACK_CANCEL_GRACE_S)

        if _chat_error:
            yield RunEvent(type=RunEventType.RUN_ERROR, error=str(_chat_error))
            return

        if _raw_chat_response is not None:
            from praisonaiui.media_utils import extract_media_elements

            if isinstance(_raw_chat_response, dict) and _raw_chat_response.get("error"):
                yield RunEvent(
                    type=RunEventType.RUN_ERROR,
                    error=str(_raw_chat_response["error"]),
                )
                return

            media_els = extract_media_elements(
                _raw_chat_response,
                session_id=session_id or "",
            )
            for el in media_els:
                yield RunEvent(
                    type=RunEventType.MESSAGE_ELEMENT,
                    extra_data={"element": el},
                )
            if media_els and not _streamed_text.strip():
                full_response = "Here is your generated image."

        full_response = _normalise_chat_response(full_response or None, _streamed_text)
        if not full_response:
            try:
                fallback_kwargs: Dict[str, Any] = {"stream": False}
                if "attachments" in kwargs and kwargs["attachments"]:
                    fallback_kwargs["attachments"] = kwargs["attachments"]
                if hasattr(agent, "achat"):
                    fallback = await agent.achat(message, **fallback_kwargs)
                else:
                    fallback = await asyncio.to_thread(
                        agent.chat, message, **fallback_kwargs
                    )
                full_response = _normalise_chat_response(fallback, _streamed_text)
            except Exception as exc:
                yield RunEvent(type=RunEventType.RUN_ERROR, error=str(exc))
                return

        if full_response and not _streamed_text.strip():
            yield RunEvent(type=RunEventType.RUN_CONTENT, content=full_response)
        elif (
            full_response
            and len(_streamed_text.strip()) < len(full_response.strip()) * 0.8
        ):
            yield RunEvent(type=RunEventType.RUN_CONTENT, content=full_response)

        # Synthesize TOOL_CALL_COMPLETED for any tool calls that were started
        # but never received a completion event (SDK gap: TOOL_CALL_END not
        # emitted by praisonaiagents <= 1.5.x, and hooks may not fire).
        for _tc_key, started_evt in list(_pending_tool_calls.items()):
            logger.debug(
                "Synthesizing TOOL_CALL_COMPLETED for '%s' (SDK did not emit TOOL_CALL_END)",
                started_evt.name,
            )
            yield RunEvent(
                type=RunEventType.TOOL_CALL_COMPLETED,
                name=started_evt.name,
                tool_call_id=started_evt.tool_call_id,
                result="✓ Done",
            )
        _pending_tool_calls.clear()

        # Emit metrics if available
        try:
            if _has_streaming:
                metrics = agent.stream_emitter.get_metrics()
                if metrics:
                    yield RunEvent(
                        type=RunEventType.RUN_CONTENT,
                        extra_data={"metrics": metrics.to_dict()},
                    )
        except Exception:
            pass

        # Clean up callbacks
        try:
            if _on_stream_event and _has_streaming:
                agent.stream_emitter.remove_callback(_on_stream_event)
        except Exception:
            pass

        # Restore previous llm_content callback (or remove ours)
        try:
            from praisonaiagents.main import sync_display_callbacks

            if _prev_llm_content_cb is not None:
                sync_display_callbacks["llm_content"] = _prev_llm_content_cb
            else:
                sync_display_callbacks.pop("llm_content", None)
        except Exception:
            pass

        yield RunEvent(
            type=RunEventType.RUN_COMPLETED,
            content=full_response,
            agent_name=getattr(agent, "name", agent_name),
        )

        # Auto-store conversation turn to memory for long-term recall
        if hasattr(agent, "memory") and agent.memory and hasattr(agent, "store_memory"):
            try:
                summary = f"User: {message}\nAssistant: {full_response[:500]}"
                await asyncio.to_thread(agent.store_memory, summary)
            except Exception:
                pass  # Memory store failures should not break chat

        # Auto-track usage for analytics (Gap 8 — bridges to usage feature)
        try:
            from praisonaiui.features.chat import current_run_id
            from praisonaiui.features.usage import track_usage

            agent_model = getattr(agent, "llm", "unknown")
            input_tokens = output_tokens = 0
            try:
                from praisonaiagents.telemetry.token_collector import _token_collector

                recent = _token_collector.get_recent_interactions(1)
                if recent:
                    metrics = recent[-1].get("metrics") or {}
                    input_tokens = int(metrics.get("input_tokens", 0))
                    output_tokens = int(metrics.get("output_tokens", 0))
            except ImportError:
                pass
            if not input_tokens and not output_tokens:
                input_tokens = max(1, len(message) // 4)
                output_tokens = max(1, len(full_response) // 4)
            track_usage(
                model=str(agent_model),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                session_id=session_id or "unknown",
                agent_name=getattr(agent, "name", agent_name or "unknown"),
                run_id=current_run_id.get(),
            )
        except (ImportError, Exception):
            pass  # Usage tracking failures should not break chat

    async def list_agents(self) -> List[Dict[str, Any]]:
        """List agents from both the UI registry and configured agents."""
        from praisonaiui.server import _agents

        agents = [
            {"name": info["name"], "created_at": info.get("created_at")}
            for info in _agents.values()
        ]
        # Add configured agents
        for a in self._agents:
            name = getattr(a, "name", "Unknown")
            if not any(ag["name"] == name for ag in agents):
                agents.append({"name": name})
        if self._agent:
            name = getattr(self._agent, "name", "Default")
            if not any(ag["name"] == name for ag in agents):
                agents.append({"name": name})
        return agents

    async def health(self) -> Dict[str, Any]:
        """Health check with PraisonAI backend info."""
        info: Dict[str, Any] = {
            "status": "ok",
            "provider": "PraisonAIProvider",
            "api_key": api_key_state(),
        }
        try:
            import praisonaiagents

            info["praisonai_agents"] = True
            info["praisonai_version"] = getattr(praisonaiagents, "__version__", "unknown")
        except ImportError:
            info["praisonai_agents"] = False
        return info
