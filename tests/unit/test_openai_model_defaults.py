"""Tests for current OpenAI model defaults (replacing retiring tts-1, gpt-4o*, whisper-1)."""

from __future__ import annotations

import base64
import sys
import types
from typing import Any, Dict

from starlette.applications import Starlette
from starlette.testclient import TestClient

from praisonaiui.config_store import YAMLConfigStore
from praisonaiui.features import agents as agents_mod
from praisonaiui.features import openai_api as openai_api_mod
from praisonaiui.features import tts as tts_mod
from praisonaiui.features.config_runtime import CONFIG_SCHEMA, ConfigRuntimeFeature
from praisonaiui.features.model_fallback import ModelFallbackManager
from praisonaiui.features.realtime import OpenAIRealtimeManager
from praisonaiui.features.realtime_providers import DeepgramRealtimeManager


class TestTTSDefaults:
    def test_default_tts_model_is_gpt_audio_1_5(self):
        assert tts_mod.DEFAULT_TTS_MODEL == "gpt-audio-1.5"

    def test_openai_tts_manager_uses_chat_audio_for_default_model(self, monkeypatch):
        seen: Dict[str, Any] = {}
        encoded = base64.b64encode(b"FAKE-MP3-BYTES").decode("ascii")

        class _Completions:
            def create(self, **kwargs):
                seen.update(kwargs)
                audio = types.SimpleNamespace(data=encoded, transcript="Hello world")
                msg = types.SimpleNamespace(audio=audio)
                choice = types.SimpleNamespace(message=msg, finish_reason="stop")
                return types.SimpleNamespace(choices=[choice])

        class _Client:
            def __init__(self):
                self.chat = types.SimpleNamespace(completions=_Completions())

        monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_Client))
        mgr = tts_mod.OpenAITTSManager()
        result = mgr.synthesize("Hello world", voice="alloy")

        assert result["status"] == "generated"
        assert result["model"] == "gpt-audio-1.5"
        assert result["voice"] == "alloy"
        assert result["size_bytes"] == len(b"FAKE-MP3-BYTES")
        assert seen["model"] == "gpt-audio-1.5"
        assert seen["modalities"] == ["text", "audio"]
        assert seen["audio"] == {"voice": "alloy", "format": "mp3"}
        assert seen["extra_body"] == {"store": False}

    def test_openai_tts_manager_preserves_explicit_speech_endpoint_model(self, monkeypatch):
        seen: Dict[str, Any] = {}

        class _Speech:
            def create(self, **kwargs):
                seen.update(kwargs)
                return types.SimpleNamespace(content=b"COMPAT-MP3")

        class _Client:
            def __init__(self):
                self.audio = types.SimpleNamespace(speech=_Speech())

        monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=_Client))
        mgr = tts_mod.OpenAITTSManager()
        result = mgr.synthesize("Hello", voice="nova", model="tts-1")

        assert result["status"] == "generated"
        assert result["model"] == "tts-1"
        assert result["size_bytes"] == len(b"COMPAT-MP3")
        assert seen == {"model": "tts-1", "voice": "nova", "input": "Hello"}

    def test_tts_route_uses_default_and_honors_override(self, monkeypatch):
        calls: list[Dict[str, Any]] = []

        class _SpyTTS(tts_mod.TTSProtocol):
            def synthesize(
                self, text: str, *, voice: str = "alloy", model: str = tts_mod.DEFAULT_TTS_MODEL
            ) -> Dict[str, Any]:
                calls.append({"text": text, "voice": voice, "model": model})
                return {"type": "audio", "model": model, "voice": voice}

            def list_voices(self):
                return []

        saved = tts_mod._tts_manager
        tts_mod.set_tts_manager(_SpyTTS())
        try:
            client = TestClient(Starlette(routes=tts_mod.TTSFeature().routes()))
            r1 = client.post("/api/tts/synthesize", json={"text": "hi"})
            assert r1.status_code == 200
            assert r1.json()["model"] == "gpt-audio-1.5"

            r2 = client.post("/api/tts/synthesize", json={"text": "hi", "model": "custom-tts"})
            assert r2.status_code == 200
            assert r2.json()["model"] == "custom-tts"
            assert [c["model"] for c in calls] == ["gpt-audio-1.5", "custom-tts"]
        finally:
            tts_mod._tts_manager = saved


