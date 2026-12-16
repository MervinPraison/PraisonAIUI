"""Multi-provider realtime voice backends for PraisonAIUI.

All optional dependencies (``httpx``, ``websockets``, ``openai``, etc.) are
imported lazily inside method bodies so importing this module never pulls in
heavy SDKs or slows down ``import praisonaiui`` (ARCHITECTURE R10).

Built-in providers (registered in :data:`REALTIME_PROVIDERS`):
    - ``openai``      — OpenAI Realtime (WebRTC + WebSocket)
    - ``gemini``      — Google Gemini Multimodal Live API (WebSocket PCM16)
    - ``xai``         — xAI Grok Voice Agent (WebSocket PCM16)
    - ``azure``       — Azure OpenAI Realtime (WebRTC + WebSocket)
    - ``elevenlabs``  — ElevenLabs Conversational AI (WebSocket PCM16 + Scribe STT)
    - ``deepgram``    — Deepgram Voice Agent API (WebSocket PCM16 + Nova-3 STT)
    - ``groq``        — Groq Ultra-Fast Whisper + LLM/Agent + TTS pipeline
    - ``assemblyai``  — AssemblyAI STT + Agent + TTS pipeline
    - ``cartesia``    — Cartesia Sonic-2 ultra-low-latency TTS + STT + Agent pipeline
    - ``pipeline``    — Universal STT -> PraisonAI Agent / @aiui.reply -> TTS pipeline
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import struct
import uuid
import wave
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Type

from .realtime import OpenAIRealtimeManager, RealtimeProtocol

logger = logging.getLogger(__name__)


def _pcm16_to_wav(pcm: bytes, *, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Wrap raw signed 16-bit little-endian PCM bytes in a standard RIFF WAV header."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _wav_to_pcm16(wav_bytes: bytes) -> tuple[bytes, int]:
    """Extract raw PCM16 frames and sample rate from a WAV payload."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            return wf.readframes(wf.getnframes()), wf.getframerate()
    except (wave.Error, EOFError, struct.error):
        return wav_bytes, 24000


async def _default_agent_reply(prompt: str, session_id: str) -> str:
    """Run the active PraisonAIUI provider (or @aiui.reply) and collect text."""
    from praisonaiui.server import get_provider

    provider = get_provider()
    parts: List[str] = []
    final_content = ""
    async for ev in provider.run(prompt, session_id=session_id):
        etype = getattr(ev, "type", None)
        name = getattr(etype, "value", str(etype or ""))
        token = getattr(ev, "token", None)
        content = getattr(ev, "content", None)
        if name == "run_content" and token:
            parts.append(str(token))
        elif name == "run_completed" and content:
            final_content = str(content)
    return (final_content or "".join(parts)).strip()


