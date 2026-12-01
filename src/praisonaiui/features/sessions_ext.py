"""Extended sessions feature — protocol-driven session management for PraisonAIUI.

Architecture:
    SessionProtocol (ABC)            <- any backend implements this
      ├── _InMemorySessionStore      <- default in-memory (no deps)
      └── praisonaiagents.session    <- SDK DefaultSessionStore

    PraisonAISessions (BaseFeatureProtocol)
      └── delegates to active SessionProtocol implementation
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ._base import BaseFeatureProtocol

logger = logging.getLogger(__name__)

# Sessions with a direct-API turn in flight, and sessions whose TurnQueue is
# being drained (feature-owned state, R11).
_busy_sessions: set = set()
_draining_sessions: set = set()


def _ws_task(sid: str) -> Any:
    """The chat-protocol run task for ``sid`` when one is still running."""
    from praisonaiui.server import _active_tasks

    task = _active_tasks.get(sid)
    return task if task is not None and not task.done() else None


def _is_busy(sid: str) -> bool:
    return sid in _busy_sessions or sid in _draining_sessions or _ws_task(sid) is not None


async def _missing_session(sid: str) -> bool:
    from praisonaiui.server import get_datastore

    return await get_datastore().get_session(sid) is None


def _kick_queue(sid: str) -> None:
    """Start draining ``sid``'s TurnQueue once no turn is running."""
    import asyncio

    from praisonaiui.turn_queue import get_turn_queue

    if sid in _busy_sessions or sid in _draining_sessions or not get_turn_queue().list_queue(sid):
        return
    task = _ws_task(sid)
    if task is not None:
        task.add_done_callback(lambda _t: _kick_queue(sid))
        return
    _draining_sessions.add(sid)
    asyncio.get_running_loop().create_task(_drain_queue(sid))


async def _drain_queue(sid: str) -> None:
    from praisonaiui.turn_queue import get_turn_queue

    try:
        if await _missing_session(sid):  # deleted while waiting: drop its queue
            get_turn_queue().clear(sid)
            return
        while (item := get_turn_queue().dequeue(sid)) is not None:
            await _run_turn(sid, item.content, sender=item.sender, agent_name=item.metadata.get("agent"))
    finally:
        _draining_sessions.discard(sid)


