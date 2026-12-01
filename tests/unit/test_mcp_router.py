"""Unit tests for McpRouter (shared MCP framing) and its live consumer, mcp_server."""

from __future__ import annotations

import asyncio
import io
import json

from praisonaiui import mcp_server
from praisonaiui.mcp_router import McpRouter, obj_schema


def _router() -> McpRouter:
    r = McpRouter(name="demo", version="1.2.3")

    async def _echo(args: dict) -> dict:
        return {"echoed": args["text"]}

    def _boom(args: dict) -> dict:
        raise RuntimeError("kaboom")

    r.add_tool("echo", "Echo", _echo, input_schema=obj_schema({"text": {"type": "string"}}, ["text"]))
    r.add_tool("add", "Add", lambda a: {"sum": a["a"] + a["b"]})
    r.add_tool("boom", "Fails", _boom)
    return r


def _ask(router: McpRouter, msg):
    return asyncio.run(router.handle_message(msg))


def test_handle_message_dispatch():
    r = _router()
    init = _ask(r, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init["result"]["serverInfo"] == {"name": "demo", "version": "1.2.3"}
    assert _ask(r, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = _ask(r, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in tools] == ["echo", "add", "boom"]
    assert tools[0]["inputSchema"]["required"] == ["text"]

    echoed = _ask(r, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "hi"}}})
    assert echoed["result"]["structuredContent"] == {"echoed": "hi"}
    failed = _ask(r, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "boom"}})
    assert failed["result"]["isError"] is True and "kaboom" in failed["result"]["content"][0]["text"]
    unknown = _ask(r, {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}})
    assert unknown["result"]["isError"] is True
    assert _ask(r, {"jsonrpc": "2.0", "id": 6, "method": "bogus"})["error"]["code"] == -32601
    assert _ask(r, "not-a-dict")["error"]["code"] == -32600


def _serve(router: McpRouter, data: bytes) -> bytes:
    out = io.BytesIO()
    router.serve_stdio(stdin=io.BytesIO(data), stdout=out)
    return out.getvalue()


def test_stdio_ndjson_batch_and_parse_error():
    call = {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "add", "arguments": {"a": 3, "b": 4}}}
    batch = [{"jsonrpc": "2.0", "id": 11, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/x"}]
    data = (json.dumps(call) + "\n\n{bad json\n" + json.dumps(batch) + "\n").encode()
    lines = [json.loads(x) for x in _serve(_router(), data).decode().splitlines()]
    assert lines[0]["result"]["structuredContent"] == {"sum": 7}
    assert lines[1]["error"]["code"] == -32700
    assert lines[2] == [{"jsonrpc": "2.0", "id": 11, "result": {}}]


def test_stdio_content_length_framing():
    body = json.dumps({"jsonrpc": "2.0", "id": 12, "method": "ping"}).encode()
    framed = f"Content-Length: {len(body)}\r\nContent-Type: application/json\r\n\r\n".encode() + body
    raw = _serve(_router(), framed).decode()
    header, payload = raw.split("\r\n\r\n", 1)
    assert header == f"Content-Length: {len(payload)}"
    assert json.loads(payload)["result"] == {}


def test_core_mcp_server_uses_router(monkeypatch):
    calls = []

    def fake(srv, path, *, method="GET", payload=None, token=None, **kw):
        calls.append((method, path, token))
        return {"sessions": []}

    router = mcp_server.build_router(token="t", requester=fake)
    assert [t["name"] for t in router.list_tools()] == [t["name"] for t in mcp_server.MCP_TOOLS]

    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "aiui_list_sessions", "arguments": {}}}).encode()
    raw = _serve(router, f"Content-Length: {len(body)}\r\n\r\n".encode() + body).decode()
    assert json.loads(raw.split("\r\n\r\n", 1)[1])["result"]["structuredContent"] == {"sessions": []}
    assert calls == [("GET", "/sessions", "t")]
