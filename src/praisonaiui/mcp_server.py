"""Zero-dependency MCP stdio server (JSON-RPC 2.0) for PraisonAIUI sessions.

Lets external agents (Claude Code, Codex, Antigravity, Cursor, or another
PraisonAI agent) list sessions, read full conversation history, and send
messages directly into any live PraisonAIUI session.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from praisonaiui.__version__ import __version__

PROTOCOL_VERSION = "2025-03-26"


def _obj_schema(properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    schema: Dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = required
    return schema


MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "aiui_health",
        "description": "Check live PraisonAIUI server health and status.",
        "inputSchema": _obj_schema({}),
    },
    {
        "name": "aiui_list_sessions",
        "description": "List chat sessions on the live PraisonAIUI server.",
        "inputSchema": _obj_schema(
            {
                "limit": {"type": "integer", "description": "Optional max sessions to return."},
                "offset": {"type": "integer", "description": "Optional pagination offset."},
            }
        ),
    },
    {
        "name": "aiui_create_session",
        "description": "Create a new chat session on the live PraisonAIUI server.",
        "inputSchema": _obj_schema({}),
    },
    {
        "name": "aiui_get_session",
        "description": "Get metadata and summary for a specific PraisonAIUI session.",
        "inputSchema": _obj_schema(
            {"session_id": {"type": "string", "description": "Session ID."}},
            required=["session_id"],
        ),
    },
    {
        "name": "aiui_get_messages",
        "description": "Read the full chronological Q&A message history of a PraisonAIUI session.",
        "inputSchema": _obj_schema(
            {
                "session_id": {"type": "string", "description": "Session ID."},
                "limit": {"type": "integer", "description": "Optional max latest messages to return."},
                "after": {"type": "integer", "description": "Optional 0-based message index offset for incremental reads."},
            },
            required=["session_id"],
        ),
    },
    {
        "name": "aiui_send_message",
        "description": (
            "Send a message directly into an existing PraisonAIUI session. "
            "When run=true (default), invokes the active agent and returns its reply; "
            "when run=false, appends a direct external-agent note without triggering an LLM run."
        ),
        "inputSchema": _obj_schema(
            {
                "session_id": {"type": "string", "description": "Target session ID."},
                "content": {"type": "string", "description": "Message text to send."},
                "run": {"type": "boolean", "description": "Trigger agent reply (default true)."},
                "role": {"type": "string", "enum": ["user", "assistant", "system"], "description": "Message role (default user)."},
                "sender": {"type": "string", "description": "Optional external agent name (e.g. claude-code, codex, antigravity)."},
                "agent": {"type": "string", "description": "Optional target agent name."},
                "create_if_missing": {"type": "boolean", "description": "Create session if it does not exist yet (default false)."},
            },
            required=["session_id", "content"],
        ),
    },
    {
        "name": "aiui_delete_session",
        "description": "Delete a PraisonAIUI chat session.",
        "inputSchema": _obj_schema(
            {"session_id": {"type": "string", "description": "Session ID."}},
            required=["session_id"],
        ),
    },
    {
        "name": "aiui_list_subagents",
        "description": "List subagents and live running counts on the PraisonAIUI server.",
        "inputSchema": _obj_schema(
            {
                "session_id": {"type": "string", "description": "Optional session ID filter."},
                "status": {"type": "string", "enum": ["running", "completed", "failed", "cancelled"], "description": "Optional status filter."},
            }
        ),
    },
    {
        "name": "aiui_spawn_subagent",
        "description": (
            "Spawn a subagent to work on a task. Runs in the background by default (background=true) "
            "so the main agent stays responsive; set background=false to block until completion."
        ),
        "inputSchema": _obj_schema(
            {
                "task": {"type": "string", "description": "Task instructions for the subagent."},
                "session_id": {"type": "string", "description": "Parent session ID (default 'default')."},
                "agent_name": {"type": "string", "description": "Subagent display name/role (e.g. 'researcher', 'reviewer')."},
                "parent_agent": {"type": "string", "description": "Parent agent name (default 'main')."},
                "background": {"type": "boolean", "description": "Run asynchronously in background (default true). Set false for foreground."},
                "sender": {"type": "string", "description": "Optional caller agent identifier."},
            },
            required=["task"],
        ),
    },
    {
        "name": "aiui_get_subagent",
        "description": "Get full status, output, and message history for a specific subagent.",
        "inputSchema": _obj_schema(
            {"subagent_id": {"type": "string", "description": "Subagent ID."}},
            required=["subagent_id"],
        ),
    },
    {
        "name": "aiui_send_subagent_message",
        "description": "Send a follow-up message or instruction directly to an existing subagent.",
        "inputSchema": _obj_schema(
            {
                "subagent_id": {"type": "string", "description": "Subagent ID."},
                "content": {"type": "string", "description": "Message text to send to the subagent."},
                "sender": {"type": "string", "description": "Sender agent identifier (default 'main')."},
                "run": {"type": "boolean", "description": "Trigger subagent execution (default true)."},
                "background": {"type": "boolean", "description": "Run in background (default inherits subagent mode)."},
            },
            required=["subagent_id", "content"],
        ),
    },
    {
        "name": "aiui_cancel_subagent",
        "description": "Cancel a running background subagent.",
        "inputSchema": _obj_schema(
            {"subagent_id": {"type": "string", "description": "Subagent ID."}},
            required=["subagent_id"],
        ),
    },
    {
        "name": "aiui_steer_session",
        "description": "Send live steering guidance to an active session while the agent is working.",
        "inputSchema": _obj_schema(
            {
                "session_id": {"type": "string", "description": "Target session ID."},
                "instruction": {"type": "string", "description": "Live steering instruction."},
                "sender": {"type": "string", "description": "Optional sender agent name."},
            },
            required=["session_id", "instruction"],
        ),
    },
    {
        "name": "aiui_queue_message",
        "description": "Queue a follow-up question/task to run after the active turn completes.",
        "inputSchema": _obj_schema(
            {
                "session_id": {"type": "string", "description": "Target session ID."},
                "content": {"type": "string", "description": "Queued follow-up message."},
                "sender": {"type": "string", "description": "Optional sender agent name."},
            },
            required=["session_id", "content"],
        ),
    },
    {
        "name": "aiui_list_queue",
        "description": "List queued follow-up messages and busy delivery mode (steer vs queue) for a session.",
        "inputSchema": _obj_schema(
            {"session_id": {"type": "string", "description": "Session ID."}},
            required=["session_id"],
        ),
    },
]


def resolve_token(token: Optional[str] = None) -> Optional[str]:
    return (
        token
        or os.environ.get("AIUI_TOKEN", "").strip()
        or os.environ.get("GATEWAY_AUTH_TOKEN", "").strip()
        or None
    )


def http_json(
    server: str,
    path: str,
    *,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    token: Optional[str] = None,
    timeout: float = 120.0,
) -> Dict[str, Any]:
    url = f"{server.rstrip('/')}{path}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    tok = resolve_token(token)
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Connection failed ({url}): {exc.reason}") from exc


def call_tool(
    name: str,
    arguments: Dict[str, Any],
    *,
    server: str = "http://127.0.0.1:8000",
    token: Optional[str] = None,
    requester: Any = http_json,
) -> Dict[str, Any]:
    args = arguments or {}
    if name == "aiui_health":
        return requester(server, "/health", token=token)
    if name == "aiui_list_sessions":
        params = {k: args[k] for k in ("limit", "offset") if args.get(k) is not None}
        qs = f"?{urlencode(params)}" if params else ""
        return requester(server, f"/sessions{qs}", token=token)
    if name == "aiui_create_session":
        return requester(server, "/sessions", method="POST", payload={}, token=token)
    if name == "aiui_get_session":
        sid = quote(str(args["session_id"]), safe="")
        return requester(server, f"/sessions/{sid}", token=token)
    if name == "aiui_get_messages":
        sid = quote(str(args["session_id"]), safe="")
        params = {k: args[k] for k in ("limit", "after") if args.get(k) is not None}
        qs = f"?{urlencode(params)}" if params else ""
        return requester(server, f"/api/sessions/{sid}/messages{qs}", token=token)
    if name == "aiui_send_message":
        sid = quote(str(args["session_id"]), safe="")
        body: Dict[str, Any] = {"content": str(args["content"])}
        for key in ("run", "role", "sender", "agent", "create_if_missing"):
            if key in args and args[key] is not None:
                body[key] = args[key]
        return requester(server, f"/api/sessions/{sid}/messages", method="POST", payload=body, token=token)
    if name == "aiui_delete_session":
        sid = quote(str(args["session_id"]), safe="")
        return requester(server, f"/sessions/{sid}", method="DELETE", token=token)
    if name == "aiui_list_subagents":
        params = {k: args[k] for k in ("session_id", "status") if args.get(k) is not None}
        qs = f"?{urlencode(params)}" if params else ""
        return requester(server, f"/api/subagents{qs}", token=token)
    if name == "aiui_spawn_subagent":
        body = {"task": str(args["task"])}
        for key in ("session_id", "agent_name", "parent_agent", "background", "sender"):
            if key in args and args[key] is not None:
                body[key] = args[key]
        return requester(server, "/api/subagents", method="POST", payload=body, token=token)
    if name == "aiui_get_subagent":
        sub_id = quote(str(args["subagent_id"]), safe="")
        return requester(server, f"/api/subagents/item/{sub_id}", token=token)
    if name == "aiui_send_subagent_message":
        sub_id = quote(str(args["subagent_id"]), safe="")
        body = {"content": str(args["content"])}
        for key in ("sender", "run", "background"):
            if key in args and args[key] is not None:
                body[key] = args[key]
        return requester(server, f"/api/subagents/item/{sub_id}/messages", method="POST", payload=body, token=token)
    if name == "aiui_cancel_subagent":
        sub_id = quote(str(args["subagent_id"]), safe="")
        return requester(server, f"/api/subagents/item/{sub_id}/cancel", method="POST", payload={}, token=token)
    if name == "aiui_steer_session":
        sid = quote(str(args["session_id"]), safe="")
        body = {"instruction": str(args["instruction"])}
        if args.get("sender"):
            body["sender"] = str(args["sender"])
        return requester(server, f"/api/sessions/{sid}/steer", method="POST", payload=body, token=token)
    if name == "aiui_queue_message":
        sid = quote(str(args["session_id"]), safe="")
        body = {"content": str(args["content"])}
        if args.get("sender"):
            body["sender"] = str(args["sender"])
        return requester(server, f"/api/sessions/{sid}/queue", method="POST", payload=body, token=token)
    if name == "aiui_list_queue":
        sid = quote(str(args["session_id"]), safe="")
        return requester(server, f"/api/sessions/{sid}/queue", token=token)
    raise ValueError(f"Unknown MCP tool: {name}")


def handle_jsonrpc(
    request: Dict[str, Any],
    *,
    server: str = "http://127.0.0.1:8000",
    token: Optional[str] = None,
    requester: Any = http_json,
) -> Optional[Dict[str, Any]]:
    req_id = request.get("id")
    method = request.get("method", "")
    params = request.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "praisonaiui", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}}
    if method == "tools/call":
        tname = str(params.get("name", ""))
        targs = params.get("arguments") or {}
        try:
            result = call_tool(tname, targs, server=server, token=token, requester=requester)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                    "structuredContent": result,
                    "isError": False,
                },
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(*, server: str = "http://127.0.0.1:8000", token: Optional[str] = None) -> None:
    """Run newline-delimited JSON-RPC 2.0 MCP server over stdin/stdout."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = handle_jsonrpc(req, server=server, token=token)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
