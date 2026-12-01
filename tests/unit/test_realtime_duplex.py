"""Realtime voice: full-duplex WebSocket, WebRTC SDP relay, GA client secrets, auth (R8)."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from typing import Any, AsyncIterator, Dict, List
from unittest import mock

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from praisonaiui.features import realtime
from praisonaiui.features.realtime import (
    OpenAIRealtimeManager,
    RealtimeFeature,
    RealtimeProtocol,
    set_realtime_manager,
)


@pytest.fixture(autouse=True)
def _reset_manager():
    saved = (realtime._realtime_manager, realtime._app_manager)
    realtime._realtime_manager, realtime._app_manager = None, False
    yield
    realtime._realtime_manager, realtime._app_manager = saved


def _client() -> TestClient:
    return TestClient(Starlette(routes=RealtimeFeature().routes()))


class _EchoManager(RealtimeProtocol):
    """A WebSocket-only manager that echoes every inbound frame as an event."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()

    async def create_session(self, *, model: str = "") -> Dict[str, Any]:
        return {"session_id": "s1"}

    async def send_audio(self, session_id: str, audio_data: bytes) -> None:
        await self.queue.put({"type": "audio", "n": len(audio_data)})

    async def commit_audio(self, session_id: str) -> None:
        await self.queue.put({"type": "committed"})

    async def interrupt(self, session_id: str) -> None:
        await self.queue.put({"type": "interrupted"})

    async def send_text(self, session_id: str, text: str) -> None:
        await self.queue.put({"type": "text", "text": text})

    async def receive_audio(self, session_id: str) -> AsyncIterator[Dict[str, Any]]:
        yield {"type": "session.ready"}
        while True:
            yield await self.queue.get()

    async def call_tool(self, session_id: str, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"type": "tool_result", "name": tool_name, "args": args}

    async def close_session(self, session_id: str) -> None:
        return None


def test_websocket_is_full_duplex():
    set_realtime_manager(_EchoManager())
    with _client().websocket_connect("/ws/realtime/s1") as ws:
        assert ws.receive_json() == {"type": "session.ready"}
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_bytes(b"\x00\x01" * 10)
        assert ws.receive_json() == {"type": "audio", "n": 20}
        ws.send_json({"type": "audio_chunk", "data": base64.b64encode(b"abcd").decode()})
        assert ws.receive_json() == {"type": "audio", "n": 4}
        ws.send_json({"type": "audio_commit"})
        assert ws.receive_json() == {"type": "committed"}
        ws.send_json({"type": "interrupt"})
        assert ws.receive_json() == {"type": "interrupted"}
        ws.send_json({"type": "text", "text": "hi"})
        assert ws.receive_json() == {"type": "text", "text": "hi"}
        ws.send_json({"type": "tool_call", "name": "t", "args": {"a": 1}})
        assert ws.receive_json() == {"type": "tool_result", "name": "t", "args": {"a": 1}}
        ws.send_text("not json")
        assert ws.receive_json()["type"] == "error"


def test_sdp_relay_and_501_without_webrtc(monkeypatch):
    client = _client()
    set_realtime_manager(_EchoManager())
    assert client.post("/api/realtime/sdp", content=b"v=0\r\n").status_code == 501

    set_realtime_manager(OpenAIRealtimeManager())
    assert client.post("/api/realtime/sdp", content=b"").status_code == 400

    async def fake_exchange(self, sdp_offer: str, **kw) -> str:
        assert "v=0" in sdp_offer and kw["voice"] == "coral"
        return "v=0\r\no=openai 1 1 IN IP4 127.0.0.1\r\n"

    monkeypatch.setattr(OpenAIRealtimeManager, "exchange_sdp", fake_exchange)
    resp = client.post("/api/realtime/sdp?voice=coral", content=b"v=0\r\ns=offer\r\n")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/sdp")
    assert "o=openai" in resp.text


@pytest.mark.asyncio
async def test_openai_ga_client_secrets_uses_constructor_model(monkeypatch):
    calls: List[Dict[str, Any]] = []

    class _Resp:
        status_code = 200

        def json(self):
            return {"value": "ek_live_123"}

    class _AsyncClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url: str, **kw):
            calls.append({"url": url, **kw})
            return _Resp()

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setitem(sys.modules, "httpx", mock.MagicMock(AsyncClient=_AsyncClient))

    sess = await OpenAIRealtimeManager(model="gpt-realtime-mini", voice="marin").create_session()
    assert sess["client_secret"] == "ek_live_123"
    assert sess["model"] == "gpt-realtime-mini"
    assert calls[0]["url"].endswith("/realtime/client_secrets")
    sent = json.loads(json.dumps(calls[0]["json"]))
    assert sent["session"]["model"] == "gpt-realtime-mini"
    assert sent["session"]["audio"]["output"]["voice"] == "marin"


@pytest.mark.parametrize("mode", ["enforce", "require_auth", "token"])
def test_realtime_sdp_and_ws_require_auth_in_every_mode(mode, monkeypatch, tmp_path):
    """R8: /api/realtime/sdp and /ws/realtime/* sit behind auth in every mode."""
    monkeypatch.setenv("AIUI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AUTH_ENFORCE", raising=False)
    monkeypatch.delenv("AIUI_REQUIRE_TOKEN", raising=False)
    kwargs: Dict[str, Any] = {}
    if mode == "enforce":
        monkeypatch.setenv("AUTH_ENFORCE", "true")
    elif mode == "require_auth":
        kwargs["require_auth"] = True
    else:
        monkeypatch.setenv("GATEWAY_AUTH_TOKEN", "secret-tok")
        monkeypatch.setenv("AIUI_REQUIRE_TOKEN", "1")

    from praisonaiui import server

    server.reset_state()
    try:
        client = TestClient(server.create_app(**kwargs), raise_server_exceptions=False)
        assert client.post("/api/realtime/sdp", content=b"v=0").status_code in (401, 403)
        assert client.get("/ws/realtime/x").status_code in (401, 403, 404)
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/realtime/unauth-session"):
                pass
    finally:
        server.reset_state()
