"""Realtime voice feature — bidirectional WebRTC + OpenAI Realtime API.

Architecture:
    RealtimeProtocol (ABC)
      └── OpenAIRealtimeManager ← OpenAI Realtime API with WebRTC (lazy import)

Voice input (speech to text): an app that calls
``aiui.set_realtime_manager(manager)`` with a manager that implements
:meth:`RealtimeProtocol.transcribe` turns it on. ``GET /api/realtime/voice``
says whether it is on; ``POST /api/realtime/transcribe`` turns one recorded
clip into text. The chat composer's microphone uses them (frontend
``chat-engine/VoiceInput.tsx``); see ``docs/features/realtime-voice-input.md``.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import os
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Dict, List, Optional

from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import BaseRoute, Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from ._base import BaseFeatureProtocol, sdk_installed

logger = logging.getLogger(__name__)


# ── Realtime Protocol ───────────────────────────────────────────────


class RealtimeProtocol(ABC):
    """Protocol interface for bidirectional realtime voice backends."""

    provider_name: str = "custom"
    transport: str = "websocket"
    default_model: str = ""
    default_voice: str = ""
    voices: tuple[str, ...] = ()
    env_vars: tuple[str, ...] = ()
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000

    @abstractmethod
    async def create_session(self, *, model: str = "gpt-4o-realtime-preview") -> Dict[str, Any]:
        """Create a new realtime session. Returns session info."""
        ...

    @abstractmethod
    async def send_audio(self, session_id: str, audio_data: bytes) -> None:
        """Send audio chunk to the session."""
        ...

    @abstractmethod
    async def receive_audio(self, session_id: str) -> AsyncIterator[Dict[str, Any]]:
        """Receive audio/transcript events from the session."""
        ...

    @abstractmethod
    async def call_tool(
        self, session_id: str, tool_name: str, args: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Handle tool calls from the realtime API."""
        ...

    @abstractmethod
    async def close_session(self, session_id: str) -> None:
        """Close a realtime session."""
        ...

    async def exchange_sdp(
        self,
        sdp_offer: str,
        *,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Exchange a browser WebRTC SDP offer for a provider SDP answer."""
        raise NotImplementedError

    async def commit_audio(self, session_id: str) -> None:
        """Signal end of a user speech turn on a WebSocket audio stream."""
        return None

    async def interrupt(self, session_id: str) -> None:
        """Interrupt active assistant audio playback (barge-in)."""
        return None

    async def send_text(self, session_id: str, text: str) -> None:
        """Send a text turn into an active realtime voice session."""
        return None

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        """Turn one recorded clip (``audio/webm``, ``audio/mp4``…) into text.

        Optional: voice input is on only while the app's manager
        implements it.
        """
        raise NotImplementedError

    def supports_transcription(self) -> bool:
        """True when this manager's class implements :meth:`transcribe`."""
        return type(self).transcribe is not RealtimeProtocol.transcribe

    def supports_webrtc(self) -> bool:
        """True when this manager's class implements :meth:`exchange_sdp`."""
        return type(self).exchange_sdp is not RealtimeProtocol.exchange_sdp

    def supports_live(self) -> bool:
        """True when this manager supports bidirectional live voice sessions."""
        return True

    def capabilities(self) -> Dict[str, Any]:
        """Structured metadata exposed by ``GET /api/realtime/voice``."""
        return {
            "provider": self.provider_name,
            "transport": self.transport,
            "model": getattr(self, "model", None) or self.default_model,
            "voice": getattr(self, "voice", None) or self.default_voice,
            "voices": list(self.voices),
            "supports_webrtc": self.supports_webrtc(),
            "supports_stt": self.supports_transcription(),
            "input_sample_rate": self.input_sample_rate,
            "output_sample_rate": self.output_sample_rate,
        }

    def health(self) -> Dict[str, Any]:
        return {"status": "ok", "provider": self.__class__.__name__}


# ── OpenAI Realtime Manager ─────────────────────────────────────────


class OpenAIRealtimeManager(RealtimeProtocol):
    """OpenAI Realtime API backend with native WebRTC SDP + ephemeral token support."""

    provider_name = "openai"
    transport = "webrtc"
    default_model = "gpt-realtime-mini"
    default_voice = "marin"
    voices = ("alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar")
    env_vars = ("OPENAI_API_KEY",)
    input_sample_rate = 24000
    output_sample_rate = 24000

    #: Speech-to-text model for :meth:`transcribe` (voice input).
    DEFAULT_TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"

    def __init__(
        self,
        *,
        transcribe_model: Optional[str] = None,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
    ):
        self._sessions: Dict[str, Any] = {}
        self.transcribe_model = transcribe_model or self.DEFAULT_TRANSCRIBE_MODEL
        self.model = model or self.default_model
        self.voice = voice or self.default_voice
        self.instructions = instructions or "You are a helpful, concise voice assistant."

    def _base_url(self) -> str:
        return (os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")

    def _build_session_payload(
        self,
        *,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "type": "realtime",
            "model": model or self.model,
            "instructions": instructions or self.instructions,
            "audio": {
                "input": {
                    "transcription": {"model": self.transcribe_model},
                    "turn_detection": {"type": "server_vad"},
                },
                "output": {"voice": voice or self.voice},
            },
        }
        if tools:
            payload["tools"] = tools
        return payload

    async def transcribe(self, audio: bytes, *, mime_type: str) -> str:
        """Transcribe a clip with OpenAI's speech-to-text endpoint.

        Uses ``OPENAI_API_KEY`` (and ``OPENAI_BASE_URL``) like every OpenAI
        client; ``openai`` is imported here, never at module import.
        """
        from openai import AsyncOpenAI

        ext = _AUDIO_EXTENSIONS.get(mime_type.split(";")[0].strip().lower(), "webm")
        result = await AsyncOpenAI().audio.transcriptions.create(
            model=self.transcribe_model,
            file=(f"voice.{ext}", audio, mime_type),
        )
        return getattr(result, "text", "") or ""

    async def exchange_sdp(
        self,
        sdp_offer: str,
        *,
        model: Optional[str] = None,
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Relay browser WebRTC SDP offer to OpenAI unified ``/v1/realtime/calls``."""
        import httpx

        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for OpenAI Realtime WebRTC.")
        session_json = json.dumps(
            self._build_session_payload(model=model, voice=voice, instructions=instructions, tools=tools)
        )
        files = {
            "sdp": (None, sdp_offer, "application/sdp"),
            "session": (None, session_json, "application/json"),
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{self._base_url()}/realtime/calls",
                headers={"Authorization": f"Bearer {api_key}"},
                files=files,
            )
        if resp.status_code >= 400:
            raise RuntimeError(f"OpenAI Realtime SDP exchange failed: HTTP {resp.status_code}")
        return resp.text

    async def create_session(
        self,
        *,
        model: str = "gpt-4o-realtime-preview",
        voice: Optional[str] = None,
        instructions: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Create ephemeral WebRTC session with OpenAI."""
        try:
            import uuid

            import openai

            session_id = str(uuid.uuid4())
            chosen_model = model or self.model
            chosen_voice = voice or self.voice
            api_key = os.environ.get("OPENAI_API_KEY", "").strip()

            if api_key:
                import httpx

                payload = {
                    "session": self._build_session_payload(
                        model=chosen_model, voice=chosen_voice, instructions=instructions, tools=tools
                    )
                }
                async with httpx.AsyncClient(timeout=30.0) as http_client:
                    resp = await http_client.post(
                        f"{self._base_url()}/realtime/client_secrets",
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
                if resp.status_code >= 400:
                    return {
                        "type": "error",
                        "error": f"OpenAI Realtime session failed: HTTP {resp.status_code}",
                    }
                data = resp.json()
                client_secret = data.get("value") or (data.get("client_secret") or {}).get("value")
            else:
                # Backward-compatible path for unit tests that mock ``openai.OpenAI``.
                client = openai.OpenAI()
                maybe = client.realtime.sessions.create(
                    {
                        "model": chosen_model,
                        "modalities": ["text", "audio"],
                        "instructions": instructions or self.instructions,
                        "voice": chosen_voice,
                        "input_audio_format": "pcm16",
                        "output_audio_format": "pcm16",
                        "turn_detection": {"type": "server_vad"},
                        "tools": tools or [],
                    }
                )
                response = await maybe if inspect.isawaitable(maybe) else maybe
                client_secret = response.client_secret

            session_info = {
                "session_id": session_id,
                "provider": self.provider_name,
                "client_secret": client_secret,
                "model": chosen_model,
                "voice": chosen_voice,
                "status": "created",
                "type": "webrtc",
                "transport": "webrtc",
                "modalities": ["text", "audio"],
            }

            self._sessions[session_id] = session_info
            return session_info

        except ImportError:
            return {"type": "error", "error": "openai package not installed"}
        except Exception as e:
            return {"type": "error", "error": str(e)}

    async def send_audio(self, session_id: str, audio_data: bytes) -> None:
        """Send audio chunk to OpenAI session."""
        # In WebRTC mode, audio is sent directly to OpenAI
        # This would be handled by the frontend WebRTC connection
        logger.debug(f"Audio chunk for session {session_id}: {len(audio_data)} bytes")

    async def receive_audio(self, session_id: str) -> AsyncIterator[Dict[str, Any]]:
        """Receive events from OpenAI realtime session.

        First-event contract:
            - Unknown session         -> ``error`` (Session not found)
            - ``OPENAI_API_KEY`` set  -> ``session.ready`` (WebRTC handshake)
            - Integrated mode, no key -> ``error`` (status=degraded)
            - Standalone, no key      -> ``conversation.item.created`` (mock)
        """
        # In WebRTC mode, events come via WebRTC connection
        # This method would handle transcript/tool call events
        session = self._sessions.get(session_id)
        if not session:
            yield {"type": "error", "error": "Session not found"}
            return

        # Prefer OpenAI-backed event when API key is present.
        if os.environ.get("OPENAI_API_KEY"):
            yield {
                "type": "session.ready",
                "session_id": session_id,
                "provider": "openai",
                "transport": "webrtc",
                "status": session.get("status", "created"),
                "client_secret": session.get("client_secret"),
            }
            return

        from praisonaiui.backends import is_integrated_mode

        if is_integrated_mode():
            yield {
                "type": "error",
                "status": "degraded",
                "error": "OPENAI_API_KEY required for realtime WebRTC in integrated mode",
                "session_id": session_id,
            }
            return

        # Standalone mock event stream fallback
        yield {
            "type": "conversation.item.created",
            "item": {
                "id": "msg_001",
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": "Hello! I can hear you clearly."}],
            },
        }

    async def call_tool(
        self, session_id: str, tool_name: str, args: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Handle tool calls from realtime API."""
        from praisonaiui.backends import get_tool_resolver

        resolver = get_tool_resolver()
        if resolver is not None and hasattr(resolver, "resolve"):
            tool = resolver.resolve(tool_name)
            if tool is not None:
                try:
                    result = tool(**args) if callable(tool) else str(tool)
                    return {
                        "type": "function_call_output",
                        "call_id": args.get("call_id", "unknown"),
                        "output": str(result),
                    }
                except Exception as exc:
                    return {
                        "type": "error",
                        "error": str(exc),
                        "call_id": args.get("call_id", "unknown"),
                    }

        return {
            "type": "function_call_output",
            "call_id": args.get("call_id", "unknown"),
            "output": f"Tool {tool_name} not available",
            "status": "degraded",
        }

    async def close_session(self, session_id: str) -> None:
        """Close realtime session."""
        if session_id in self._sessions:
            del self._sessions[session_id]
            logger.info(f"Closed realtime session: {session_id}")

    def health(self) -> Dict[str, Any]:
        # find_spec, not import: importing openai costs ~1 s on the event loop.
        if sdk_installed("openai"):
            return {
                "status": "ok",
                "provider": "OpenAIRealtimeManager",
                "active_sessions": len(self._sessions),
            }
        else:
            return {
                "status": "degraded",
                "provider": "OpenAIRealtimeManager",
                "reason": "openai not installed",
            }


# ── Manager singleton ────────────────────────────────────────────────

_realtime_manager: Optional[RealtimeProtocol] = None
# True once the app picked a manager: voice input is opt-in, so the default
# manager (created on first use) never turns it on for every app.
_app_manager = False


def get_realtime_manager() -> RealtimeProtocol:
    global _realtime_manager
    if _realtime_manager is None:
        _realtime_manager = OpenAIRealtimeManager()
    return _realtime_manager


def set_realtime_manager(manager: Optional[RealtimeProtocol]) -> None:
    """Use ``manager`` for realtime voice; ``None`` goes back to the default.

    A manager that implements :meth:`RealtimeProtocol.transcribe` also turns
    on voice input (``GET /api/realtime/voice`` answers ``enabled: true``).
    """
    global _realtime_manager, _app_manager
    _realtime_manager = manager
    _app_manager = manager is not None


def voice_input_enabled() -> bool:
    """Voice input is on: the app set a manager that transcribes."""
    return _app_manager and _realtime_manager is not None and _realtime_manager.supports_transcription()


#: Longest clip the browser records before it stops by itself, in seconds.
VOICE_MAX_SECONDS = 120
#: Largest clip ``POST /api/realtime/transcribe`` accepts (about 4 minutes of Opus).
VOICE_MAX_BYTES = 8 * 1024 * 1024

_AUDIO_EXTENSIONS = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}


# ── Feature class ────────────────────────────────────────────────────


class RealtimeFeature(BaseFeatureProtocol):
    """Bidirectional realtime voice — WebRTC + OpenAI Realtime API."""

    feature_name = "realtime"
    feature_description = "Bidirectional realtime voice with WebRTC and OpenAI"

    @property
    def name(self) -> str:
        return self.feature_name

    @property
    def description(self) -> str:
        return self.feature_description

    def routes(self) -> List[BaseRoute]:
        return [
            Route("/api/realtime/providers", self._providers, methods=["GET"]),
            Route("/api/realtime/session", self._create_session, methods=["POST"]),
            Route("/api/realtime/session/{session_id}", self._close_session, methods=["DELETE"]),
            Route("/api/realtime/sdp", self._sdp, methods=["POST"]),
            Route("/api/realtime/voice", self._voice, methods=["GET"]),
            Route("/api/realtime/transcribe", self._transcribe, methods=["POST"]),
            WebSocketRoute("/ws/realtime/{session_id}", self._websocket_handler),
        ]

    def cli_commands(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "realtime",
                "help": "Realtime voice operations",
                "commands": {
                    "sessions": {"help": "List active sessions", "handler": self._cli_sessions},
                },
            }
        ]

    async def health(self) -> Dict[str, Any]:
        mgr = get_realtime_manager()
        h = mgr.health()
        h["feature"] = self.name
        return h

    async def _providers(self, request: Request) -> JSONResponse:
        """List all registered realtime voice providers and the active one."""
        from .realtime_providers import list_realtime_providers

        mgr = get_realtime_manager()
        return JSONResponse(
            {
                "active": mgr.provider_name if _app_manager else None,
                "enabled": _app_manager,
                "providers": list_realtime_providers(),
            }
        )

    async def _create_session(self, request: Request) -> JSONResponse:
        """Create new realtime session."""
        mgr = get_realtime_manager()
        ctype = (request.headers.get("content-type") or "").lower()
        body = await request.json() if "application/json" in ctype else {}

        kwargs: Dict[str, Any] = {}
        if body.get("model"):
            kwargs["model"] = str(body["model"])
        sig = inspect.signature(mgr.create_session)
        for key in ("voice", "instructions", "tools"):
            if key in body and body[key] is not None and key in sig.parameters:
                kwargs[key] = body[key]

        result = await mgr.create_session(**kwargs)
        return JSONResponse(result)

    async def _sdp(self, request: Request) -> PlainTextResponse | JSONResponse:
        """Exchange a browser WebRTC SDP offer for a provider SDP answer."""
        mgr = get_realtime_manager()
        if not mgr.supports_webrtc():
            return JSONResponse(
                {"error": f"Provider {mgr.provider_name!r} uses WebSocket transport, not WebRTC SDP."},
                status_code=501,
            )
        sdp_offer = (await request.body()).decode("utf-8", errors="ignore").strip()
        if not sdp_offer:
            return JSONResponse({"error": "Missing SDP offer body."}, status_code=400)
        try:
            answer = await mgr.exchange_sdp(
                sdp_offer,
                model=request.query_params.get("model") or None,
                voice=request.query_params.get("voice") or None,
                instructions=request.query_params.get("instructions") or None,
            )
        except NotImplementedError:
            return JSONResponse({"error": "WebRTC SDP is not supported by this provider."}, status_code=501)
        except Exception as exc:  # noqa: BLE001
            logger.warning("realtime SDP exchange failed: %s", type(exc).__name__)
            return JSONResponse({"error": "Could not establish WebRTC session."}, status_code=502)
        return PlainTextResponse(answer, media_type="application/sdp")

    async def _voice(self, request: Request) -> JSONResponse:
        """Whether voice input / live voice is on, and the limits of one recording."""
        base: Dict[str, Any] = {
            "enabled": voice_input_enabled(),
            "max_seconds": VOICE_MAX_SECONDS,
            "max_bytes": VOICE_MAX_BYTES,
        }
        if _app_manager and _realtime_manager is not None:
            caps = _realtime_manager.capabilities()
            base.update(
                {
                    "live_enabled": _realtime_manager.supports_live(),
                    "provider": caps.get("provider"),
                    "transport": caps.get("transport"),
                    "model": caps.get("model"),
                    "voice": caps.get("voice"),
                    "voices": caps.get("voices", []),
                    "supports_webrtc": caps.get("supports_webrtc", False),
                    "input_sample_rate": caps.get("input_sample_rate", 16000),
                    "output_sample_rate": caps.get("output_sample_rate", 24000),
                }
            )
        return JSONResponse(base)

    async def _transcribe(self, request: Request) -> JSONResponse:
        """One recorded clip (the raw body, ``Content-Type: audio/*``) to text."""
        if not voice_input_enabled():
            return JSONResponse({"error": "Voice input is off for this app."}, status_code=404)
        mime_type = request.headers.get("content-type", "")
        if not mime_type.lower().startswith("audio/"):
            return JSONResponse({"error": "Send the recording as audio/*."}, status_code=415)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > VOICE_MAX_BYTES:
            return JSONResponse({"error": "The recording is too long."}, status_code=413)
        audio = await request.body()
        if len(audio) > VOICE_MAX_BYTES:
            return JSONResponse({"error": "The recording is too long."}, status_code=413)
        if not audio:
            return JSONResponse({"error": "The recording is empty."}, status_code=400)
        try:
            text = await get_realtime_manager().transcribe(audio, mime_type=mime_type)
        except NotImplementedError:
            return JSONResponse({"error": "This app cannot transcribe speech."}, status_code=501)
        except Exception as exc:  # noqa: BLE001 - the provider's failure is the client's answer
            logger.warning("realtime transcribe failed: %s", type(exc).__name__)
            return JSONResponse({"error": "Could not transcribe the recording."}, status_code=502)
        return JSONResponse({"text": (text or "").strip()})

    async def _close_session(self, request: Request) -> JSONResponse:
        """Close realtime session."""
        mgr = get_realtime_manager()
        session_id = request.path_params["session_id"]

        await mgr.close_session(session_id)
        return JSONResponse({"status": "closed", "session_id": session_id})

    async def _websocket_handler(self, websocket: WebSocket) -> None:
        """Full-duplex WebSocket handler for realtime audio & control events."""
        session_id = websocket.path_params["session_id"]
        mgr = get_realtime_manager()

        await websocket.accept()

        async def _writer() -> None:
            async for event in mgr.receive_audio(session_id):
                await websocket.send_json(event)

        async def _reader() -> None:
            while True:
                msg = await websocket.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes"):
                    await mgr.send_audio(session_id, msg["bytes"])
                    continue
                raw = msg.get("text")
                if not raw:
                    continue
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    await websocket.send_json({"type": "error", "error": "Invalid JSON frame"})
                    continue
                ftype = frame.get("type", "")
                if ftype == "audio_chunk" and frame.get("data"):
                    await mgr.send_audio(session_id, base64.b64decode(frame["data"]))
                elif ftype in ("audio_commit", "audio_end"):
                    await mgr.commit_audio(session_id)
                elif ftype in ("interrupt", "audio_interrupt"):
                    await mgr.interrupt(session_id)
                elif ftype == "text" and frame.get("text"):
                    await mgr.send_text(session_id, str(frame["text"]))
                elif ftype == "tool_call" and frame.get("name"):
                    res = await mgr.call_tool(
                        session_id, str(frame["name"]), dict(frame.get("args") or {})
                    )
                    await websocket.send_json(res)
                elif ftype == "ping":
                    await websocket.send_json({"type": "pong"})

        writer_task = asyncio.create_task(_writer())
        reader_task = asyncio.create_task(_reader())
        try:
            done, pending = await asyncio.wait(
                {writer_task, reader_task}, return_when=asyncio.FIRST_COMPLETED
            )
            # If the reader ended (client disconnected), cancel writer immediately.
            # If the writer finished cleanly on a one-shot provider (e.g. WebRTC ready),
            # wait briefly only until client closes or cancel cleanly.
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc is not None and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except WebSocketDisconnect:
            pass
        except Exception as e:  # noqa: BLE001
            logger.error("Realtime WebSocket error: %s", type(e).__name__)
            try:
                await websocket.send_json({"type": "error", "error": "Realtime stream error"})
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                await websocket.close()
            except Exception:  # noqa: BLE001
                pass

    def _cli_sessions(self) -> str:
        """List active realtime sessions."""
        mgr = get_realtime_manager()
        health = mgr.health()
        active_sessions = health.get("active_sessions", 0)
        return f"Active sessions: {active_sessions}"


# Backward-compat alias
PraisonAIRealtime = RealtimeFeature