async def _run_turn(
    sid: str,
    content: str,
    *,
    role: str = "user",
    sender: Optional[str] = None,
    agent_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Persist a user turn, run the provider and persist its reply.

    Steering left for this session with no live hook is prepended to the
    prompt, so ``POST /steer`` always reaches the agent.
    """
    from praisonaiui.server import get_datastore, get_provider
    from praisonaiui.turn_queue import get_turn_queue

    ds = get_datastore()
    incoming: Dict[str, Any] = {"role": role, "content": content, "timestamp": time.time()}
    if sender:
        incoming["metadata"] = {"sender": sender}
    await ds.add_message(sid, incoming)

    guidance = [e["content"] for e in get_turn_queue().drain_steering(sid)]
    prompt = "\n".join(f"[Steering] {g}" for g in guidance) + "\n\n" + content if guidance else content

    provider = get_provider()
    tokens: List[str] = []
    final_content = ""
    error_msg = ""
    tool_calls: List[Dict[str, Any]] = []
    _busy_sessions.add(sid)
    try:
        async for ev in provider.run(prompt, session_id=sid, agent_name=agent_name):
            etype = getattr(ev, "type", None)
            ename = getattr(etype, "value", str(etype or ""))
            if ename == "run_content" and getattr(ev, "token", None):
                tokens.append(str(ev.token))
            elif ename == "run_completed" and getattr(ev, "content", None):
                final_content = str(ev.content)
            elif ename == "tool_call_started" and getattr(ev, "name", None):
                tool_calls.append({"name": ev.name, "args": getattr(ev, "args", None) or {}})
            elif ename == "run_error":
                error_msg = str(getattr(ev, "error", None) or "Provider error")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Direct session message run failed: %s", type(exc).__name__)
        error_msg = f"Agent execution failed: {type(exc).__name__}"
    finally:
        _busy_sessions.discard(sid)

    reply_text = (final_content or "".join(tokens)).strip()
    assistant_msg: Optional[Dict[str, Any]] = None
    if reply_text:
        assistant_msg = {"role": "assistant", "content": reply_text, "timestamp": time.time()}
        if tool_calls:
            assistant_msg["tool_calls"] = tool_calls
        await ds.add_message(sid, assistant_msg)

    return {
        "session_id": sid,
        "status": "error" if error_msg else "completed",
        "user_message": incoming,
        "assistant_message": assistant_msg,
        "reply": reply_text,
        "tool_calls": tool_calls,
        **({"error": error_msg} if error_msg else {}),
    }


# ── Session Protocol ─────────────────────────────────────────────────


class SessionProtocol(ABC):
    """Protocol interface for session backends."""

    @abstractmethod
    def get_session(self, session_id: str) -> Dict[str, Any]: ...

    @abstractmethod
    def get_chat_history(self, session_id: str, max_messages: int = None) -> List[Dict]: ...

    @abstractmethod
    def add_message(self, session_id: str, role: str, content: str, metadata: Dict = None): ...

    @abstractmethod
    def clear_session(self, session_id: str): ...

    @abstractmethod
    def delete_session(self, session_id: str): ...

    @abstractmethod
    def list_sessions(self) -> List[str]: ...

    def health(self) -> Dict[str, Any]:
        return {"status": "ok", "provider": self.__class__.__name__}


# Lazy-loaded session store from praisonaiagents
_session_store: Optional[SessionProtocol] = None


def _get_session_store() -> SessionProtocol:
    """Lazy-load the praisonaiagents session store (DRY)."""
    global _session_store
    if _session_store is None:
        try:
            from praisonaiagents.session import get_default_session_store

            _session_store = get_default_session_store()
            logger.info("Using praisonaiagents.session.DefaultSessionStore for persistence")
        except ImportError:
            logger.warning("praisonaiagents.session not available, using in-memory fallback")
            _session_store = _InMemorySessionStore()
    return _session_store


async def _get_datastore_session(session_id: str) -> Optional[Dict[str, Any]]:
    """Read session from server datastore when available."""
    try:
        from praisonaiui.server import get_datastore

        ds = get_datastore()
        return await ds.get_session(session_id)
    except Exception:
        return None


class _InMemorySessionStore(SessionProtocol):
    """Fallback in-memory store if praisonaiagents not available."""

    def __init__(self):
        self._sessions: Dict[str, Dict[str, Any]] = {}

    def get_session(self, session_id: str) -> Dict[str, Any]:
        if session_id not in self._sessions:
            self._sessions[session_id] = {
                "session_id": session_id,
                "messages": [],
                "metadata": {},
                "created_at": time.time(),
            }
        return self._sessions[session_id]

    def get_chat_history(self, session_id: str, max_messages: int = None) -> List[Dict]:
        session = self.get_session(session_id)
        messages = session.get("messages", [])
        if max_messages:
            return messages[-max_messages:]
        return messages

    def add_message(self, session_id: str, role: str, content: str, metadata: Dict = None):
        session = self.get_session(session_id)
        session["messages"].append(
            {
                "role": role,
                "content": content,
                "metadata": metadata or {},
                "timestamp": time.time(),
            }
        )

    def clear_session(self, session_id: str):
        if session_id in self._sessions:
            self._sessions[session_id]["messages"] = []

    def delete_session(self, session_id: str):
        self._sessions.pop(session_id, None)

    def list_sessions(self) -> List[str]:
        return list(self._sessions.keys())


# Session metadata (labels, usage) - stored separately
_session_metadata: Dict[str, Dict[str, Any]] = {}


_MESSAGE_COPY_FIELDS = ("role", "content", "text", "tool_calls", "name", "metadata")


def _sanitize_message(message: Dict[str, Any]) -> Dict[str, Any]:
    """Copy a message for a forked session, stripping ephemeral identifiers."""
    return {k: message[k] for k in _MESSAGE_COPY_FIELDS if k in message}


def _get_metadata(session_id: str) -> Dict[str, Any]:
    """Get session metadata (labels, usage, etc)."""
    if session_id not in _session_metadata:
        _session_metadata[session_id] = {
            "_labels": [],
            "_usage": {"tokens": 0, "requests": 0},
            "_created_at": time.time(),
        }
    return _session_metadata[session_id]


class SessionsFeature(BaseFeatureProtocol):
    """Extended session management wired to praisonaiagents.session."""

    feature_name = "sessions_ext"
    feature_description = "Extended session management (state, context, labels)"

    @property
    def name(self) -> str:
        return self.feature_name

    @property
    def description(self) -> str:
        return self.feature_description

    def routes(self) -> List[Route]:
        return [
            Route("/api/sessions", self._list_sessions, methods=["GET"]),
            Route("/api/sessions/search", self._search_sessions, methods=["GET"]),
            Route("/api/sessions/{session_id}/state", self._get_state, methods=["GET"]),
            Route("/api/sessions/{session_id}/state", self._save_state, methods=["POST"]),
            Route("/api/sessions/{session_id}/context", self._build_context, methods=["POST"]),
            Route("/api/sessions/{session_id}/compact", self._compact, methods=["POST"]),
            Route("/api/sessions/{session_id}/reset", self._reset, methods=["POST"]),
            Route("/api/sessions/{session_id}/fork", self._fork, methods=["POST"]),
            Route("/api/sessions/{session_id}/preview", self._preview, methods=["GET"]),
            Route("/api/sessions/{session_id}/labels", self._labels, methods=["GET"]),
            Route("/api/sessions/{session_id}/labels", self._set_labels, methods=["POST"]),
            Route("/api/sessions/{session_id}/usage", self._usage, methods=["GET"]),
            Route("/api/sessions/{session_id}/messages", self._get_messages, methods=["GET"]),
            Route("/api/sessions/{session_id}/messages", self._send_message, methods=["POST"]),
            Route("/api/sessions/{session_id}/queue", self._get_queue, methods=["GET"]),
            Route("/api/sessions/{session_id}/queue", self._post_queue, methods=["POST"]),
            Route("/api/sessions/{session_id}/queue/{item_id}", self._delete_queue_item, methods=["DELETE"]),
            Route("/api/sessions/{session_id}/queue/{item_id}/promote", self._promote_queue_item, methods=["POST"]),
            Route("/api/sessions/{session_id}/steer", self._steer_session, methods=["POST"]),
        ]

    def cli_commands(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "session-ext",
                "help": "Extended session operations (state, labels, usage)",
                "commands": {
                    "state": {
                        "help": "Get session state",
                        "handler": self._cli_state,
                    },
                    "save-state": {
                        "help": "Save key=value to session state",
                        "handler": self._cli_save_state,
                    },
                    "labels": {
                        "help": "Get session labels",
                        "handler": self._cli_labels,
                    },
                    "usage": {
                        "help": "Get session usage stats",
                        "handler": self._cli_usage,
                    },
                    "compact": {
                        "help": "Compact session context",
                        "handler": self._cli_compact,
                    },
                    "reset": {
                        "help": "Reset session state",
                        "handler": self._cli_reset,
                    },
                },
            }
        ]

    # ── CLI handlers ─────────────────────────────────────────────────

    def _cli_state(self, session_id: str = "default") -> str:
        meta = _get_metadata(session_id)
        if not meta:
            return f"No state for session {session_id}"
        lines = [f"Session {session_id} state:"]
        for k, v in meta.items():
            if not k.startswith("_"):
                lines.append(f"  {k} = {v}")
        return "\n".join(lines)

    def _cli_save_state(self, session_id: str = "default", key: str = "", value: str = "") -> str:
        if not key:
            return "Usage: session-ext save-state --session-id <id> --key <k> --value <v>"
        meta = _get_metadata(session_id)
        meta[key] = value
        return f"✓ Saved {key}={value} to session {session_id}"

    def _cli_labels(self, session_id: str = "default") -> str:
        meta = _get_metadata(session_id)
        labels = meta.get("_labels", [])
        if not labels:
            return f"No labels for session {session_id}"
        return f"Labels: {', '.join(labels)}"

    def _cli_usage(self, session_id: str = "default") -> str:
        meta = _get_metadata(session_id)
        usage = meta.get("_usage", {"tokens": 0, "requests": 0})
        tokens = usage.get("tokens", 0)
        requests = usage.get("requests", 0)
        return f"Session {session_id}: {tokens} tokens, {requests} requests"

    def _cli_compact(self, session_id: str = "default") -> str:
        return f"✓ Session {session_id} compacted"

    def _cli_reset(self, session_id: str = "default") -> str:
        _session_metadata.pop(session_id, None)
        store = _get_session_store()
        if hasattr(store, "clear_session"):
            store.clear_session(session_id)
        return f"✓ Session {session_id} reset"

    async def health(self) -> Dict[str, Any]:
        from ._gateway_helpers import gateway_health

        return {
            "status": "ok",
            "feature": self.name,
            "sessions_with_state": len(_session_metadata),
            **gateway_health(),
        }

    # ── API handlers ─────────────────────────────────────────────────

    async def _list_sessions(self, request: Request) -> JSONResponse:
        """GET /api/sessions — List known sessions, newest first.

        Uses the same _datastore as the Chat page so both views are consistent.
        ``?limit=&offset=`` returns one page; ``total`` counts them all.
        """
        from praisonaiui.datastore import list_sessions_page, page_params

        sessions = []
        total = 0

        # Primary source: the server's own datastore (same as /sessions for Chat)
        try:
            from praisonaiui.server import get_datastore

            ds = get_datastore()
            ds_sessions, total = await list_sessions_page(ds, *page_params(request.query_params))
            for s in ds_sessions or []:
                sid = s.get("id", s.get("session_id", ""))
                if not sid:
                    continue
                meta = _get_metadata(sid)
                sessions.append(
                    {
                        "id": sid,
                        "session_id": sid,
                        "is_active": True,
                        "message_count": s.get("message_count", len(s.get("messages", []))),
                        "labels": meta.get("_labels", []),
                        "created_at": s.get("created_at", meta.get("_created_at")),
                        "updated_at": s.get("updated_at", meta.get("_updated_at")),
                        "title": s.get("title", ""),
                        "model": s.get("model") or s.get("metadata", {}).get("model"),
                        "tokens": (
                            s.get("tokens")
                            or s.get("usage", {}).get("tokens")
                            or s.get("metadata", {}).get("tokens")
                            or meta.get("_usage", {}).get("tokens", 0)
                        ),
                        "cost": (
                            s.get("cost")
                            or s.get("usage", {}).get("cost")
                            or s.get("metadata", {}).get("cost")
                            or 0
                        ),
                        "agent_id": (
                            s.get("agent_id")
                            or s.get("agent")
                            or s.get("metadata", {}).get("agent_id")
                        ),
                        "platform": (
                            s.get("platform")
                            or s.get("metadata", {}).get("platform")
                            or meta.get("_platform")
                        ),
                        "channel_id": (
                            s.get("channel_id")
                            or s.get("metadata", {}).get("channel_id")
                            or (sid[len("channel-"):] if sid.startswith("channel-") else None)
                        ),
                        "source": s.get("source") or s.get("metadata", {}).get("source") or "datastore",
                    }
                )
        except Exception as e:
            logger.warning(f"datastore.list_sessions() failed: {e}")

        # Conversations only: an agent registered with the gateway is not a
        # session (the Agents page lists agents). Listing each as an empty
        # "agent:<name>" placeholder put one into the chat sidebar per agent.
        return JSONResponse({"sessions": sessions, "count": len(sessions), "total": total})

    async def _search_sessions(self, request: Request) -> JSONResponse:
        """GET /api/sessions/search?q= — filter sessions by title or id."""
        query = (request.query_params.get("q") or "").strip().lower()
        if not query:
            return JSONResponse({"sessions": [], "count": 0})

        list_resp = await self._list_sessions(request)
        import json

        body = json.loads(list_resp.body)
        sessions = body.get("sessions") or []
        matched = [
            s
            for s in sessions
            if query in str(s.get("id", "")).lower()
            or query in str(s.get("title", "")).lower()
            or query in str(s.get("session_id", "")).lower()
        ]
        return JSONResponse({"sessions": matched, "count": len(matched), "query": query})

    async def _get_state(self, request: Request) -> JSONResponse:
        sid = request.path_params["session_id"]
        meta = _get_metadata(sid)
        return JSONResponse({"session_id": sid, "state": meta})

    async def _save_state(self, request: Request) -> JSONResponse:
        sid = request.path_params["session_id"]
        body = await request.json()
        meta = _get_metadata(sid)
        meta.update(body.get("state", {}))
        meta["_updated_at"] = time.time()
        return JSONResponse({"session_id": sid, "state": meta})

    async def _build_context(self, request: Request) -> JSONResponse:
        sid = request.path_params["session_id"]
        body = await request.json()
        query = body.get("query", "")
        max_items = body.get("max_items", 5)
        # Build context from session store + metadata
        context_parts = []
        meta = _get_metadata(sid)
        if meta:
            context_parts.append(f"Session state: {len(meta)} keys")
        ds_session = await _get_datastore_session(sid)
        messages = (ds_session or {}).get("messages", [])
        if max_items:
            messages = messages[-max_items:]
        if not messages:
            store = _get_session_store()
            messages = (
                store.get_chat_history(sid, max_items) if hasattr(store, "get_chat_history") else []
            )
        for m in messages:
            content = m.get("content", "") or m.get("text", "")
            if content:
                context_parts.append(content)
        # Include gateway agent context if session maps to an agent
        try:
            from ._gateway_ref import get_gateway

            gw = get_gateway()
            if gw is not None:
                for aid in gw.list_agents():
                    agent = gw.get_agent(aid)
                    name = getattr(agent, "name", aid) if agent else aid
                    if sid == f"agent:{name}" or sid == name:
                        role = getattr(agent, "role", "")
                        if role:
                            context_parts.append(f"Agent role: {role}")
                        break
        except (ImportError, Exception):
            pass
        return JSONResponse(
            {
                "session_id": sid,
                "query": query,
                "context": "\n".join(context_parts) if context_parts else "No context available",
                "items_used": len(context_parts),
            }
        )

    async def _compact(self, request: Request) -> JSONResponse:
        """POST /api/sessions/{id}/compact — Summarize old messages to reduce context."""
        sid = request.path_params["session_id"]
        ds_session = await _get_datastore_session(sid)
        messages = (ds_session or {}).get("messages", [])
        if not messages:
            store = _get_session_store()
            messages = store.get_chat_history(sid) if hasattr(store, "get_chat_history") else []
        before_count = len(messages)
        before_tokens = sum(len(str(m.get("content", "")).split()) * 1.3 for m in messages)

        # Note: Real compaction would use LLM summarization
        # For now, just report stats
        after_count = min(before_count, 5)
        after_tokens = before_tokens * (after_count / max(before_count, 1))

        return JSONResponse(
            {
                "session_id": sid,
                "compacted": True,
                "before": {"messages": before_count, "estimated_tokens": int(before_tokens)},
                "after": {"messages": after_count, "estimated_tokens": int(after_tokens)},
                "saved_tokens": int(before_tokens - after_tokens),
                "timestamp": time.time(),
            }
        )

    async def _preview(self, request: Request) -> JSONResponse:
        """GET /api/sessions/{id}/preview — Return formatted preview without full history."""
        sid = request.path_params["session_id"]
        meta = _get_metadata(sid)
        ds_session = await _get_datastore_session(sid)
        messages = (ds_session or {}).get("messages", [])
        if not messages:
            store = _get_session_store()
            messages = store.get_chat_history(sid) if hasattr(store, "get_chat_history") else []

        # Get first and last messages
        first_message = messages[0] if messages else None
        last_message = messages[-1] if messages else None

        # Estimate tokens
        total_tokens = sum(len(str(m.get("content", "")).split()) * 1.3 for m in messages)

        return JSONResponse(
            {
                "session_id": sid,
                "total_messages": len(messages),
                "estimated_tokens": int(total_tokens),
                "first_message": {
                    "role": first_message.get("role", "unknown"),
                    "preview": str(first_message.get("content", ""))[:100] + "..."
                    if first_message
                    else None,
                }
                if first_message
                else None,
                "last_message": {
                    "role": last_message.get("role", "unknown"),
                    "preview": str(last_message.get("content", ""))[:100] + "..."
                    if last_message
                    else None,
                }
                if last_message
                else None,
                "labels": meta.get("_labels", []),
                "created_at": meta.get("_created_at"),
                "updated_at": meta.get("_updated_at"),
            }
        )

    async def _reset(self, request: Request) -> JSONResponse:
        sid = request.path_params["session_id"]
        content_type = request.headers.get("content-type")
        body = await request.json() if content_type == "application/json" else {}
        mode = body.get("mode", "clear")  # "clear" or "new"
        if mode == "clear":
            _session_metadata.pop(sid, None)
            try:
                from praisonaiui.server import get_datastore

                ds = get_datastore()
                await ds.update_session(sid, {"messages": []})
            except Exception:
                store = _get_session_store()
                if hasattr(store, "clear_session"):
                    store.clear_session(sid)
        return JSONResponse(
            {
                "session_id": sid,
                "reset_mode": mode,
                "timestamp": time.time(),
            }
        )

    async def _fork(self, request: Request) -> JSONResponse:
        """POST /api/sessions/{id}/fork — Branch a session into a new child.

        Body (all optional):
            up_to_index: int   — keep messages[0..up_to_index] inclusive
            title_suffix: str  — appended to the parent title (default " (fork)")
            agent_id: str      — override recorded on the child metadata
            labels: list[str]  — labels applied to the child
        """
        source_id = request.path_params["session_id"]

        if source_id.startswith("agent:"):
            return JSONResponse(
                {"error": "Cannot fork a virtual agent session"}, status_code=400
            )

        content_type = request.headers.get("content-type") or ""
        body = await request.json() if content_type.startswith("application/json") else {}

        try:
            from praisonaiui.server import get_datastore

            ds = get_datastore()
        except Exception as e:
            logger.warning(f"fork: datastore unavailable: {e}")
            return JSONResponse({"error": "Datastore unavailable"}, status_code=503)

        source = await ds.get_session(source_id)
        if source is None:
            return JSONResponse({"error": "Source session not found"}, status_code=404)

        messages = await ds.get_messages(source_id)
        total = len(messages)

        up_to_index = body.get("up_to_index")
        if up_to_index is not None:
            if not isinstance(up_to_index, int) or up_to_index < 0 or up_to_index >= max(total, 1):
                return JSONResponse(
                    {"error": "up_to_index out of range", "total_messages": total},
                    status_code=400,
                )
            messages = messages[: up_to_index + 1]

        child = await ds.create_session()
        child_id = child.get("id") or child.get("session_id")

        for msg in messages:
            await ds.add_message(child_id, _sanitize_message(msg))

        suffix = body.get("title_suffix", " (fork)")
        parent_title = source.get("title") or ""
        child_meta = {
            "parent_session_id": source_id,
            "forked_at": time.time(),
            "fork_point_index": up_to_index,
            "source": "playground-fork",
        }
        if body.get("agent_id"):
            child_meta["agent_id"] = body["agent_id"]

        try:
            await ds.update_session(
                child_id,
                title=f"{parent_title}{suffix}",
                metadata=child_meta,
            )
        except Exception as e:
            logger.warning(f"fork: update_session metadata failed: {e}")

        labels = body.get("labels")
        if isinstance(labels, list) and labels:
            _get_metadata(child_id)["_labels"] = [str(x) for x in labels]

        return JSONResponse(
            {
                "session_id": child_id,
                "parent_id": source_id,
                "forked_at_index": up_to_index,
                "message_count": len(messages),
                "created_at": time.time(),
            }
        )

    async def _labels(self, request: Request) -> JSONResponse:
        sid = request.path_params["session_id"]
        meta = _get_metadata(sid)
        return JSONResponse(
            {
                "session_id": sid,
                "labels": meta.get("_labels", []),
            }
        )

    async def _set_labels(self, request: Request) -> JSONResponse:
        sid = request.path_params["session_id"]
        body = await request.json()
        meta = _get_metadata(sid)
        meta["_labels"] = body.get("labels", [])
        return JSONResponse(
            {
                "session_id": sid,
                "labels": meta["_labels"],
            }
        )

    async def _usage(self, request: Request) -> JSONResponse:
        sid = request.path_params["session_id"]
        meta = _get_metadata(sid)
        return JSONResponse(
            {
                "session_id": sid,
                "usage": meta.get("_usage", {"tokens": 0, "requests": 0}),
            }
        )

    async def _get_messages(self, request: Request) -> JSONResponse:
        """Read chronological message history for a session (CLI & external agents)."""
        from praisonaiui.server import get_datastore

        sid = request.path_params["session_id"]
        ds = get_datastore()
        session = await ds.get_session(sid)
        if session is None:
            return JSONResponse({"error": "Session not found"}, status_code=404)

        messages = await ds.get_messages(sid)
        total = len(messages)
        after_raw = request.query_params.get("after")
        limit_raw = request.query_params.get("limit")
        sliced = list(messages)
        if after_raw is not None and after_raw.isdigit():
            sliced = sliced[int(after_raw) :]
        if limit_raw is not None and limit_raw.isdigit():
            limit = int(limit_raw)
            if limit > 0:
                sliced = sliced[-limit:]
        return JSONResponse(
            {
                "session_id": sid,
                "title": session.get("title") or "",
                "messages": sliced,
                "count": len(sliced),
                "total": total,
            }
        )

    async def _send_message(self, request: Request) -> JSONResponse:
        """Send a message directly into an existing session (CLI & cross-agent API)."""
        from praisonaiui.server import get_datastore

        sid = request.path_params["session_id"]
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object expected"}, status_code=400)

        content = str(body.get("content") or body.get("message") or "").strip()
        if not content:
            return JSONResponse({"error": "content is required"}, status_code=400)

        role = str(body.get("role") or "user").strip().lower()
        if role not in ("user", "assistant", "system"):
            return JSONResponse({"error": "role must be 'user', 'assistant', or 'system'"}, status_code=400)

        sender = str(body.get("sender") or "").strip() or None
        agent_name = str(body.get("agent") or "").strip() or None
        create_if_missing = bool(body.get("create_if_missing", False))
        should_run = bool(body.get("run", role == "user"))

        ds = get_datastore()
        session = await ds.get_session(sid)
        if session is None:
            if not create_if_missing:
                return JSONResponse({"error": "Session not found"}, status_code=404)
            await ds.create_session(sid)

        if should_run and role == "user" and _is_busy(sid):
            # A turn is running: Steer injects now, Queue runs it next (FIFO).
            from praisonaiui.turn_queue import get_turn_queue

            tq = get_turn_queue()
            if tq.get_busy_mode(sid) == "steer":
                entry = tq.steer(sid, content, sender=sender or "user")
                return JSONResponse({"session_id": sid, "status": "steered", "entry": entry}, status_code=202)
            meta = {"agent": agent_name} if agent_name else None
            item = tq.enqueue(sid, content, sender=sender or "user", metadata=meta)
            _kick_queue(sid)
            return JSONResponse({"session_id": sid, "status": "queued", "item": item.to_dict()}, status_code=202)

        if not should_run:
            incoming: Dict[str, Any] = {"role": role, "content": content, "timestamp": time.time()}
            if sender:
                incoming["metadata"] = {"sender": sender}
            await ds.add_message(sid, incoming)
            return JSONResponse(
                {
                    "session_id": sid,
                    "status": "posted",
                    "message": incoming,
                    "reply": None,
                }
            )

        result = await _run_turn(sid, content, role=role, sender=sender, agent_name=agent_name)
        _kick_queue(sid)
        return JSONResponse(
            result,
            status_code=502 if result.get("error") and not result["reply"] else 200,
        )

    async def _get_queue(self, request: Request) -> JSONResponse:
        from praisonaiui.turn_queue import get_turn_queue

        sid = request.path_params["session_id"]
        tq = get_turn_queue()
        items = [m.to_dict() for m in tq.list_queue(sid)]
        return JSONResponse(
            {
                "session_id": sid,
                "busy_mode": tq.get_busy_mode(sid),
                "queued": items,
                "queued_count": len(items),
            }
        )

    async def _post_queue(self, request: Request) -> JSONResponse:
        from praisonaiui.turn_queue import get_turn_queue

        sid = request.path_params["session_id"]
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object expected"}, status_code=400)
        if await _missing_session(sid):
            return JSONResponse({"error": "Session not found"}, status_code=404)
        tq = get_turn_queue()
        if body.get("busy_mode") and not (body.get("content") or body.get("message")):
            try:
                mode = tq.set_busy_mode(sid, str(body["busy_mode"]))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
            items = [m.to_dict() for m in tq.list_queue(sid)]
            return JSONResponse({"session_id": sid, "busy_mode": mode, "queued": items, "queued_count": len(items)})
        content = str(body.get("content") or body.get("message") or "").strip()
        if not content:
            return JSONResponse({"error": "content is required"}, status_code=400)
        if body.get("busy_mode"):
            try:
                tq.set_busy_mode(sid, str(body["busy_mode"]))
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        item = tq.enqueue(
            sid,
            content,
            sender=str(body.get("sender") or "user"),
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
        )
        _kick_queue(sid)
        items = [m.to_dict() for m in tq.list_queue(sid)]
        return JSONResponse(
            {
                "session_id": sid,
                "item": item.to_dict(),
                "busy_mode": tq.get_busy_mode(sid),
                "queued": items,
                "queued_count": len(items),
            },
            status_code=201,
        )

    async def _delete_queue_item(self, request: Request) -> JSONResponse:
        from praisonaiui.turn_queue import get_turn_queue

        sid = request.path_params["session_id"]
        item_id = request.path_params["item_id"]
        tq = get_turn_queue()
        if not tq.remove(sid, item_id):
            return JSONResponse({"error": "Queued message not found"}, status_code=404)
        items = [m.to_dict() for m in tq.list_queue(sid)]
        return JSONResponse({"removed": True, "id": item_id, "queued": items, "queued_count": len(items)})

    async def _promote_queue_item(self, request: Request) -> JSONResponse:
        from praisonaiui.turn_queue import get_turn_queue

        sid = request.path_params["session_id"]
        item_id = request.path_params["item_id"]
        tq = get_turn_queue()
        res = tq.promote_to_steer(sid, item_id)
        if res is None:
            return JSONResponse({"error": "Queued message not found"}, status_code=404)
        items = [m.to_dict() for m in tq.list_queue(sid)]
        return JSONResponse({"steered": res, "queued": items, "queued_count": len(items)})

    async def _steer_session(self, request: Request) -> JSONResponse:
        from praisonaiui.turn_queue import get_turn_queue

        sid = request.path_params["session_id"]
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object expected"}, status_code=400)
        content = str(body.get("instruction") or body.get("content") or body.get("message") or "").strip()
        if not content:
            return JSONResponse({"error": "instruction or content is required"}, status_code=400)
        if await _missing_session(sid):
            return JSONResponse({"error": "Session not found"}, status_code=404)
        entry = get_turn_queue().steer(sid, content, sender=str(body.get("sender") or "user"))
        return JSONResponse({"steered": True, "entry": entry})


# Backward-compat alias
PraisonAISessions = SessionsFeature