async def _resolve_and_call_tool(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch a realtime tool call through the registered ToolResolver."""
    from praisonaiui.backends import get_tool_resolver

    call_id = str(args.get("call_id", "unknown"))
    resolver = get_tool_resolver()
    if resolver is not None and hasattr(resolver, "resolve"):
        tool = resolver.resolve(tool_name)
        if tool is not None:
            try:
                call_args = {k: v for k, v in args.items() if k != "call_id"}
                result = tool(**call_args) if callable(tool) else str(tool)
                if asyncio.iscoroutine(result):
                    result = await result
                return {"type": "function_call_output", "call_id": call_id, "output": str(result)}
            except Exception as exc:  # noqa: BLE001
                return {"type": "error", "error": str(exc), "call_id": call_id}
    return {
        "type": "function_call_output",
        "call_id": call_id,
        "output": f"Tool {tool_name} not available",
        "status": "degraded",
    }


# ── Shared WebSocket Bridge Base ──────────────────────────────────────


class _WSBridgeRealtimeManager(RealtimeProtocol):
    """Base for native bidirectional WebSocket realtime voice providers."""

    provider_name: str = "websocket"
    transport: str = "websocket"
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    env_vars: tuple[str, ...] = ()

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
    ) -> None:
        self._api_key = api_key
        self.model = model or self.default_model
        self.voice = voice or self.default_voice
        self.instructions = instructions or "You are a helpful, concise voice assistant."
        self._sessions: Dict[str, Dict[str, Any]] = {}

    def _get_api_key(self) -> str:
        if self._api_key:
            return self._api_key
        for name in self.env_vars:
            val = os.environ.get(name, "").strip()
            if val:
                return val
        return ""

    async def _connect_upstream(self, session: Dict[str, Any]) -> None:
        """Open upstream WebSocket, run handshake, and pump inbound events into session['queue']."""
        raise NotImplementedError

    async def _send_upstream_audio(self, session: Dict[str, Any], audio_data: bytes) -> None:
        raise NotImplementedError

    async def _send_upstream_text(self, session: Dict[str, Any], text: str) -> None:
        return None

    async def _send_upstream_interrupt(self, session: Dict[str, Any]) -> None:
        return None

    async def _send_upstream_commit(self, session: Dict[str, Any]) -> None:
        return None

    async def create_session(
        self,
        *,
        model: str = "",
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        key = self._get_api_key()
        if not key:
            env_hint = " or ".join(self.env_vars) or "API key"
            return {"type": "error", "error": f"Set {env_hint} for {self.provider_name} realtime."}
        session_id = str(uuid.uuid4())
        session: Dict[str, Any] = {
            "session_id": session_id,
            "provider": self.provider_name,
            "model": model or self.model,
            "voice": voice or self.voice,
            "instructions": instructions or self.instructions,
            "tools": tools or [],
            "status": "created",
            "type": "websocket",
            "transport": "websocket",
            "input_sample_rate": self.input_sample_rate,
            "output_sample_rate": self.output_sample_rate,
            "modalities": ["text", "audio"],
            "queue": asyncio.Queue(),
            "ws": None,
            "task": None,
        }
        self._sessions[session_id] = session
        return {k: v for k, v in session.items() if k not in ("queue", "ws", "task")}

    async def send_audio(self, session_id: str, audio_data: bytes) -> None:
        session = self._sessions.get(session_id)
        if not session or not session.get("ws"):
            return
        await self._send_upstream_audio(session, audio_data)

    async def send_text(self, session_id: str, text: str) -> None:
        session = self._sessions.get(session_id)
        if not session or not session.get("ws"):
            return
        await self._send_upstream_text(session, text)

    async def commit_audio(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if not session or not session.get("ws"):
            return
        await self._send_upstream_commit(session)

    async def interrupt(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if not session:
            return
        if session.get("ws"):
            await self._send_upstream_interrupt(session)
        await session["queue"].put({"type": "audio_interrupt", "session_id": session_id})

    async def receive_audio(self, session_id: str) -> AsyncIterator[Dict[str, Any]]:
        session = self._sessions.get(session_id)
        if not session:
            yield {"type": "error", "error": "Session not found"}
            return
        if session.get("task") is None:
            session["task"] = asyncio.create_task(self._connect_upstream(session))
        q: asyncio.Queue = session["queue"]
        while True:
            event = await q.get()
            if event is None:
                break
            yield event

    async def call_tool(
        self, session_id: str, tool_name: str, args: Dict[str, Any]
    ) -> Dict[str, Any]:
        return await _resolve_and_call_tool(tool_name, args)

    async def close_session(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if not session:
            return
        ws = session.get("ws")
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
        task = session.get("task")
        if task is not None and not task.done():
            task.cancel()
        await session["queue"].put(None)

    def health(self) -> Dict[str, Any]:
        has_key = bool(self._get_api_key())
        return {
            "status": "ok" if has_key else "degraded",
            "provider": self.__class__.__name__,
            "provider_id": self.provider_name,
            "transport": self.transport,
            "configured": has_key,
            "active_sessions": len(self._sessions),
        }


# ── 1. Google Gemini Multimodal Live ──────────────────────────────────


class GeminiLiveRealtimeManager(_WSBridgeRealtimeManager):
    """Google Gemini Multimodal Live API (native bidirectional audio WebSocket)."""

    provider_name = "gemini"
    default_model = "gemini-2.5-flash-native-audio-latest"
    default_voice = "Puck"
    voices = ("Puck", "Charon", "Kore", "Fenrir", "Aoede")
    input_sample_rate = 16000
    output_sample_rate = 24000
    env_vars = ("GEMINI_API_KEY", "GOOGLE_API_KEY")

    WS_URL = (
        "wss://generativelanguage.googleapis.com/ws/"
        "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
    )
    REST_BASE = "https://generativelanguage.googleapis.com/v1beta"

    def _model_path(self, model: str) -> str:
        return model if model.startswith("models/") else f"models/{model}"

    async def _connect_upstream(self, session: Dict[str, Any]) -> None:
        q: asyncio.Queue = session["queue"]
        try:
            import websockets
        except ImportError:
            await q.put({"type": "error", "error": "websockets package not installed"})
            await q.put(None)
            return

        key = self._get_api_key()
        url = f"{self.WS_URL}?key={key}"
        setup_msg: Dict[str, Any] = {
            "setup": {
                "model": self._model_path(session["model"]),
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {"voiceName": session["voice"]},
                        }
                    },
                },
                "systemInstruction": {
                    "parts": [{"text": session["instructions"]}],
                },
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
            }
        }
        try:
            async with websockets.connect(url, max_size=None) as ws:
                session["ws"] = ws
                await ws.send(json.dumps(setup_msg))
                async for raw in ws:
                    msg = json.loads(raw)
                    if "setupComplete" in msg:
                        await q.put(
                            {
                                "type": "session.ready",
                                "session_id": session["session_id"],
                                "provider": self.provider_name,
                                "transport": "websocket",
                                "input_sample_rate": self.input_sample_rate,
                                "output_sample_rate": self.output_sample_rate,
                            }
                        )
                        continue
                    sc = msg.get("serverContent") or {}
                    if sc.get("interrupted"):
                        await q.put({"type": "audio_interrupt", "session_id": session["session_id"]})
                    in_tr = sc.get("inputTranscription") or {}
                    if in_tr.get("text"):
                        await q.put(
                            {
                                "type": "transcript",
                                "role": "user",
                                "text": in_tr["text"],
                                "final": bool(sc.get("turnComplete")),
                            }
                        )
                    out_tr = sc.get("outputTranscription") or {}
                    if out_tr.get("text"):
                        await q.put(
                            {
                                "type": "transcript",
                                "role": "assistant",
                                "text": out_tr["text"],
                                "final": bool(sc.get("turnComplete")),
                            }
                        )
                    for part in (sc.get("modelTurn") or {}).get("parts") or []:
                        inline = part.get("inlineData") or {}
                        if inline.get("data") and str(inline.get("mimeType", "")).startswith("audio/"):
                            await q.put(
                                {
                                    "type": "audio_chunk",
                                    "data": inline["data"],
                                    "sample_rate": self.output_sample_rate,
                                    "mime_type": inline.get("mimeType", "audio/pcm;rate=24000"),
                                }
                            )
                        elif part.get("text") and not part.get("thought"):
                            await q.put(
                                {
                                    "type": "transcript",
                                    "role": "assistant",
                                    "text": part["text"],
                                    "final": False,
                                }
                            )
                    if sc.get("turnComplete"):
                        await q.put({"type": "turn_complete"})
                    tc = msg.get("toolCall") or {}
                    for call in tc.get("functionCalls") or []:
                        result = await self.call_tool(
                            session["session_id"],
                            call.get("name", ""),
                            {**(call.get("args") or {}), "call_id": call.get("id", "")},
                        )
                        await ws.send(
                            json.dumps(
                                {
                                    "toolResponse": {
                                        "functionResponses": [
                                            {
                                                "id": call.get("id", ""),
                                                "name": call.get("name", ""),
                                                "response": {"output": result.get("output", "")},
                                            }
                                        ]
                                    }
                                }
                            )
                        )
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("Gemini Live session error: %s", type(exc).__name__)
            await q.put({"type": "error", "error": f"Gemini Live error: {type(exc).__name__}"})
        finally:
            session["ws"] = None
            await q.put(None)

    async def _send_upstream_audio(self, session: Dict[str, Any], audio_data: bytes) -> None:
        ws = session.get("ws")
        if ws is None:
            return
        await ws.send(
            json.dumps(
                {
                    "realtimeInput": {
                        "mediaChunks": [
                            {
                                "mimeType": f"audio/pcm;rate={self.input_sample_rate}",
                                "data": base64.b64encode(audio_data).decode("ascii"),
                            }
                        ]
                    }
                }
            )
        )

    async def _send_upstream_text(self, session: Dict[str, Any], text: str) -> None:
        ws = session.get("ws")
        if ws is None:
            return
        await ws.send(
            json.dumps(
                {
                    "clientContent": {
                        "turns": [{"role": "user", "parts": [{"text": text}]}],
                        "turnComplete": True,
                    }
                }
            )
        )

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        """Transcribe a recorded audio clip using Gemini 2.5 Flash."""
        import httpx

        key = self._get_api_key()
        if not key:
            raise RuntimeError("GEMINI_API_KEY not set")
        clean_mime = mime_type.split(";")[0].strip().lower() or "audio/webm"
        url = f"{self.REST_BASE}/models/gemini-2.5-flash:generateContent?key={key}"
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": "Transcribe this audio verbatim. Return only the spoken text."},
                        {
                            "inline_data": {
                                "mime_type": clean_mime,
                                "data": base64.b64encode(audio).decode("ascii"),
                            }
                        },
                    ]
                }
            ]
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        return "".join(str(p.get("text", "")) for p in parts).strip()


# ── 2. xAI Grok Voice Agent ───────────────────────────────────────────


class XAIRealtimeManager(_WSBridgeRealtimeManager):
    """xAI Grok Voice Agent API (OpenAI-Realtime-compatible WebSocket)."""

    provider_name = "xai"
    default_model = "grok-2-realtime"
    default_voice = "Ara"
    voices = ("Ara", "Rex", "Sal", "Eve", "Leo")
    input_sample_rate = 24000
    output_sample_rate = 24000
    env_vars = ("XAI_API_KEY",)

    WS_URL = "wss://api.x.ai/v1/realtime"
    CLIENT_SECRETS_URL = "https://api.x.ai/v1/realtime/client_secrets"

    async def _connect_upstream(self, session: Dict[str, Any]) -> None:
        q: asyncio.Queue = session["queue"]
        try:
            import websockets
        except ImportError:
            await q.put({"type": "error", "error": "websockets package not installed"})
            await q.put(None)
            return

        headers = {"Authorization": f"Bearer {self._get_api_key()}"}
        try:
            async with websockets.connect(self.WS_URL, additional_headers=headers, max_size=None) as ws:
                session["ws"] = ws
                await ws.send(
                    json.dumps(
                        {
                            "type": "session.update",
                            "session": {
                                "voice": session["voice"],
                                "instructions": session["instructions"],
                                "turn_detection": {"type": "server_vad"},
                                "audio": {
                                    "input": {"format": {"type": "audio/pcm", "rate": self.input_sample_rate}},
                                    "output": {"format": {"type": "audio/pcm", "rate": self.output_sample_rate}},
                                },
                            },
                        }
                    )
                )
                await q.put(
                    {
                        "type": "session.ready",
                        "session_id": session["session_id"],
                        "provider": self.provider_name,
                        "transport": "websocket",
                        "input_sample_rate": self.input_sample_rate,
                        "output_sample_rate": self.output_sample_rate,
                    }
                )
                async for raw in ws:
                    ev = json.loads(raw)
                    etype = ev.get("type", "")
                    if etype in ("response.output_audio.delta", "response.audio.delta") and ev.get("delta"):
                        await q.put(
                            {
                                "type": "audio_chunk",
                                "data": ev["delta"],
                                "sample_rate": self.output_sample_rate,
                            }
                        )
                    elif etype in ("response.output_audio_transcript.delta", "response.audio_transcript.delta"):
                        await q.put({"type": "transcript", "role": "assistant", "text": ev.get("delta", ""), "final": False})
                    elif etype == "conversation.item.input_audio_transcription.completed":
                        await q.put({"type": "transcript", "role": "user", "text": ev.get("transcript", ""), "final": True})
                    elif etype == "input_audio_buffer.speech_started":
                        await q.put({"type": "audio_interrupt", "session_id": session["session_id"]})
                    elif etype == "response.done":
                        await q.put({"type": "turn_complete"})
                    elif etype == "error":
                        await q.put({"type": "error", "error": str((ev.get("error") or {}).get("message", "xAI error"))})
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("xAI realtime error: %s", type(exc).__name__)
            await q.put({"type": "error", "error": f"xAI realtime error: {type(exc).__name__}"})
        finally:
            session["ws"] = None
            await q.put(None)

    async def _send_upstream_audio(self, session: Dict[str, Any], audio_data: bytes) -> None:
        await session["ws"].send(
            json.dumps(
                {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(audio_data).decode("ascii"),
                }
            )
        )

    async def _send_upstream_commit(self, session: Dict[str, Any]) -> None:
        await session["ws"].send(json.dumps({"type": "input_audio_buffer.commit"}))
        await session["ws"].send(json.dumps({"type": "response.create"}))

    async def _send_upstream_interrupt(self, session: Dict[str, Any]) -> None:
        await session["ws"].send(json.dumps({"type": "response.cancel"}))

    async def _send_upstream_text(self, session: Dict[str, Any], text: str) -> None:
        await session["ws"].send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": text}],
                    },
                }
            )
        )
        await session["ws"].send(json.dumps({"type": "response.create"}))


# ── 3. Azure OpenAI Realtime ──────────────────────────────────────────


class AzureOpenAIRealtimeManager(OpenAIRealtimeManager):
    """Azure OpenAI Realtime API (WebRTC + WebSocket)."""

    provider_name = "azure"
    transport = "webrtc"
    default_model = "gpt-realtime-2.1"
    default_voice = "alloy"
    env_vars = ("AZURE_OPENAI_API_KEY", "AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_DEPLOYMENT")

    def __init__(
        self,
        *,
        endpoint: Optional[str] = None,
        api_key: Optional[str] = None,
        deployment: Optional[str] = None,
        region: Optional[str] = None,
        api_version: str = "2025-04-01-preview",
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        transcribe_model: Optional[str] = None,
    ) -> None:
        super().__init__(
            transcribe_model=transcribe_model,
            model=deployment or os.environ.get("AZURE_OPENAI_DEPLOYMENT", self.default_model),
            voice=voice or self.default_voice,
            instructions=instructions,
        )
        self._endpoint = (endpoint or os.environ.get("AZURE_OPENAI_ENDPOINT", "")).rstrip("/")
        self._api_key = api_key or os.environ.get("AZURE_OPENAI_API_KEY", "")
        self._region = (region or os.environ.get("AZURE_OPENAI_REGION", "eastus2")).strip()
        self._api_version = api_version

    def _cfg(self) -> tuple[str, str, str]:
        endpoint = (self._endpoint or os.environ.get("AZURE_OPENAI_ENDPOINT", "")).rstrip("/")
        key = self._api_key or os.environ.get("AZURE_OPENAI_API_KEY", "")
        dep = self.model or os.environ.get("AZURE_OPENAI_DEPLOYMENT", self.default_model)
        return endpoint, key, dep

    async def create_session(
        self,
        *,
        model: str = "",
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        import httpx

        endpoint, key, dep = self._cfg()
        if not endpoint or not key:
            return {
                "type": "error",
                "error": "Set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_KEY for Azure Realtime.",
            }
        deployment = model or dep
        url = f"{endpoint}/openai/realtimeapi/sessions?api-version={self._api_version}"
        body = {"model": deployment, "voice": voice or self.voice}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers={"api-key": key, "Content-Type": "application/json"}, json=body)
        if resp.status_code >= 400:
            return {"type": "error", "error": f"Azure Realtime session failed: HTTP {resp.status_code}"}
        data = resp.json()
        secret = data.get("client_secret", {})
        token = secret.get("value") if isinstance(secret, dict) else secret
        session_id = str(uuid.uuid4())
        info = {
            "session_id": session_id,
            "provider": self.provider_name,
            "client_secret": token,
            "model": deployment,
            "voice": voice or self.voice,
            "status": "created",
            "type": "webrtc",
            "transport": "webrtc",
            "modalities": ["text", "audio"],
        }
        self._sessions[session_id] = info
        return info

    async def exchange_sdp(
        self,
        sdp_offer: str,
        *,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        import httpx

        session = await self.create_session(model=model or "", voice=voice, instructions=instructions, tools=tools)
        if session.get("type") == "error" or not session.get("client_secret"):
            raise RuntimeError(session.get("error") or "Azure Realtime session failed")
        rtc_url = (
            f"https://{self._region}.realtimeapi-preview.ai.azure.com/v1/realtimertc"
            f"?model={session['model']}"
        )
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                rtc_url,
                headers={
                    "Authorization": f"Bearer {session['client_secret']}",
                    "Content-Type": "application/sdp",
                },
                content=sdp_offer.encode("utf-8"),
            )
            resp.raise_for_status()
            return resp.text

    def health(self) -> Dict[str, Any]:
        endpoint, key, _ = self._cfg()
        ok = bool(endpoint and key)
        return {
            "status": "ok" if ok else "degraded",
            "provider": "AzureOpenAIRealtimeManager",
            "provider_id": self.provider_name,
            "transport": self.transport,
            "configured": ok,
            "active_sessions": len(self._sessions),
        }


# ── 4. ElevenLabs Conversational AI ───────────────────────────────────


class ElevenLabsRealtimeManager(_WSBridgeRealtimeManager):
    """ElevenLabs Conversational AI (signed WebSocket + Scribe STT)."""

    provider_name = "elevenlabs"
    default_model = "eleven_flash_v2_5"
    default_voice = "Rachel"
    voices = ("Rachel", "Adam", "Bella", "Antoni", "Elli", "Josh")
    input_sample_rate = 16000
    output_sample_rate = 16000
    env_vars = ("ELEVENLABS_API_KEY",)

    SIGNED_URL_API = "https://api.elevenlabs.io/v1/convai/conversation/get_signed_url"
    STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"

    def __init__(
        self,
        *,
        agent_id: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
    ) -> None:
        super().__init__(api_key=api_key, model=model, voice=voice, instructions=instructions)
        self.agent_id = agent_id or os.environ.get("ELEVENLABS_AGENT_ID", "")

    async def _connect_upstream(self, session: Dict[str, Any]) -> None:
        q: asyncio.Queue = session["queue"]
        try:
            import httpx
            import websockets
        except ImportError:
            await q.put({"type": "error", "error": "httpx and websockets packages required"})
            await q.put(None)
            return

        agent_id = self.agent_id or os.environ.get("ELEVENLABS_AGENT_ID", "")
        if not agent_id:
            await q.put({"type": "error", "error": "Set ELEVENLABS_AGENT_ID for ElevenLabs Conversational AI."})
            await q.put(None)
            return
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r = await client.get(
                    self.SIGNED_URL_API,
                    params={"agent_id": agent_id},
                    headers={"xi-api-key": self._get_api_key()},
                )
                r.raise_for_status()
                signed_url = r.json()["signed_url"]

            async with websockets.connect(signed_url, max_size=None) as ws:
                session["ws"] = ws
                await q.put(
                    {
                        "type": "session.ready",
                        "session_id": session["session_id"],
                        "provider": self.provider_name,
                        "transport": "websocket",
                        "input_sample_rate": self.input_sample_rate,
                        "output_sample_rate": self.output_sample_rate,
                    }
                )
                async for raw in ws:
                    ev = json.loads(raw)
                    etype = ev.get("type", "")
                    if etype == "ping":
                        event_id = (ev.get("ping_event") or {}).get("event_id")
                        await ws.send(json.dumps({"type": "pong", "event_id": event_id}))
                    elif etype == "audio":
                        b64 = (ev.get("audio_event") or {}).get("audio_base_64")
                        if b64:
                            await q.put({"type": "audio_chunk", "data": b64, "sample_rate": self.output_sample_rate})
                    elif etype == "user_transcript":
                        text = (ev.get("user_transcription_event") or {}).get("user_transcript", "")
                        if text:
                            await q.put({"type": "transcript", "role": "user", "text": text, "final": True})
                    elif etype == "agent_response":
                        text = (ev.get("agent_response_event") or {}).get("agent_response", "")
                        if text:
                            await q.put({"type": "transcript", "role": "assistant", "text": text, "final": True})
                    elif etype == "interruption":
                        await q.put({"type": "audio_interrupt", "session_id": session["session_id"]})
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("ElevenLabs realtime error: %s", type(exc).__name__)
            await q.put({"type": "error", "error": f"ElevenLabs error: {type(exc).__name__}"})
        finally:
            session["ws"] = None
            await q.put(None)

    async def _send_upstream_audio(self, session: Dict[str, Any], audio_data: bytes) -> None:
        await session["ws"].send(
            json.dumps({"user_audio_chunk": base64.b64encode(audio_data).decode("ascii")})
        )

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        """Transcribe speech via ElevenLabs Scribe."""
        import httpx

        key = self._get_api_key()
        if not key:
            raise RuntimeError("ELEVENLABS_API_KEY not set")
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                self.STT_URL,
                headers={"xi-api-key": key},
                data={"model_id": "scribe_v1"},
                files={"file": ("voice.webm", audio, mime_type)},
            )
            resp.raise_for_status()
            return str(resp.json().get("text", "")).strip()


# ── 5. Deepgram Voice Agent ───────────────────────────────────────────


class DeepgramRealtimeManager(_WSBridgeRealtimeManager):
    """Deepgram Voice Agent API (Nova-3 STT + LLM + Aura-2 TTS over one WebSocket)."""

    provider_name = "deepgram"
    default_model = "nova-3"
    default_voice = "aura-2-thalia-en"
    voices = ("aura-2-thalia-en", "aura-2-orpheus-en", "aura-2-luna-en", "aura-2-arcas-en")
    input_sample_rate = 16000
    output_sample_rate = 24000
    env_vars = ("DEEPGRAM_API_KEY",)

    WS_URL = "wss://agent.deepgram.com/v1/agent/converse"
    STT_URL = "https://api.deepgram.com/v1/listen"

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        think_provider: str = "open_ai",
        think_model: str = "gpt-4o-mini",
    ) -> None:
        super().__init__(api_key=api_key, model=model, voice=voice, instructions=instructions)
        self.think_provider = think_provider
        self.think_model = think_model

    async def _connect_upstream(self, session: Dict[str, Any]) -> None:
        q: asyncio.Queue = session["queue"]
        try:
            import websockets
        except ImportError:
            await q.put({"type": "error", "error": "websockets package not installed"})
            await q.put(None)
            return

        headers = {"Authorization": f"Token {self._get_api_key()}"}
        settings = {
            "type": "Settings",
            "audio": {
                "input": {"encoding": "linear16", "sample_rate": self.input_sample_rate},
                "output": {"encoding": "linear16", "sample_rate": self.output_sample_rate, "container": "none"},
            },
            "agent": {
                "listen": {"provider": {"type": "deepgram", "model": session["model"]}},
                "think": {
                    "provider": {"type": self.think_provider, "model": self.think_model},
                    "prompt": session["instructions"],
                },
                "speak": {"provider": {"type": "deepgram", "model": session["voice"]}},
            },
        }
        try:
            async with websockets.connect(self.WS_URL, additional_headers=headers, max_size=None) as ws:
                session["ws"] = ws
                await ws.send(json.dumps(settings))
                await q.put(
                    {
                        "type": "session.ready",
                        "session_id": session["session_id"],
                        "provider": self.provider_name,
                        "transport": "websocket",
                        "input_sample_rate": self.input_sample_rate,
                        "output_sample_rate": self.output_sample_rate,
                    }
                )
                async for raw in ws:
                    if isinstance(raw, (bytes, bytearray)):
                        await q.put(
                            {
                                "type": "audio_chunk",
                                "data": base64.b64encode(bytes(raw)).decode("ascii"),
                                "sample_rate": self.output_sample_rate,
                            }
                        )
                        continue
                    ev = json.loads(raw)
                    etype = ev.get("type", "")
                    if etype == "ConversationText":
                        await q.put(
                            {
                                "type": "transcript",
                                "role": "user" if ev.get("role") == "user" else "assistant",
                                "text": ev.get("content", ""),
                                "final": True,
                            }
                        )
                    elif etype == "UserStartedSpeaking":
                        await q.put({"type": "audio_interrupt", "session_id": session["session_id"]})
                    elif etype == "Error":
                        await q.put({"type": "error", "error": str(ev.get("description", "Deepgram error"))})
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.warning("Deepgram realtime error: %s", type(exc).__name__)
            await q.put({"type": "error", "error": f"Deepgram error: {type(exc).__name__}"})
        finally:
            session["ws"] = None
            await q.put(None)

    async def _send_upstream_audio(self, session: Dict[str, Any], audio_data: bytes) -> None:
        await session["ws"].send(audio_data)

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        """Transcribe speech via Deepgram Nova-3."""
        import httpx

        key = self._get_api_key()
        if not key:
            raise RuntimeError("DEEPGRAM_API_KEY not set")
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                self.STT_URL,
                params={"model": self.model or self.default_model, "smart_format": "true"},
                headers={"Authorization": f"Token {key}", "Content-Type": mime_type},
                content=audio,
            )
            resp.raise_for_status()
            data = resp.json()
        alts = (((data.get("results") or {}).get("channels") or [{}])[0]).get("alternatives") or [{}]
        return str(alts[0].get("transcript", "")).strip()


# ── 6. Universal Pipeline (STT -> Agent -> TTS) + Groq / AssemblyAI / Cartesia ──


class PipelineRealtimeManager(RealtimeProtocol):
    """Composable STT -> Any PraisonAI Agent / @aiui.reply -> TTS realtime voice manager.

    Streams PCM16 microphone audio over ``/ws/realtime/{session_id}``, transcribes
    on ``audio_commit``, calls the active PraisonAI provider (or custom ``responder``),
    and streams synthesized PCM16 audio + transcripts back with barge-in support.
    """

    provider_name = "pipeline"
    transport = "websocket"
    default_model = "praisonai-pipeline"
    default_voice = "default"
    voices = ("default", "alloy", "nova", "shimmer")
    input_sample_rate = 16000
    output_sample_rate = 24000
    env_vars: tuple[str, ...] = ()

    def __init__(
        self,
        *,
        stt: Optional[Callable[[bytes, str], Awaitable[str]]] = None,
        responder: Optional[Callable[[str, str], Awaitable[str]]] = None,
        tts: Optional[Callable[[str, str], Awaitable[tuple[bytes, int]]]] = None,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> None:
        self._stt = stt
        self._responder = responder
        self._tts = tts
        self.model = model or self.default_model
        self.voice = voice or self.default_voice
        self._api_key = api_key
        self._sessions: Dict[str, Dict[str, Any]] = {}

    def _get_api_key(self) -> str:
        if self._api_key:
            return self._api_key
        for name in self.env_vars:
            val = os.environ.get(name, "").strip()
            if val:
                return val
        return ""

    async def create_session(
        self,
        *,
        model: str = "",
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        session_id = str(uuid.uuid4())
        session: Dict[str, Any] = {
            "session_id": session_id,
            "provider": self.provider_name,
            "model": model or self.model,
            "voice": voice or self.voice,
            "status": "created",
            "type": "websocket",
            "transport": "websocket",
            "input_sample_rate": self.input_sample_rate,
            "output_sample_rate": self.output_sample_rate,
            "modalities": ["text", "audio"],
            "buffer": bytearray(),
            "queue": asyncio.Queue(),
            "active_task": None,
        }
        self._sessions[session_id] = session
        await session["queue"].put(
            {
                "type": "session.ready",
                "session_id": session_id,
                "provider": self.provider_name,
                "transport": "websocket",
                "input_sample_rate": self.input_sample_rate,
                "output_sample_rate": self.output_sample_rate,
            }
        )
        return {k: v for k, v in session.items() if k not in ("buffer", "queue", "active_task")}

    async def send_audio(self, session_id: str, audio_data: bytes) -> None:
        session = self._sessions.get(session_id)
        if session is not None and audio_data:
            session["buffer"].extend(audio_data)

    async def _run_turn(self, session: Dict[str, Any], user_text: str) -> None:
        q: asyncio.Queue = session["queue"]
        sid = session["session_id"]
        try:
            await q.put({"type": "transcript", "role": "user", "text": user_text, "final": True})
            reply = await (
                self._responder(user_text, sid)
                if self._responder is not None
                else _default_agent_reply(user_text, sid)
            )
            if not reply:
                await q.put({"type": "turn_complete"})
                return
            await q.put({"type": "transcript", "role": "assistant", "text": reply, "final": True})
            pcm, sr = await self.synthesize_pcm(reply, voice=session["voice"])
            if pcm:
                chunk_size = 9600
                for idx in range(0, len(pcm), chunk_size):
                    await q.put(
                        {
                            "type": "audio_chunk",
                            "data": base64.b64encode(pcm[idx : idx + chunk_size]).decode("ascii"),
                            "sample_rate": sr,
                        }
                    )
            await q.put({"type": "turn_complete"})
        except asyncio.CancelledError:
            await q.put({"type": "audio_interrupt", "session_id": sid})
        except Exception as exc:  # noqa: BLE001
            logger.warning("Pipeline turn failed (%s): %s", self.provider_name, type(exc).__name__)
            await q.put({"type": "error", "error": f"Voice pipeline error: {type(exc).__name__}"})

    async def commit_audio(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if not session or not session["buffer"]:
            return
        pcm = bytes(session["buffer"])
        session["buffer"].clear()
        wav_data = _pcm16_to_wav(pcm, sample_rate=self.input_sample_rate)
        text = (await self.transcribe(wav_data, mime_type="audio/wav")).strip()
        if not text:
            return
        await self.interrupt(session_id)
        session["active_task"] = asyncio.create_task(self._run_turn(session, text))

    async def send_text(self, session_id: str, text: str) -> None:
        session = self._sessions.get(session_id)
        if not session or not text.strip():
            return
        await self.interrupt(session_id)
        session["active_task"] = asyncio.create_task(self._run_turn(session, text.strip()))

    async def interrupt(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if not session:
            return
        task = session.get("active_task")
        if task is not None and not task.done():
            task.cancel()
        session["active_task"] = None

    async def receive_audio(self, session_id: str) -> AsyncIterator[Dict[str, Any]]:
        session = self._sessions.get(session_id)
        if not session:
            yield {"type": "error", "error": "Session not found"}
            return
        q: asyncio.Queue = session["queue"]
        while True:
            event = await q.get()
            if event is None:
                break
            yield event

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        if self._stt is not None:
            return await self._stt(audio, mime_type)
        return await OpenAIRealtimeManager().transcribe(audio, mime_type=mime_type)

    async def synthesize_pcm(self, text: str, *, voice: str = "default") -> tuple[bytes, int]:
        if self._tts is not None:
            return await self._tts(text, voice)
        return b"", self.output_sample_rate

    async def call_tool(
        self, session_id: str, tool_name: str, args: Dict[str, Any]
    ) -> Dict[str, Any]:
        return await _resolve_and_call_tool(tool_name, args)

    async def close_session(self, session_id: str) -> None:
        session = self._sessions.pop(session_id, None)
        if not session:
            return
        task = session.get("active_task")
        if task is not None and not task.done():
            task.cancel()
        await session["queue"].put(None)

    def health(self) -> Dict[str, Any]:
        has_key = True if not self.env_vars else bool(self._get_api_key())
        return {
            "status": "ok" if has_key else "degraded",
            "provider": self.__class__.__name__,
            "provider_id": self.provider_name,
            "transport": self.transport,
            "configured": has_key,
            "active_sessions": len(self._sessions),
        }


class GroqRealtimeManager(PipelineRealtimeManager):
    """Groq Ultra-Fast Voice (whisper-large-v3-turbo STT + Agent + Orpheus/PlayAI TTS)."""

    provider_name = "groq"
    default_model = "whisper-large-v3-turbo"
    default_voice = "autumn"
    voices = ("autumn", "diana", "hannah", "austin", "daniel", "troy")
    env_vars = ("GROQ_API_KEY",)

    STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
    TTS_URL = "https://api.groq.com/openai/v1/audio/speech"

    def __init__(self, *, tts_model: str = "canopylabs/orpheus-v1-english", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.tts_model = tts_model

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        import httpx

        key = self._get_api_key()
        if not key:
            raise RuntimeError("GROQ_API_KEY not set")
        ext = "wav" if "wav" in mime_type else "webm"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                self.STT_URL,
                headers={"Authorization": f"Bearer {key}"},
                data={"model": self.model or self.default_model},
                files={"file": (f"voice.{ext}", audio, mime_type)},
            )
            resp.raise_for_status()
            return str(resp.json().get("text", "")).strip()

    async def synthesize_pcm(self, text: str, *, voice: str = "autumn") -> tuple[bytes, int]:
        if self._tts is not None:
            return await self._tts(text, voice)
        import httpx

        key = self._get_api_key()
        if not key:
            return b"", self.output_sample_rate
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                self.TTS_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": self.tts_model,
                    "voice": voice or self.default_voice,
                    "input": text,
                    "response_format": "wav",
                },
            )
            resp.raise_for_status()
            return _wav_to_pcm16(resp.content)


class AssemblyAIRealtimeManager(PipelineRealtimeManager):
    """AssemblyAI Universal STT + PraisonAI Agent + TTS pipeline."""

    provider_name = "assemblyai"
    default_model = "universal"
    default_voice = "default"
    env_vars = ("ASSEMBLYAI_API_KEY",)

    BASE_URL = "https://api.assemblyai.com/v2"

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        import httpx

        key = self._get_api_key()
        if not key:
            raise RuntimeError("ASSEMBLYAI_API_KEY not set")
        headers = {"authorization": key}
        async with httpx.AsyncClient(timeout=60.0) as client:
            up = await client.post(f"{self.BASE_URL}/upload", headers=headers, content=audio)
            up.raise_for_status()
            audio_url = up.json()["upload_url"]
            tr = await client.post(
                f"{self.BASE_URL}/transcript",
                headers=headers,
                json={"audio_url": audio_url, "speech_models": [self.model or self.default_model]},
            )
            tr.raise_for_status()
            tid = tr.json()["id"]
            for _ in range(60):
                poll = await client.get(f"{self.BASE_URL}/transcript/{tid}", headers=headers)
                poll.raise_for_status()
                data = poll.json()
                if data.get("status") == "completed":
                    return str(data.get("text", "")).strip()
                if data.get("status") == "error":
                    raise RuntimeError(data.get("error", "AssemblyAI transcription failed"))
                await asyncio.sleep(0.5)
        raise TimeoutError("AssemblyAI transcription timed out")


class CartesiaRealtimeManager(PipelineRealtimeManager):
    """Cartesia Sonic-2 ultra-low-latency TTS + STT + PraisonAI Agent pipeline."""

    provider_name = "cartesia"
    default_model = "sonic-2"
    default_voice = "a0e99841-438c-4a64-b679-ae501e7d6091"
    voices = ("a0e99841-438c-4a64-b679-ae501e7d6091",)
    env_vars = ("CARTESIA_API_KEY",)

    TTS_URL = "https://api.cartesia.ai/tts/bytes"
    API_VERSION = "2024-06-10"

    async def synthesize_pcm(self, text: str, *, voice: str = "") -> tuple[bytes, int]:
        if self._tts is not None:
            return await self._tts(text, voice)
        import httpx

        key = self._get_api_key()
        if not key:
            return b"", self.output_sample_rate
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                self.TTS_URL,
                headers={
                    "X-API-Key": key,
                    "Cartesia-Version": self.API_VERSION,
                    "Content-Type": "application/json",
                },
                json={
                    "model_id": self.model or self.default_model,
                    "transcript": text,
                    "voice": {"mode": "id", "id": voice or self.default_voice},
                    "output_format": {
                        "container": "raw",
                        "encoding": "pcm_s16le",
                        "sample_rate": self.output_sample_rate,
                    },
                },
            )
            resp.raise_for_status()
            return resp.content, self.output_sample_rate


# ── Provider Registry & Factory ───────────────────────────────────────

REALTIME_PROVIDERS: Dict[str, Type[RealtimeProtocol]] = {
    "openai": OpenAIRealtimeManager,
    "gemini": GeminiLiveRealtimeManager,
    "xai": XAIRealtimeManager,
    "azure": AzureOpenAIRealtimeManager,
    "elevenlabs": ElevenLabsRealtimeManager,
    "deepgram": DeepgramRealtimeManager,
    "groq": GroqRealtimeManager,
    "assemblyai": AssemblyAIRealtimeManager,
    "cartesia": CartesiaRealtimeManager,
    "pipeline": PipelineRealtimeManager,
}


def register_realtime_provider(name: str, manager_cls: Type[RealtimeProtocol]) -> None:
    """Register a custom realtime voice provider by short name."""
    key = name.strip().lower()
    if not key:
        raise ValueError("Provider name cannot be empty")
    REALTIME_PROVIDERS[key] = manager_cls


def create_realtime_manager(provider: str = "openai", **kwargs: Any) -> RealtimeProtocol:
    """Instantiate a registered realtime voice manager by provider name."""
    key = provider.strip().lower()
    cls = REALTIME_PROVIDERS.get(key)
    if cls is None:
        supported = ", ".join(sorted(REALTIME_PROVIDERS))
        raise ValueError(f"Unknown realtime provider {provider!r}. Supported: {supported}")
    return cls(**kwargs)


def list_realtime_providers() -> List[Dict[str, Any]]:
    """Return metadata for every registered realtime voice provider."""
    items: List[Dict[str, Any]] = []
    for name, cls in REALTIME_PROVIDERS.items():
        env_vars = tuple(getattr(cls, "env_vars", ()))
        configured = True if not env_vars else any(bool(os.environ.get(v, "").strip()) for v in env_vars)
        items.append(
            {
                "id": name,
                "class": cls.__name__,
                "transport": getattr(cls, "transport", "websocket"),
                "default_model": getattr(cls, "default_model", ""),
                "default_voice": getattr(cls, "default_voice", ""),
                "voices": list(getattr(cls, "voices", ())),
                "env_vars": list(env_vars),
                "configured": configured,
                "supports_webrtc": cls.exchange_sdp is not RealtimeProtocol.exchange_sdp,
                "supports_stt": cls.transcribe is not RealtimeProtocol.transcribe,
            }
        )
    return items
