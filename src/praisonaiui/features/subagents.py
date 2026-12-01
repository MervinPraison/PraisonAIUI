"""Subagent orchestration & tree view feature (background-by-default).

Tracks subagent hierarchy, lifecycle, background/foreground execution, and
direct follow-up messaging so main agents stay unblocked (Claude Code parity).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ._base import BaseFeatureProtocol

logger = logging.getLogger(__name__)
SubagentRunner = Callable[[Dict[str, Any], str], Awaitable[str]]


async def _default_provider_runner(record: Dict[str, Any], prompt: str) -> str:
    """Execute a subagent prompt via the active PraisonAIUI provider."""
    from praisonaiui.server import get_provider

    provider = get_provider()
    tokens: List[str] = []
    final_content = ""
    error_msg = ""
    sub_session = f"{record['session_id']}:sub:{record['id']}"
    agent_name = record.get("agent") or record.get("child") or None
    async for ev in provider.run(prompt, session_id=sub_session, agent_name=agent_name):
        ename = getattr(getattr(ev, "type", None), "value", str(getattr(ev, "type", "") or ""))
        if ename == "run_content" and getattr(ev, "token", None):
            tokens.append(str(ev.token))
        elif ename == "run_completed" and getattr(ev, "content", None):
            final_content = str(ev.content)
        elif ename == "run_error":
            error_msg = str(getattr(ev, "error", None) or "Provider error")
    if error_msg and not (final_content or tokens):
        raise RuntimeError(error_msg)
    return (final_content or "".join(tokens)).strip()


class SubagentProtocol:
    """Protocol for subagent tracking and background execution."""

    def get_tree(self, session_id: str) -> Dict[str, Any]: ...
    def register_spawn(self, parent_agent: str, child_agent: str, session_id: str) -> str: ...


class SubagentManager(SubagentProtocol):
    """Tracks agent-subagent relationships and runs background/foreground subagents."""

    def __init__(self, *, default_mode: str = "background") -> None:
        if default_mode not in ("background", "foreground"):
            raise ValueError("default_mode must be 'background' or 'foreground'")
        self.default_mode = default_mode
        self._spawns: List[Dict[str, Any]] = []
        self._by_id: Dict[str, Dict[str, Any]] = {}
        self._tasks: Dict[str, set] = {}
        self._locks: Dict[str, asyncio.Lock] = {}

    def _public(self, rec: Dict[str, Any], *, include_messages: bool = False) -> Dict[str, Any]:
        out = {k: v for k, v in rec.items() if k != "messages"}
        out["message_count"] = len(rec.get("messages", []))
        if include_messages:
            out["messages"] = list(rec.get("messages", []))
        return out

    def register_spawn(
        self,
        parent_agent: str,
        child_agent: str,
        session_id: str,
        *,
        task: str = "",
        background: Optional[bool] = None,
        status: str = "running",
        spawn_id: Optional[str] = None,
        agent: Optional[str] = None,
    ) -> str:
        use_bg = (self.default_mode == "background") if background is None else bool(background)
        now = time.time()
        sid = spawn_id or f"{parent_agent}->{child_agent}:{len(self._spawns)}"
        rec: Dict[str, Any] = {
            "id": sid, "parent": parent_agent, "child": child_agent,
            "agent": agent or child_agent, "session_id": session_id, "task": task,
            "mode": "background" if use_bg else "foreground", "background": use_bg,
            "timestamp": now, "created_at": now, "updated_at": now, "completed_at": None,
            "status": status, "output": "", "error": "", "messages": [],
        }
        self._spawns.append(rec)
        self._by_id[sid] = rec
        return sid

    def complete(self, subagent_id: str, output: str = "") -> Optional[Dict[str, Any]]:
        rec = self._by_id.get(subagent_id)
        if rec is None:
            return None
        now = time.time()
        rec.update(status="completed", output=output, error="", updated_at=now, completed_at=now)
        return self._public(rec, include_messages=True)

    def fail(self, subagent_id: str, error: str = "") -> Optional[Dict[str, Any]]:
        rec = self._by_id.get(subagent_id)
        if rec is None:
            return None
        now = time.time()
        rec.update(status="failed", error=error, updated_at=now, completed_at=now)
        return self._public(rec, include_messages=True)

    def cancel(self, subagent_id: str) -> Optional[Dict[str, Any]]:
        rec = self._by_id.get(subagent_id)
        if rec is None:
            return None
        for task in self._tasks.pop(subagent_id, set()):
            if not task.done():
                task.cancel()
        if rec["status"] == "running":
            now = time.time()
            rec.update(status="cancelled", updated_at=now, completed_at=now)
        return self._public(rec, include_messages=True)

    def _track(self, sid: str, task: "asyncio.Task[Any]") -> None:
        tasks = self._tasks.setdefault(sid, set())
        tasks.add(task)

        def _done(t: "asyncio.Task[Any]") -> None:
            remaining = self._tasks.get(sid)
            if remaining is not None:
                remaining.discard(t)
                if not remaining:
                    self._tasks.pop(sid, None)

        task.add_done_callback(_done)

    def _build_turn_prompt(self, rec: Dict[str, Any], prompt: str) -> str:
        prior = [
            f"{m.get('role', 'user')}: {str(m.get('content', '')).strip()}"
            for m in rec.get("messages", [])[:-1][-8:]
            if str(m.get("content", "")).strip()
        ]
        if not prior:
            return prompt
        return "Previous subagent conversation:\n" + "\n".join(prior) + f"\n\nLatest instruction:\n{prompt}"

    async def _run_turn(self, rec: Dict[str, Any], prompt: str, *, runner: Optional[SubagentRunner] = None) -> None:
        lock = self._locks.setdefault(rec["id"], asyncio.Lock())
        exec_fn = runner or _default_provider_runner
        async with lock:
            rec.update(status="running", error="", updated_at=time.time())
            try:
                reply = await exec_fn(rec, self._build_turn_prompt(rec, prompt))
                now = time.time()
                rec["messages"].append({"role": "assistant", "content": reply, "sender": rec["child"], "timestamp": now})
                rec.update(output=reply, status="completed", updated_at=now, completed_at=now)
            except asyncio.CancelledError:
                now = time.time()
                rec.update(status="cancelled", updated_at=now, completed_at=now)
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("Subagent %s failed: %s", rec["id"], type(exc).__name__)
                now = time.time()
                rec.update(status="failed", error=f"Subagent execution failed: {type(exc).__name__}", updated_at=now, completed_at=now)

    async def spawn(
        self,
        task: str,
        *,
        session_id: str = "default",
        parent_agent: str = "main",
        child_agent: str = "subagent",
        background: Optional[bool] = None,
        agent: Optional[str] = None,
        sender: Optional[str] = None,
        runner: Optional[SubagentRunner] = None,
    ) -> Dict[str, Any]:
        """Spawn a subagent in background (default) or foreground mode."""
        clean_task = (task or "").strip()
        if not clean_task:
            raise ValueError("task must not be empty")
        use_bg = (self.default_mode == "background") if background is None else bool(background)
        sub_id = f"sub_{uuid.uuid4().hex[:10]}"
        self.register_spawn(
            parent_agent=parent_agent or "main", child_agent=child_agent or "subagent",
            session_id=session_id or "default", task=clean_task, background=use_bg,
            status="running", spawn_id=sub_id, agent=agent or child_agent or "subagent",
        )
        rec = self._by_id[sub_id]
        rec["messages"].append({"role": "user", "content": clean_task, "sender": sender or parent_agent or "main", "timestamp": rec["created_at"]})
        if use_bg:
            self._track(sub_id, asyncio.create_task(self._run_turn(rec, clean_task, runner=runner), name=f"aiui-subagent-{sub_id}"))
            return self._public(rec, include_messages=True)
        await self._run_turn(rec, clean_task, runner=runner)
        return self._public(rec, include_messages=True)

    async def send_message(
        self,
        subagent_id: str,
        content: str,
        *,
        sender: str = "main",
        run: bool = True,
        background: Optional[bool] = None,
        runner: Optional[SubagentRunner] = None,
    ) -> Dict[str, Any]:
        """Send a follow-up message directly to an existing subagent."""
        rec = self._by_id.get(subagent_id)
        if rec is None:
            raise KeyError(f"Subagent {subagent_id!r} not found")
        clean = (content or "").strip()
        if not clean:
            raise ValueError("content must not be empty")
        now = time.time()
        rec["messages"].append({"role": "user", "content": clean, "sender": sender or "main", "timestamp": now})
        rec["updated_at"] = now
        if not run:
            return self._public(rec, include_messages=True)
        use_bg = bool(rec.get("background", True)) if background is None else bool(background)
        if use_bg:
            rec["status"] = "running"
            self._track(subagent_id, asyncio.create_task(self._run_turn(rec, clean, runner=runner), name=f"aiui-subagent-{subagent_id}-msg"))
            return self._public(rec, include_messages=True)
        await self._run_turn(rec, clean, runner=runner)
        return self._public(rec, include_messages=True)

    def get(self, subagent_id: str, *, include_messages: bool = True) -> Optional[Dict[str, Any]]:
        rec = self._by_id.get(subagent_id)
        return None if rec is None else self._public(rec, include_messages=include_messages)

    def list_for_session(self, session_id: Optional[str] = None, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
        items = self._spawns
        if session_id:
            items = [s for s in items if s["session_id"] == session_id]
        if status:
            items = [s for s in items if s["status"] == status]
        return [self._public(s) for s in items]

    def summary(self, session_id: Optional[str] = None) -> Dict[str, int]:
        items = self._spawns if not session_id else [s for s in self._spawns if s["session_id"] == session_id]
        counts = {"running": 0, "completed": 0, "failed": 0, "cancelled": 0, "total": len(items)}
        for item in items:
            if item.get("status") in counts:
                counts[item["status"]] += 1
        return counts

    def get_tree(self, session_id: str) -> Dict[str, Any]:
        session_spawns = [s for s in self._spawns if s["session_id"] == session_id]
        roots = {s["parent"] for s in session_spawns} - {s["child"] for s in session_spawns}
        children: Dict[str, List[str]] = {}
        for s in session_spawns:
            children.setdefault(s["parent"], []).append(s["child"])

        def build_node(name: str) -> Dict[str, Any]:
            return {"name": name, "children": [build_node(c) for c in children.get(name, [])]}

        stats = self.summary(session_id)
        return {
            "session_id": session_id,
            "roots": [build_node(r) for r in sorted(roots)],
            "total_spawns": len(session_spawns),
            "running_count": stats["running"],
            "summary": stats,
            "subagents": [self._public(s) for s in session_spawns],
        }

    def list_all(self) -> List[Dict[str, Any]]:
        return [self._public(s) for s in self._spawns]


_subagent_manager: Optional[SubagentManager] = None
_handoff_subscription_attempted = False


def _subscribe_sdk_handoff_hooks(mgr: SubagentManager) -> None:
    """Subscribe to SDK subagent lifecycle hooks when available."""
    global _handoff_subscription_attempted
    if _handoff_subscription_attempted:
        return
    _handoff_subscription_attempted = True
    try:
        from praisonaiagents.hooks import add_hook

        def _on_handoff(event: Any) -> None:
            payload = event if isinstance(event, dict) else {}
            parent = payload.get("parent_agent") or payload.get("from_agent") or "parent"
            child = payload.get("child_agent") or payload.get("to_agent") or "child"
            session_id = payload.get("session_id") or "default"
            mgr.register_spawn(str(parent), str(child), str(session_id))

        add_hook("handoff", _on_handoff)

        def _on_subagent_stop(event: Any) -> None:
            payload = event if isinstance(event, dict) else (event.to_dict() if hasattr(event, "to_dict") else {})
            agent_name = str(payload.get("agent_name") or "subagent")
            success = bool(payload.get("success", True))
            output, error = str(payload.get("output") or ""), str(payload.get("error") or "")
            for rec in reversed(mgr._spawns):
                if rec["child"] == agent_name and rec["status"] == "running" and rec["id"] not in mgr._locks and rec["id"] not in mgr._tasks:
                    mgr.complete(rec["id"], output=output) if success else mgr.fail(rec["id"], error=error or "subagent failed")
                    return
            sid = mgr.register_spawn("main", agent_name, str(payload.get("session_id") or "default"), task=str(payload.get("task") or ""))
            mgr.complete(sid, output=output) if success else mgr.fail(sid, error=error or "subagent failed")

        add_hook("subagent_stop", _on_subagent_stop)
    except Exception:
        logger.debug("SDK subagent hooks unavailable for subagent tracking")


def get_subagent_manager() -> SubagentManager:
    global _subagent_manager
    if _subagent_manager is None:
        _subagent_manager = SubagentManager()
        _subscribe_sdk_handoff_hooks(_subagent_manager)
    return _subagent_manager


def _parse_background_flag(body: Dict[str, Any], default: Optional[bool] = None) -> Optional[bool]:
    if "background" in body and body["background"] is not None:
        return bool(body["background"])
    mode = str(body.get("mode") or "").strip().lower()
    return True if mode == "background" else (False if mode == "foreground" else default)


async def _subagent_list(request: Request) -> JSONResponse:
    mgr = get_subagent_manager()
    sid = request.query_params.get("session_id") or None
    items = mgr.list_for_session(session_id=sid, status=request.query_params.get("status") or None)
    stats = mgr.summary(session_id=sid)
    return JSONResponse({"spawns": items, "subagents": items, "running_count": stats["running"], "summary": stats, "default_mode": mgr.default_mode})


async def _subagent_spawn(request: Request) -> JSONResponse:
    mgr = get_subagent_manager()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if not isinstance(body, dict) or not str(body.get("task") or "").strip():
        return JSONResponse({"error": "task is required"}, status_code=400)
    sid = str(body.get("session_id") or "default").strip() or "default"
    rec = await mgr.spawn(
        str(body["task"]).strip(),
        session_id=sid,
        parent_agent=str(body.get("parent_agent") or "main").strip() or "main",
        child_agent=str(body.get("child_agent") or body.get("agent_name") or body.get("name") or "subagent").strip() or "subagent",
        background=_parse_background_flag(body, default=None),
        agent=str(body.get("agent") or "").strip() or None,
        sender=str(body.get("sender") or "").strip() or None,
    )
    code = 202 if rec.get("background") and rec.get("status") == "running" else 200
    return JSONResponse({"subagent": rec, "running_count": mgr.summary(sid)["running"]}, status_code=code)


async def _subagent_get(request: Request) -> JSONResponse:
    rec = get_subagent_manager().get(request.path_params.get("subagent_id", ""), include_messages=True)
    return JSONResponse({"error": "Subagent not found"}, status_code=404) if rec is None else JSONResponse({"subagent": rec})


async def _subagent_send_message(request: Request) -> JSONResponse:
    mgr = get_subagent_manager()
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    if not isinstance(body, dict) or not str(body.get("content") or body.get("message") or "").strip():
        return JSONResponse({"error": "content is required"}, status_code=400)
    should_run = bool(body.get("run", True))
    try:
        rec = await mgr.send_message(
            request.path_params.get("subagent_id", ""),
            str(body.get("content") or body.get("message")).strip(),
            sender=str(body.get("sender") or "main").strip() or "main",
            run=should_run,
            background=_parse_background_flag(body, default=None),
        )
    except KeyError:
        return JSONResponse({"error": "Subagent not found"}, status_code=404)
    return JSONResponse({"subagent": rec}, status_code=202 if should_run and rec.get("status") == "running" else 200)


async def _subagent_cancel(request: Request) -> JSONResponse:
    rec = get_subagent_manager().cancel(request.path_params.get("subagent_id", ""))
    return JSONResponse({"error": "Subagent not found"}, status_code=404) if rec is None else JSONResponse({"subagent": rec})


async def _subagent_tree(request: Request) -> JSONResponse:
    return JSONResponse(get_subagent_manager().get_tree(request.path_params.get("session_id", "")))


class SubagentsFeature(BaseFeatureProtocol):
    """Subagent orchestration & tree view — background-by-default subagents."""

    feature_name = "subagents"
    feature_description = "Background/foreground subagent spawning, messaging, and hierarchy tracking"

    @property
    def name(self) -> str:
        return self.feature_name

    @property
    def description(self) -> str:
        return self.feature_description

    def routes(self) -> List[Route]:
        return [
            Route("/api/subagents", _subagent_list, methods=["GET"]),
            Route("/api/subagents", _subagent_spawn, methods=["POST"]),
            Route("/api/subagents/item/{subagent_id}", _subagent_get, methods=["GET"]),
            Route("/api/subagents/item/{subagent_id}/messages", _subagent_send_message, methods=["POST"]),
            Route("/api/subagents/item/{subagent_id}/cancel", _subagent_cancel, methods=["POST"]),
            Route("/api/subagents/{session_id}", _subagent_tree, methods=["GET"]),
        ]


PraisonAISubagents = SubagentsFeature
