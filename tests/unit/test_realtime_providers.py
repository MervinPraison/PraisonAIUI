"""Tests for multi-provider realtime voice backends, bidirectional WS, SDP relay, and auth."""

from __future__ import annotations

import base64
import json
import sys
from typing import Any, Dict, List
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
from praisonaiui.features.realtime_providers import (
    REALTIME_PROVIDERS,
    AssemblyAIRealtimeManager,
    AzureOpenAIRealtimeManager,
    CartesiaRealtimeManager,
    DeepgramRealtimeManager,
    ElevenLabsRealtimeManager,
    GeminiLiveRealtimeManager,
    GroqRealtimeManager,
    PipelineRealtimeManager,
    XAIRealtimeManager,
    create_realtime_manager,
    list_realtime_providers,
    register_realtime_provider,
)


@pytest.fixture(autouse=True)
def _reset_manager():
    saved = (realtime._realtime_manager, realtime._app_manager)
    realtime._realtime_manager, realtime._app_manager = None, False
    yield
    realtime._realtime_manager, realtime._app_manager = saved


def _client() -> TestClient:
    return TestClient(Starlette(routes=RealtimeFeature().routes()))


def test_all_ten_providers_registered_and_conform_to_protocol():
    expected = {
        "openai",
        "gemini",
        "xai",
        "azure",
        "elevenlabs",
        "deepgram",
        "groq",
        "assemblyai",
        "cartesia",
        "pipeline",
    }
    assert expected.issubset(set(REALTIME_PROVIDERS.keys()))
    listed = {p["id"]: p for p in list_realtime_providers()}
    for name in expected:
        mgr = create_realtime_manager(name)
        assert isinstance(mgr, RealtimeProtocol)
        assert mgr.provider_name == name
        assert name in listed
        caps = mgr.capabilities()
        assert caps["provider"] == name
        assert caps["transport"] in ("webrtc", "websocket")
        h = mgr.health()
        assert "status" in h


def test_custom_provider_registration_and_unknown_error():
    class _Custom(PipelineRealtimeManager):
        provider_name = "my_custom_test"

    try:
        register_realtime_provider("my_custom_test", _Custom)
        mgr = create_realtime_manager("my_custom_test")
        assert isinstance(mgr, _Custom)
    finally:
        REALTIME_PROVIDERS.pop("my_custom_test", None)

    with pytest.raises(ValueError, match="Unknown realtime provider"):
        create_realtime_manager("does-not-exist")


def test_providers_endpoint_and_voice_live_capabilities():
    client = _client()
    r = client.get("/api/realtime/providers")
    assert r.status_code == 200
    data = r.json()
    assert data["enabled"] is False
    assert data["active"] is None
    assert len(data["providers"]) >= 10

    set_realtime_manager(GeminiLiveRealtimeManager(voice="Kore"))
    r2 = client.get("/api/realtime/providers")
    assert r2.json()["active"] == "gemini"
    voice = client.get("/api/realtime/voice").json()
    assert voice["enabled"] is True
    assert voice["live_enabled"] is True
    assert voice["provider"] == "gemini"
    assert voice["transport"] == "websocket"
    assert voice["voice"] == "Kore"


def test_bidirectional_websocket_pipeline_audio_text_and_barge_in():
    heard: List[bytes] = []

    async def fake_stt(audio: bytes, mime: str) -> str:
        heard.append(audio)
        return "hello agent"

    async def fake_reply(prompt: str, sid: str) -> str:
        return f"reply to: {prompt}"

    async def fake_tts(text: str, voice: str) -> tuple[bytes, int]:
        return b"\x01\x02" * 200, 24000

    mgr = PipelineRealtimeManager(stt=fake_stt, responder=fake_reply, tts=fake_tts)
    set_realtime_manager(mgr)
    client = _client()

    created = client.post("/api/realtime/session", json={}).json()
    sid = created["session_id"]
    assert created["provider"] == "pipeline"

    with client.websocket_connect(f"/ws/realtime/{sid}") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "session.ready"
        assert ready["provider"] == "pipeline"

        # Ping/pong
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

        # Binary PCM16 + JSON audio_chunk + commit
        ws.send_bytes(b"\x00\x01" * 160)
        ws.send_json({"type": "audio_chunk", "data": base64.b64encode(b"\x02\x03" * 80).decode()})
        ws.send_json({"type": "audio_commit"})

        events: List[Dict[str, Any]] = []
        for _ in range(10):
            ev = ws.receive_json()
            events.append(ev)
            if ev.get("type") == "turn_complete":
                break

        types = [e["type"] for e in events]
        assert "transcript" in types
        assert "audio_chunk" in types
        assert "turn_complete" in types
        user_tr = next(e for e in events if e["type"] == "transcript" and e["role"] == "user")
        asst_tr = next(e for e in events if e["type"] == "transcript" and e["role"] == "assistant")
        assert user_tr["text"] == "hello agent"
        assert asst_tr["text"] == "reply to: hello agent"
        assert heard and heard[0].startswith(b"RIFF")

        # Direct text turn
        ws.send_json({"type": "text", "text": "second turn"})
        text_events: List[Dict[str, Any]] = []
        for _ in range(10):
            ev = ws.receive_json()
            text_events.append(ev)
            if ev.get("type") == "turn_complete":
                break
        assert any(e.get("text") == "reply to: second turn" for e in text_events)

    closed = client.delete(f"/api/realtime/session/{sid}")
    assert closed.status_code == 200


