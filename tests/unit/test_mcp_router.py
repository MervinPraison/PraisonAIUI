"""Unit tests for McpServerProtocol, McpRouter (HTTP + stdio), and plugin aggregation."""

from __future__ import annotations

import io
import json

from starlette.applications import Starlette
from starlette.testclient import TestClient

from praisonaiui.mcp_router import (
    McpRouter,
    McpServerProtocol,
    collect_plugin_mcp_router,
)
from praisonaiui.plugin_registry import PluginRegistry


def _sample_router() -> McpRouter:
    r = McpRouter(name="demo-plugin", version="1.2.3")

    @r.tool("demo_echo", "Echo a message", properties={"text": {"type": "string"}}, required=["text"])
    async def _echo(args: dict) -> dict:
        return {"echoed": args["text"]}

    @r.tool("demo_add", "Add two ints", properties={"a": {"type": "integer"}, "b": {"type": "integer"}}, required=["a", "b"])
    def _add(args: dict) -> dict:
        return {"sum": int(args["a"]) + int(args["b"])}

    @r.resource("demo://status", "Demo Status", description="Live status JSON")
    def _status() -> dict:
        return {"ok": True}

    return r


def test_mcp_router_protocol_and_http_route():
    router = _sample_router()
    assert isinstance(router, McpServerProtocol)

    app = Starlette(routes=[router.starlette_route("/mcp")])
    with TestClient(app) as client:
        init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).json()
        assert init["result"]["serverInfo"] == {"name": "demo-plugin", "version": "1.2.3"}

        # Notification returns 202 empty.
        notif = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert notif.status_code == 202

        tools = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()
        assert {t["name"] for t in tools["result"]["tools"]} == {"demo_echo", "demo_add"}

        # Batch call mixing async and sync tools.
        batch = client.post(
            "/mcp",
            json=[
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "demo_echo", "arguments": {"text": "hi"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "demo_add", "arguments": {"a": 2, "b": 5}}},
            ],
        ).json()
        assert batch[0]["result"]["structuredContent"] == {"echoed": "hi"}
        assert batch[1]["result"]["structuredContent"] == {"sum": 7}

        res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "demo://status"}}).json()
        assert json.loads(res["result"]["contents"][0]["text"]) == {"ok": True}


def test_mcp_router_stdio_ndjson_and_content_length():
    router = _sample_router()

    # NDJSON framing
    req_line = json.dumps({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "demo_add", "arguments": {"a": 3, "b": 4}}}) + "\n"
    out_ndjson = io.BytesIO()
    router.serve_stdio(stdin=io.BytesIO(req_line.encode("utf-8")), stdout=out_ndjson)
    parsed = json.loads(out_ndjson.getvalue().decode("utf-8").strip())
    assert parsed["result"]["structuredContent"] == {"sum": 7}

    # Content-Length LSP framing
    body = json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}).encode("utf-8")
    framed_in = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body
    out_cl = io.BytesIO()
    router.serve_stdio(stdin=io.BytesIO(framed_in), stdout=out_cl)
    raw = out_cl.getvalue().decode("utf-8")
    assert raw.startswith("Content-Length:")
    assert json.loads(raw.split("\r\n\r\n", 1)[1])["result"] == {}


def test_collect_plugin_mcp_router_aggregates_plugin_tools(monkeypatch):
    monkeypatch.setenv("AIUI_DISABLE_PLUGIN_AUTOLOAD", "1")

    class _Plug:
        name = "myplug"
        version = "0.1.0"
        sdk = 1

        def mcp_router(self) -> McpRouter:
            return _sample_router()

    reg = PluginRegistry()
    reg.register(_Plug())

    combined = collect_plugin_mcp_router(registry=reg)
    names = {t["name"] for t in combined.list_tools()}
    assert {"demo_echo", "demo_add"} <= names
    cfg = combined.client_config(transport="http", url="http://127.0.0.1:8000/mcp", token="tok")
    assert cfg["mcpServers"]["praisonaiui"]["headers"] == {"Authorization": "Bearer tok"}
