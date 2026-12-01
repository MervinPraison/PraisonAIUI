"""Shared MCP JSON-RPC 2.0 framing for PraisonAIUI MCP servers.

One place for ``initialize`` / ``ping`` / ``tools/list`` / ``tools/call`` and the
stdio transport (NDJSON and LSP-style ``Content-Length`` framing). Method names
(``list_tools``, ``call_tool``) mirror ``praisonaiagents.mcp.protocols``.
Live consumer: ``mcp_server.py`` (``aiui mcp serve``). Zero dependencies.

Usage::

    mcp = McpRouter(name="my-server")
    mcp.add_tool("ping", "Ping", lambda args: {"pong": True})
    mcp.serve_stdio()
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Tuple

from praisonaiui.__version__ import __version__

PROTOCOL_VERSION = "2025-03-26"


def obj_schema(
    properties: Optional[Dict[str, Any]] = None,
    required: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Build a closed JSON Schema ``type: object`` dict for an MCP tool."""
    schema: Dict[str, Any] = {
        "type": "object",
        "properties": dict(properties or {}),
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


@dataclass(frozen=True)
class McpToolSpec:
    name: str
    description: str
    handler: Callable[[Dict[str, Any]], Any]
    input_schema: Dict[str, Any] = field(default_factory=obj_schema)

    def wire_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema}


def _ok(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


class McpRouter:
    """MCP tools server: JSON-RPC 2.0 dispatch plus a stdio transport."""

    def __init__(self, *, name: str = "praisonaiui", version: str = __version__) -> None:
        self.name = name
        self.version = version
        self._tools: Dict[str, McpToolSpec] = {}

    def add_tool(
        self,
        name: str,
        description: str,
        handler: Callable[[Dict[str, Any]], Any],
        *,
        input_schema: Optional[Dict[str, Any]] = None,
    ) -> McpToolSpec:
        spec = McpToolSpec(name, description, handler, input_schema or obj_schema())
        self._tools[name] = spec
        return spec

    def list_tools(self) -> List[Dict[str, Any]]:
        return [spec.wire_dict() for spec in self._tools.values()]

    async def call_tool(self, name: str, args: Dict[str, Any]) -> Any:
        spec = self._tools.get(name)
        if spec is None:
            raise ValueError(f"Unknown MCP tool: {name}")
        res = spec.handler(args)
        return await res if inspect.isawaitable(res) else res

    async def handle_message(self, msg: Any) -> Optional[Dict[str, Any]]:
        """Answer one JSON-RPC message; ``None`` for notifications."""
        if not isinstance(msg, dict):
            return _err(None, -32600, "Invalid Request")
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method.startswith("notifications/"):
            return None
        if method == "initialize":
            return _ok(
                req_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )
        if method == "ping":
            return _ok(req_id, {})
        if method == "tools/list":
            return _ok(req_id, {"tools": self.list_tools()})
        if method == "tools/call":
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                result = await self.call_tool(str(params.get("name") or ""), args)
            except Exception as exc:  # noqa: BLE001 — tool errors are results, not protocol errors
                return _ok(req_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True})
            text = result if isinstance(result, str) else json.dumps(result, indent=2)
            payload: Dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": False}
            if isinstance(result, dict):
                payload["structuredContent"] = result
            return _ok(req_id, payload)
        return _err(req_id, -32601, f"Method not found: {method}")

    def serve_stdio(self, *, stdin: Optional[BinaryIO] = None, stdout: Optional[BinaryIO] = None) -> None:
        """Serve MCP over stdio; replies use the framing of the request (NDJSON or ``Content-Length``)."""
        in_stream = stdin or sys.stdin.buffer
        out_stream = stdout or sys.stdout.buffer

        def _read() -> Tuple[Optional[bytes], bool]:
            while True:
                line = in_stream.readline()
                if not line:
                    return None, False
                stripped = line.strip()
                if not stripped:
                    continue
                if not stripped.lower().startswith(b"content-length:"):
                    return stripped, False
                length = int(stripped.split(b":", 1)[1].strip() or b"0")
                while (hdr := in_stream.readline()) and hdr.strip():
                    pass  # skip any further headers up to the blank line
                return in_stream.read(length), True

        def _write(resp: Any, framed: bool) -> None:
            encoded = json.dumps(resp).encode("utf-8")
            if framed:
                out_stream.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
            else:
                out_stream.write(encoded + b"\n")
            out_stream.flush()

        async def _loop() -> None:
            while True:
                framed = False
                try:
                    body, framed = _read()
                    if body is None:
                        return
                    msg = json.loads(body.decode("utf-8"))
                except ValueError as exc:
                    _write(_err(None, -32700, f"Parse error: {exc}"), framed)
                    continue
                if isinstance(msg, list):
                    replies = [r for item in msg if (r := await self.handle_message(item)) is not None]
                    reply: Any = replies or None
                else:
                    reply = await self.handle_message(msg)
                if reply is not None:
                    _write(reply, framed)

        asyncio.run(_loop())


__all__ = ["McpRouter", "McpToolSpec", "PROTOCOL_VERSION", "obj_schema"]