class TestOpenAIAPIDefaults:
    def _client_with_fake_caps(self, monkeypatch):
        seen: Dict[str, Any] = {}

        class _FakeCaps:
            async def achat_completion(self, **kwargs):
                seen["chat"] = kwargs
                return types.SimpleNamespace(
                    id="chatcmpl-1",
                    model=kwargs["model"],
                    role="assistant",
                    content="ok",
                    finish_reason="stop",
                    usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    tool_calls=None,
                )

            async def atranscribe(self, **kwargs):
                seen["transcribe"] = kwargs
                return {"text": "hello"}

            async def aspeech(self, **kwargs):
                seen["speech"] = kwargs
                return types.SimpleNamespace(audio=b"ok", model=kwargs["model"])

            async def aresponses_create(self, **kwargs):
                seen["responses"] = kwargs
                return {"id": "resp-1", "model": kwargs["model"]}

            async def aassistant_create(self, **kwargs):
                seen["assistant"] = kwargs
                return {"id": "asst-1", "model": kwargs["model"]}

        monkeypatch.setattr(openai_api_mod, "_get_capabilities", lambda: _FakeCaps())
        return TestClient(Starlette(routes=openai_api_mod.OpenAIAPIFeature().routes())), seen

    def test_v1_models_lists_current_openai_models_and_excludes_retiring(self):
        client = TestClient(Starlette(routes=openai_api_mod.OpenAIAPIFeature().routes()))
        r = client.get("/v1/models")
        assert r.status_code == 200
        ids = {m["id"] for m in r.json()["data"]}
        assert {"gpt-6-luna", "gpt-6.2-sol", "gpt-transcribe", "gpt-audio-1.5"} <= ids
        assert ids.isdisjoint({"gpt-4o", "gpt-4o-mini", "whisper-1", "tts-1"})
        claude = {i for i in ids if i.startswith("claude-")}
        assert claude and claude <= set(agents_mod.AVAILABLE_MODELS)

    def test_v1_endpoints_use_current_defaults_and_preserve_overrides(self, monkeypatch):
        client, seen = self._client_with_fake_caps(monkeypatch)

        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 200
        assert seen["chat"]["model"] == "gpt-6-luna"

        r = client.post(
            "/v1/chat/completions",
            json={"model": "custom-model", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert r.status_code == 200
        assert seen["chat"]["model"] == "custom-model"

        r = client.post("/v1/audio/transcriptions", files={"file": ("clip.wav", b"RIFF", "audio/wav")})
        assert r.status_code == 200
        assert seen["transcribe"]["model"] == "gpt-transcribe"

        r = client.post("/v1/audio/speech", json={"input": "hello"})
        assert r.status_code == 200
        assert seen["speech"]["model"] == "gpt-audio-1.5"

        r = client.post("/v1/responses", json={"input": "hello"})
        assert r.status_code == 200
        assert seen["responses"]["model"] == "gpt-6-luna"

        r = client.post("/v1/assistants", json={"name": "Helper"})
        assert r.status_code == 200
        assert seen["assistant"]["model"] == "gpt-6-luna"


class TestFeatureAndStoreDefaults:
    def test_agents_default_model_and_available_models(self):
        assert agents_mod.DEFAULT_MODEL == "gpt-6-luna"
        assert "gpt-6-luna" in agents_mod.AVAILABLE_MODELS
        assert "gpt-6.2-sol" in agents_mod.AVAILABLE_MODELS
        assert "gpt-4o" not in agents_mod.AVAILABLE_MODELS
        assert "gpt-4o-mini" not in agents_mod.AVAILABLE_MODELS

        client = TestClient(Starlette(routes=agents_mod.AgentsCrudFeature().routes()))
        r = client.get("/api/agents/models")
        assert r.status_code == 200
        assert r.json()["default"] == "gpt-6-luna"

    def test_config_runtime_schema_and_defaults_endpoint(self):
        model_prop = CONFIG_SCHEMA["properties"]["model"]["properties"]["name"]
        assert model_prop["default"] == "gpt-6-luna"
        assert "gpt-6-luna" in model_prop["enum"]
        assert "gpt-6.2-sol" in model_prop["enum"]
        assert "gpt-4o" not in model_prop["enum"]
        assert "gpt-4o-mini" not in model_prop["enum"]

        client = TestClient(Starlette(routes=ConfigRuntimeFeature().routes()))
        r = client.get("/api/config/defaults")
        assert r.status_code == 200
        assert r.json()["defaults"]["model"]["name"] == "gpt-6-luna"

    def test_model_fallback_default_list_without_litellm(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "litellm", None)
        mgr = ModelFallbackManager()
        ids = [m["id"] for m in mgr.get_models()]
        assert "gpt-6-luna" in ids
        assert "gpt-6.2-sol" in ids
        assert "gpt-4o" not in ids
        assert "gpt-4o-mini" not in ids

    def test_realtime_and_config_store_defaults(self, tmp_path):
        assert OpenAIRealtimeManager.DEFAULT_TRANSCRIBE_MODEL == "gpt-transcribe"
        assert DeepgramRealtimeManager().think_model == "gpt-6-luna"

        store = YAMLConfigStore(tmp_path / "config.yaml")
        assert store.get_section("provider")["model"] == "gpt-6-luna"
