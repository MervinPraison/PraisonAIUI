"""Protocol-driven MCP server router for PraisonAIUI core and plugins.

Eliminates duplicated JSON-RPC 2.0 MCP framing across plugins. Method naming
(``list_tools``, ``call_tool``) mirrors ``praisonaiagents.mcp.protocols.MCPClientProtocol``.

Usage::

    mcp = McpRouter(name="my-plugin", version="0.1.0")

    @mcp.tool("my_ping", "Ping the plugin", properties={"msg": {"type": "string"}})
    async def _ping(args: dict) -> dict:
        return {"pong": args.get("msg", "ok")}

    routes = [mcp.starlette_route("/mcp")]  # embedded HTTP MCP
    mcp.serve_stdio()                       # stdio MCP (NDJSON + Content-Length)
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Protocol, runtime_checkable

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from praisonaiui.__version__ import __version__

PROTOCOL_VERSION = "2025-03-26"


def obj_schema(
    properties: Optional[Dict[str, Any]] = None,
    *,
    required: Optional[List[str]] = None,
    additional_properties: bool = False,
) -> Dict[str, Any]:
    """Build a JSON Schema ``type: object`` dict for an MCP tool."""
    schema: Dict[str, Any] = {
        "type": "object",
        "properties": dict(properties or {}),
        "additionalProperties": additional_properties,
    }
    if required:
        schema["required"] = list(required)
    return schema


@dataclass(frozen=True)
class McpToolSpec:
    name: str
    description: str
    input_schema: Dict[str, Any] = field(default_factory=obj_schema)
    handler: Optional[Callable[[Dict[str, Any]], Any]] = None

    def wire_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


@dataclass(frozen=True)
class McpResourceSpec:
    uri: str
    name: str
    description: str = ""
    mime_type: str = "application/json"
    handler: Optional[Callable[[], Any]] = None

    def wire_dict(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "name": self.name,
            "description": self.description,
            "mimeType": self.mime_type,
        }


@runtime_checkable
class McpServerProtocol(Protocol):
    """Protocol for PraisonAIUI MCP server routers (mirrors ``MCPClientProtocol``)."""

    def list_tools(self) -> List[Dict[str, Any]]: ...
    async def call_tool(self, name: str, args: Dict[str, Any]) -> Any: ...
    def list_resources(self) -> List[Dict[str, Any]]: ...
    async def read_resource(self, uri: str) -> Any: ...
    async def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]: ...


def _jsonrpc_ok(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_err(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


class McpRouter:
    """Composable, zero-dependency MCP JSON-RPC 2.0 router for HTTP + stdio."""

    def __init__(self, *, name: str = "praisonaiui", version: str = __version__) -> None:
        self.name = name
        self.version = version
        self._tools: Dict[str, McpToolSpec] = {}
        self._resources: Dict[str, McpResourceSpec] = {}

    def add_tool(
        self,
        name: str,
        description: str,
        handler: Callable[[Dict[str, Any]], Any],
        *,
        input_schema: Optional[Dict[str, Any]] = None,
        properties: Optional[Dict[str, Any]] = None,
        required: Optional[List[str]] = None,
    ) -> McpToolSpec:
        schema = input_schema if input_schema is not None else obj_schema(properties, required=required)
        spec = McpToolSpec(name=name, description=description, input_schema=schema, handler=handler)
        self._tools[name] = spec
        return spec

    def tool(
        self,
        name: str,
        description: str,
        *,
        input_schema: Optional[Dict[str, Any]] = None,
        properties: Optional[Dict[str, Any]] = None,
        required: Optional[List[str]] = None,
    ) -> Callable[[Callable[[Dict[str, Any]], Any]], Callable[[Dict[str, Any]], Any]]:
        def _decorator(fn: Callable[[Dict[str, Any]], Any]) -> Callable[[Dict[str, Any]], Any]:
            self.add_tool(
                name,
                description,
                fn,
                input_schema=input_schema,
                properties=properties,
                required=required,
            )
            return fn

        return _decorator

    def add_resource(
        self,
        uri: str,
        name: str,
        handler: Callable[[], Any],
        *,
        description: str = "",
        mime_type: str = "application/json",
    ) -> McpResourceSpec:
        spec = McpResourceSpec(
            uri=uri,
            name=name,
            description=description,
            mime_type=mime_type,
            handler=handler,
        )
        self._resources[uri] = spec
        return spec

    def resource(
        self,
        uri: str,
        name: str,
        *,
        description: str = "",
        mime_type: str = "application/json",
    ) -> Callable[[Callable[[], Any]], Callable[[], Any]]:
        def _decorator(fn: Callable[[], Any]) -> Callable[[], Any]:
            self.add_resource(uri, name, fn, description=description, mime_type=mime_type)
            return fn

        return _decorator

    def mount(self, other: "McpRouter", *, prefix: str = "") -> None:
        """Merge tools and resources from *other* (optionally prefixed)."""
        for spec in other._tools.values():
            tname = f"{prefix}{spec.name}" if prefix else spec.name
            self._tools[tname] = McpToolSpec(
                name=tname,
                description=spec.description,
                input_schema=spec.input_schema,
                handler=spec.handler,
            )
        for rspec in other._resources.values():
            self._resources[rspec.uri] = rspec

    def list_tools(self) -> List[Dict[str, Any]]:
        return [spec.wire_dict() for spec in self._tools.values()]

    async def call_tool(self, name: str, args: Dict[str, Any]) -> Any:
        spec = self._tools.get(name)
        if spec is None or spec.handler is None:
            raise ValueError(f"Unknown MCP tool: {name!r}")
        res = spec.handler(args)
        if inspect.isawaitable(res):
            return await res
        return res

    def list_resources(self) -> List[Dict[str, Any]]:
        return [spec.wire_dict() for spec in self._resources.values()]

    async def read_resource(self, uri: str) -> Any:
        spec = self._resources.get(uri)
        if spec is None or spec.handler is None:
            raise KeyError(f"Unknown MCP resource URI: {uri!r}")
        res = spec.handler()
        if inspect.isawaitable(res):
            return await res
        return res

    async def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(msg, dict):
            return _jsonrpc_err(None, -32600, "Invalid Request")
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if method.startswith("notifications/"):
            return None
        if method == "initialize":
            return _jsonrpc_ok(
                req_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )
        if method == "ping":
            return _jsonrpc_ok(req_id, {})
        if method == "tools/list":
            return _jsonrpc_ok(req_id, {"tools": self.list_tools()})
        if method == "resources/list":
            return _jsonrpc_ok(req_id, {"resources": self.list_resources()})
        if method == "prompts/list":
            return _jsonrpc_ok(req_id, {"prompts": []})
        if method == "resources/read":
            uri = str(params.get("uri") or "")
            spec = self._resources.get(uri)
            if spec is None:
                return _jsonrpc_err(req_id, -32602, f"Unknown resource URI: {uri!r}")
            try:
                data = await self.read_resource(uri)
                text = data if isinstance(data, str) else json.dumps(data, indent=2)
                return _jsonrpc_ok(
                    req_id,
                    {"contents": [{"uri": uri, "mimeType": spec.mime_type, "text": text}]},
                )
            except Exception as exc:  # noqa: BLE001
                return _jsonrpc_err(req_id, -32000, str(exc))
        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                result = await self.call_tool(tname, targs)
                text = result if isinstance(result, str) else json.dumps(result, indent=2)
                payload: Dict[str, Any] = {
                    "content": [{"type": "text", "text": text}],
                    "isError": False,
                }
                if isinstance(result, dict):
                    payload["structuredContent"] = result
                return _jsonrpc_ok(req_id, payload)
            except Exception as exc:  # noqa: BLE001
                return _jsonrpc_ok(
                    req_id,
                    {"content": [{"type": "text", "text": str(exc)}], "isError": True},
                )
        return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")

    def starlette_route(self, path: str = "/mcp") -> Route:
        """Return a Starlette POST ``Route`` handling single and batch MCP JSON-RPC calls."""

        async def _post_mcp(request: Request) -> Response:
            try:
                raw = await request.json()
            except ValueError:
                return JSONResponse(_jsonrpc_err(None, -32700, "Parse error"), status_code=400)
            if isinstance(raw, list):
                replies = []
                for item in raw:
                    res = await self.handle_message(item)
                    if res is not None:
                        replies.append(res)
                return Response(status_code=202) if not replies else JSONResponse(replies)
            res = await self.handle_message(raw)
            return Response(status_code=202) if res is None else JSONResponse(res)

        return Route(path, _post_mcp, methods=["POST"])

    def serve_stdio(
        self,
        *,
        stdin: Optional[BinaryIO] = None,
        stdout: Optional[BinaryIO] = None,
    ) -> None:
        """Serve MCP over stdio supporting both NDJSON and ``Content-Length`` framing."""
        in_stream = stdin or sys.stdin.buffer
        out_stream = stdout or sys.stdout.buffer

        def _read() -> tuple[Any, bool]:
            while True:
                line = in_stream.readline()
                if not line:
                    return None, False
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith((b"{", b"[")):
                    return json.loads(stripped.decode("utf-8")), False
                headers: Dict[str, str] = {}
                hdr = stripped.decode("ascii", errors="ignore")
                while hdr:
                    if ":" in hdr:
                        k, v = hdr.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                    nxt = in_stream.readline()
                    if not nxt:
                        return None, True
                    hdr = nxt.strip().decode("ascii", errors="ignore")
                length = int(headers.get("content-length", "0"))
                if length <= 0:
                    continue
                return json.loads(in_stream.read(length).decode("utf-8")), True

        def _write(resp: Any, framed: bool) -> None:
            encoded = json.dumps(resp).encode("utf-8")
            if framed:
                out_stream.write(f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded)
            else:
                out_stream.write(encoded + b"\n")
            out_stream.flush()

        async def _loop() -> None:
            while True:
                try:
                    msg, framed = _read()
                except ValueError as exc:
                    _write(_jsonrpc_err(None, -32700, f"Parse error: {exc}"), False)
                    continue
                if msg is None:
                    break
                if isinstance(msg, list):
                    replies = [r for item in msg if (r := await self.handle_message(item)) is not None]
                    if replies:
                        _write(replies, framed)
                    continue
                reply = await self.handle_message(msg)
                if reply is not None:
                    _write(reply, framed)

        asyncio.run(_loop())

    def client_config(
        self,
        *,
        server_name: Optional[str] = None,
        command: str = "aiui",
        args: Optional[List[str]] = None,
        url: Optional[str] = None,
        token: Optional[str] = None,
        transport: str = "stdio",
    ) -> Dict[str, Any]:
        """Return ready-to-paste ``mcpServers`` JSON for Claude/Cursor/Antigravity/Codex."""
        key = server_name or self.name
        if transport == "http":
            entry: Dict[str, Any] = {"url": (url or "http://127.0.0.1:8000/mcp")}
            if token:
                entry["headers"] = {"Authorization": f"Bearer {token}"}
            return {"mcpServers": {key: entry}}
        entry = {"command": command, "args": list(args or ["mcp", "serve"])}
        if token:
            entry["env"] = {"AIUI_TOKEN": token}
        return {"mcpServers": {key: entry}}


def collect_plugin_mcp_router(
    *,
    name: str = "praisonaiui",
    registry: Any = None,
) -> McpRouter:
    """Aggregate MCP tools/resources contributed by active plugins via ``mcp_router()``."""
    from praisonaiui.plugin_registry import get_plugin_registry

    reg = registry or get_plugin_registry()
    combined = McpRouter(name=name)
    for rec in reg.active():
        hook = getattr(rec.plugin, "mcp_router", None)
        if not callable(hook):
            continue
        try:
            sub = hook()
            if isinstance(sub, McpRouter):
                combined.mount(sub)
        except Exception:  # noqa: BLE001
            continue
    return combined


__all__ = [
    "McpResourceSpec",
    "McpRouter",
    "McpServerProtocol",
    "McpToolSpec",
    "PROTOCOL_VERSION",
    "collect_plugin_mcp_router",
    "obj_schema",
]
