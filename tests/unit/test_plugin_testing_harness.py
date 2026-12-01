"""Tests for the official praisonaiui.testing plugin harness."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

import praisonaiui as aiui
from praisonaiui import PageSpec
from praisonaiui import server as srv
from praisonaiui.testing import isolated_aiui_state, plugin_test_client


class _SamplePlugin:
    name = "sample_harness"
    version = "1.2.3"
    sdk = 1

    def __init__(self, static_root: Path) -> None:
        self._static = static_root
        self.events: list[str] = []

    def static_dir(self) -> Path:
        return self._static

    def pages(self):
        return [
            PageSpec(
                id="sample",
                title="Sample",
                kind="react",
                module="app.js",
                group="Plugins",
            )
        ]

    def routes(self):
        async def ping(_request: Request) -> JSONResponse:
            return JSONResponse({"ok": True, "events": list(self.events)})

        async def echo_ws(ws: WebSocket) -> None:
            await ws.accept()
            text = await ws.receive_text()
            await ws.send_text(f"ok:{text}")
            await ws.close()

        return [
            Route("/ping", ping, methods=["GET"]),
            WebSocketRoute("/ws/echo", echo_ws),
        ]

    @asynccontextmanager
    async def lifespan(self, _app: Any) -> AsyncIterator[None]:
        self.events.append("enter")
        try:
            yield
        finally:
            self.events.append("exit")


def _make_sample(tmp_path: Path) -> _SamplePlugin:
    static = tmp_path / "static"
    static.mkdir(parents=True, exist_ok=True)
    (static / "app.js").write_text(
        "import { jsx } from 'react/jsx-runtime';\n"
        "export default function Sample() { return jsx('div', { children: 'ok' }); }\n",
        encoding="utf-8",
    )
    return _SamplePlugin(static)


def test_plugin_test_client_verifies_contract_lifespan_and_websocket(tmp_path: Path):
    plugin = _make_sample(tmp_path)

    with plugin_test_client(plugin) as harness:
        manifest = harness.assert_contract()
        assert manifest["style"] == "app"

        # Lifespan entered while inside context.
        resp = harness.client.get("/api/plugins/sample_harness/ping")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "events": ["enter"]}

        # Ticket-authenticated WebSocket round-trip.
        ticket = harness.ws_ticket()
        with harness.client.websocket_connect(
            f"/api/plugins/sample_harness/ws/echo?ticket={ticket}"
        ) as ws:
            ws.send_text("hello")
            assert ws.receive_text() == "ok:hello"

    # Lifespan exited cleanly on context close.
    assert plugin.events == ["enter", "exit"]


def test_isolated_aiui_state_restores_globals_even_on_exception(tmp_path: Path):
    before_pages = dict(srv._pages)
    before_style = srv._style
    before_config = srv._config_cache
    before_theme = srv._theme

    with pytest.raises(RuntimeError, match="boom"):
        with isolated_aiui_state(data_dir=tmp_path):
            aiui.set_style("dashboard")
            aiui.set_theme(preset="rose")
            srv._config_cache = {"ephemeral": True}
            srv._pages["ephemeral"] = {"id": "ephemeral", "title": "Ephemeral"}
            raise RuntimeError("boom")

    assert dict(srv._pages) == before_pages
    assert srv._style == before_style
    assert srv._config_cache == before_config
    assert srv._theme == before_theme
    assert "ephemeral" not in srv._pages


def test_plugin_test_client_reports_unmounted_builtins_and_isolates_config(tmp_path: Path):
    plugin = _make_sample(tmp_path)
    before_config = srv._config_cache

    with plugin_test_client(
        plugin,
        config={"extensions": {"disabled": ["builtin.approvals"]}},
    ) as harness:
        manifest = harness.assert_contract()
        assert "builtin.approvals" in manifest["builtins"]["disabled"]
        assert "builtin.notifications" in manifest["builtins"]["unmounted"]

    assert srv._config_cache == before_config


def test_plugin_test_client_verifies_layout_assets_sri_and_no_cache(tmp_path: Path):
    from praisonaiui.plugin_registry import LayoutSpec

    static = tmp_path / "static"
    static.mkdir(parents=True, exist_ok=True)
    (static / "layout.js").write_text("export default function Frame() { return null; }\n", encoding="utf-8")
    (static / "layout.css").write_text(".demo-frame { display: flex; }\n", encoding="utf-8")

    class _LayoutPlugin:
        name = "layout_harness"
        version = "1.0.0"
        sdk = 1

        def static_dir(self) -> Path:
            return static

        def pages(self):
            return [PageSpec(id="demo", title="Demo", kind="react", module="layout.js", layout="full-bleed")]

        def layouts(self):
            return [
                LayoutSpec(
                    id="demo-frame",
                    title="Demo Frame",
                    module="layout.js",
                    css="layout.css",
                    home="demo",
                )
            ]

    with plugin_test_client(_LayoutPlugin()) as harness:
        manifest = harness.assert_contract()
        avail = {entry["id"]: entry for entry in manifest["layouts"]["available"]}
        assert "demo-frame" in avail
        assert avail["demo-frame"]["integrity"].startswith("sha384-")
        assert avail["demo-frame"]["cssIntegrity"].startswith("sha384-")