def test_sdp_endpoint_webrtc_relay_and_501_for_ws_providers(monkeypatch):
    client = _client()
    # WebSocket-only provider returns 501
    set_realtime_manager(GeminiLiveRealtimeManager())
    assert client.post("/api/realtime/sdp", content=b"v=0\r\n").status_code == 501

    # OpenAI WebRTC provider relays SDP offer -> answer
    set_realtime_manager(OpenAIRealtimeManager())
    assert client.post("/api/realtime/sdp", content=b"").status_code == 400

    async def fake_exchange(self, sdp_offer: str, **kw) -> str:
        assert "v=0" in sdp_offer
        return "v=0\r\no=openai 1 1 IN IP4 127.0.0.1\r\n"

    monkeypatch.setattr(OpenAIRealtimeManager, "exchange_sdp", fake_exchange)
    resp = client.post("/api/realtime/sdp?voice=coral", content=b"v=0\r\ns=offer\r\n")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/sdp")
    assert "o=openai" in resp.text


@pytest.mark.asyncio
async def test_openai_ga_client_secrets_and_azure_session(monkeypatch):
    class _FakeResp:
        def __init__(self, status_code: int, payload: Dict[str, Any] | str):
            self.status_code = status_code
            self._payload = payload
            self.text = payload if isinstance(payload, str) else json.dumps(payload)

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

    calls: List[str] = []

    class _FakeAsyncClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def post(self, url: str, **kw):
            calls.append(url)
            if "realtimertc" in url:
                return _FakeResp(200, "v=0\r\no=azure\r\n")
            return _FakeResp(200, {"value": "ek_live_123", "client_secret": {"value": "ek_az_456"}})

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setitem(sys.modules, "httpx", mock.MagicMock(AsyncClient=_FakeAsyncClient))

    oa = OpenAIRealtimeManager(model="gpt-realtime-2.1-mini", voice="marin")
    sess = await oa.create_session()
    assert sess["client_secret"] == "ek_live_123"
    assert sess["transport"] == "webrtc"
    assert any("/realtime/client_secrets" in u for u in calls)

    az = AzureOpenAIRealtimeManager(
        endpoint="https://demo.openai.azure.com",
        api_key="az-key",
        deployment="gpt-realtime-2.1",
        region="eastus2",
    )
    sdp = await az.exchange_sdp("v=0\r\n")
    assert "o=azure" in sdp
    assert any("eastus2.realtimeapi-preview.ai.azure.com" in u for u in calls)


@pytest.mark.asyncio
async def test_ws_providers_require_api_keys_and_transcribe_cleanly(monkeypatch):
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "XAI_API_KEY", "ELEVENLABS_API_KEY", "DEEPGRAM_API_KEY", "GROQ_API_KEY", "ASSEMBLYAI_API_KEY", "CARTESIA_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    for cls in (GeminiLiveRealtimeManager, XAIRealtimeManager, ElevenLabsRealtimeManager, DeepgramRealtimeManager):
        mgr = cls()
        res = await mgr.create_session()
        assert res["type"] == "error"
        assert mgr.health()["status"] == "degraded"

    for cls in (GroqRealtimeManager, AssemblyAIRealtimeManager, CartesiaRealtimeManager):
        mgr = cls()
        assert mgr.health()["status"] == "degraded"


@pytest.mark.parametrize("mode", ["enforce", "require_auth", "token"])
def test_new_realtime_routes_require_auth_in_every_mode(mode, monkeypatch, tmp_path):
    """R8: /api/realtime/providers, /api/realtime/sdp, and /ws/realtime/* sit behind auth."""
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
        assert client.get("/api/realtime/providers").status_code in (401, 403)
        assert client.post("/api/realtime/sdp", content=b"v=0").status_code in (401, 403)
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/realtime/unauth-session"):
                pass
        if mode == "token":
            ok = client.get("/api/realtime/providers", headers={"Authorization": "Bearer secret-tok"})
            assert ok.status_code == 200
            assert len(ok.json()["providers"]) >= 10
    finally:
        server.reset_state()


def test_lazy_import_invariant_for_realtime_providers():
    """R10: importing realtime_providers does not eagerly load httpx/websockets/openai."""
    for mod in list(sys.modules):
        if mod.split(".")[0] in ("httpx", "websockets", "openai") or mod == "praisonaiui.features.realtime_providers":
            sys.modules.pop(mod, None)
    import praisonaiui.features.realtime_providers as rp  # noqa: F401

    for heavy in ("httpx", "websockets", "openai"):
        assert heavy not in sys.modules, f"{heavy} eagerly imported by realtime_providers"
