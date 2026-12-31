"""OpenAI-Compatible API feature for PraisonAIUI.

Provides /v1/* routes that are compatible with OpenAI SDK clients.
Wraps praisonai.capabilities functions as HTTP endpoints.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict
from typing import Any, Dict, List

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from ._base import BaseFeatureProtocol

DEFAULT_CHAT_MODEL = "gpt-6-luna"
DEFAULT_TTS_MODEL = "gpt-audio-1.5"
DEFAULT_STT_MODEL = "gpt-transcribe"
DEFAULT_MODERATION_MODEL = "omni-moderation-latest"

_AUDIO_TYPES = {
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
    "pcm": "audio/pcm",
}


async def _upload_tuple(file) -> tuple:
    """A multipart upload in the ``(name, bytes, type)`` form the SDK accepts."""
    return (file.filename, await file.read(), file.content_type)


def _jsonable(value: Any) -> Any:
    """``value`` with any SDK model objects inside it turned into plain dicts."""
    return json.loads(
        json.dumps(value, default=lambda o: o.model_dump() if hasattr(o, "model_dump") else str(o))
    )


def _flags(values: Any, kind: type) -> Dict[str, Any]:
    """The ``kind`` entries of a moderation mapping.

    Some SDK versions fill these mappings with ``dict`` methods instead.
    """
    return {k: v for k, v in dict(values or {}).items() if isinstance(v, kind)}


def _missing_file() -> JSONResponse:
    return JSONResponse(
        {"error": {"message": "'file' is required", "type": "invalid_request_error"}},
        status_code=400,
    )


def _file_not_found(file_id: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": f"File not found: {file_id}", "type": "not_found"}},
        status_code=404,
    )


def _default_embedding_model() -> str:
    """Resolve the default embedding model from environment."""
    return os.environ.get(
        "AIUI_EMBEDDING_MODEL",
        os.environ.get("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small"),
    )


def _embedding_fallback_models() -> list[str]:
    """Resolve the embedding fallback chain from environment."""
    raw = os.environ.get(
        "AIUI_EMBEDDING_FALLBACK_MODELS",
        "text-embedding-ada-002,text-embedding-3-small",
    )
    return [m.strip() for m in raw.split(",") if m.strip()]


def _is_model_not_found(err: BaseException) -> bool:
    """Heuristically detect embedding model access / not-found errors."""
    msg = str(err).lower()
    return (
        "does not have access" in msg
        or "model_not_found" in msg
        or "does not exist" in msg
        or "notfounderror" in msg
    )


# Lazy import capabilities
_capabilities = None


def _get_capabilities():
    """Lazy load praisonai.capabilities."""
    global _capabilities
    if _capabilities is None:
        try:
            from praisonai import capabilities

            _capabilities = capabilities
        except ImportError:
            _capabilities = None
    return _capabilities


def _result_to_dict(result) -> Dict[str, Any]:
    """Convert a dataclass result to dict."""
    if hasattr(result, "__dataclass_fields__"):
        return asdict(result)
    return result if isinstance(result, dict) else {"result": str(result)}


def _chat_completion_kwargs(body: Dict[str, Any]) -> Dict[str, Any]:
    """Build ``achat_completion`` kwargs shared by streaming and non-streaming chat."""
    kwargs: Dict[str, Any] = {
        "messages": body.get("messages", []),
        "model": body.get("model", DEFAULT_CHAT_MODEL),
        "temperature": body.get("temperature", 1.0),
        "max_tokens": body.get("max_tokens"),
        "tools": body.get("tools"),
        "tool_choice": body.get("tool_choice"),
    }
    if body.get("parallel_tool_calls") is not None:
        kwargs["parallel_tool_calls"] = body["parallel_tool_calls"]
    return kwargs


def _stream_tool_calls(tool_calls: List[Any]) -> List[Dict[str, Any]]:
    """Format tool calls as OpenAI streaming ``delta.tool_calls`` items."""
    formatted: List[Dict[str, Any]] = []
    for idx, raw in enumerate(tool_calls):
        if isinstance(raw, dict):
            tc = raw
        elif hasattr(raw, "model_dump"):
            tc = raw.model_dump()
        elif hasattr(raw, "__dataclass_fields__"):
            tc = asdict(raw)
        else:
            fn_obj = getattr(raw, "function", None)
            tc = {
                "id": getattr(raw, "id", None),
                "type": getattr(raw, "type", "function"),
                "function": (
                    {
                        "name": getattr(fn_obj, "name", ""),
                        "arguments": getattr(fn_obj, "arguments", ""),
                    }
                    if fn_obj is not None
                    else None
                ),
            }
        entry: Dict[str, Any] = {"index": tc.get("index", idx)}
        if tc.get("id") is not None:
            entry["id"] = tc["id"]
        entry["type"] = tc.get("type") or "function"
        fn = tc.get("function")
        if isinstance(fn, dict):
            args = fn.get("arguments", "")
            if not isinstance(args, str):
                args = json.dumps(args)
            entry["function"] = {"name": fn.get("name", ""), "arguments": args}
        formatted.append(entry)
    return formatted


class OpenAIAPIFeature(BaseFeatureProtocol):
    """OpenAI-compatible API endpoints at /v1/*."""

    feature_name = "openai_api"
    feature_description = "OpenAI-compatible API endpoints"

    @property
    def name(self) -> str:
        return self.feature_name

    @property
    def description(self) -> str:
        return self.feature_description

    def routes(self) -> List[Route]:
        return [
            # Chat completions
            Route("/v1/chat/completions", self._chat_completions, methods=["POST"]),
            # Completions (legacy)
            Route("/v1/completions", self._completions, methods=["POST"]),
            # Embeddings
            Route("/v1/embeddings", self._embeddings, methods=["POST"]),
            # Images
            Route("/v1/images/generations", self._image_generate, methods=["POST"]),
            # Audio
            Route("/v1/audio/transcriptions", self._transcribe, methods=["POST"]),
            Route("/v1/audio/speech", self._speech, methods=["POST"]),
            # Moderations
            Route("/v1/moderations", self._moderations, methods=["POST"]),
            # Models
            Route("/v1/models", self._list_models, methods=["GET"]),
            Route("/v1/models/{model_id}", self._get_model, methods=["GET"]),
            # Responses (OpenAI Responses API)
            Route("/v1/responses", self._responses, methods=["POST"]),
            # Files
            Route("/v1/files", self._list_files, methods=["GET"]),
            Route("/v1/files", self._upload_file, methods=["POST"]),
            Route("/v1/files/{file_id}", self._get_file, methods=["GET"]),
            Route("/v1/files/{file_id}", self._delete_file, methods=["DELETE"]),
            # Assistants
            Route("/v1/assistants", self._list_assistants, methods=["GET"]),
            Route("/v1/assistants", self._create_assistant, methods=["POST"]),
            # API info
            Route("/v1", self._api_info, methods=["GET"]),
        ]

    def openapi(self) -> Dict[str, Dict[str, Any]]:
        """Request bodies for GET /api/openapi.json (the API Reference page)."""

        def body(props: Dict[str, Any], required: List[str], example: Dict[str, Any]) -> Dict[str, Any]:
            schema = {"type": "object", "properties": props, "required": required}
            return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema, "example": example}}}}

        model = {"type": "string", "description": "Model name"}
        text = {"type": "string"}
        messages = {
            "type": "array",
            "items": {"type": "object", "properties": {"role": text, "content": text}, "required": ["role", "content"]},
        }
        hello = [{"role": "user", "content": "Hello!"}]
        return {
            "POST /v1/chat/completions": body(
                {"model": model, "messages": messages, "temperature": {"type": "number"},
                 "max_tokens": {"type": "integer"}, "stream": {"type": "boolean"}},
                ["messages"], {"model": DEFAULT_CHAT_MODEL, "messages": hello},
            ),
            "POST /v1/completions": body({"model": model, "prompt": text}, ["prompt"], {"prompt": "Say hello"}),
            "POST /v1/embeddings": body({"model": model, "input": text}, ["input"], {"input": "Hello"}),
            "POST /v1/responses": body(
                {"model": model, "input": text, "instructions": text}, ["input"], {"input": "Hello!"}
            ),
            "POST /v1/moderations": body({"input": text}, ["input"], {"input": "Hello"}),
        }

    def cli_commands(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "openai-api",
                "help": "OpenAI-compatible API management",
                "commands": {
                    "info": {"help": "Show API info", "handler": self._cli_info},
                },
            }
        ]

    async def health(self) -> Dict[str, Any]:
        from ._gateway_helpers import gateway_health

        caps = _get_capabilities()
        return {
            "status": "ok" if caps else "degraded",
            "feature": self.name,
            "capabilities_available": caps is not None,
            **gateway_health(),
        }

    # ── Core endpoints ───────────────────────────────────────────────

    async def _chat_completions(self, request: Request) -> JSONResponse | StreamingResponse:
        """POST /v1/chat/completions — OpenAI-compatible chat completions."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()
        stream = body.get("stream", False)

        try:
            if stream:
                return await self._stream_chat_completion(caps, body)

            call_kwargs = _chat_completion_kwargs(body)
            result = await caps.achat_completion(**call_kwargs)
            tool_calls = getattr(result, "tool_calls", None)

            # Format as OpenAI response
            response = {
                "id": result.id or f"chatcmpl-{uuid.uuid4().hex[:8]}",
                "object": "chat.completion",
                "created": int(time.time()),
                "model": result.model or call_kwargs["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": result.role,
                            "content": result.content,
                        },
                        "finish_reason": result.finish_reason
                        or ("tool_calls" if tool_calls else "stop"),
                    }
                ],
                "usage": result.usage
                or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            }

            if tool_calls:
                response["choices"][0]["message"]["tool_calls"] = tool_calls

            return JSONResponse(response)

        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _stream_chat_completion(self, caps, body) -> StreamingResponse:
        """Stream chat completion response."""
        call_kwargs = _chat_completion_kwargs(body)

        async def generate():
            try:
                result = await caps.achat_completion(
                    **call_kwargs,
                    stream=False,  # We simulate streaming
                )

                chunk_id = getattr(result, "id", None) or f"chatcmpl-{uuid.uuid4().hex[:8]}"
                model = getattr(result, "model", None) or call_kwargs["model"]
                role = getattr(result, "role", None) or "assistant"
                created = int(time.time())
                sent_role = False

                def _chunk(delta: Dict[str, Any], finish_reason: str | None = None) -> str:
                    payload = {
                        "id": chunk_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": delta,
                                "finish_reason": finish_reason,
                            }
                        ],
                    }
                    return f"data: {json.dumps(payload)}\n\n"

                # Send content in chunks
                content = result.content or ""
                for i in range(0, len(content), 20):
                    delta: Dict[str, Any] = {"content": content[i : i + 20]}
                    if not sent_role:
                        delta["role"] = role
                        sent_role = True
                    yield _chunk(delta)

                # Send tool calls if present
                tool_calls = getattr(result, "tool_calls", None) or []
                for tc_delta in _stream_tool_calls(tool_calls):
                    delta = {"tool_calls": [tc_delta]}
                    if not sent_role:
                        delta["role"] = role
                        sent_role = True
                    yield _chunk(delta)

                # Send final chunk
                finish_reason = getattr(result, "finish_reason", None) or (
                    "tool_calls" if tool_calls else "stop"
                )
                yield _chunk({}, finish_reason=finish_reason)
                yield "data: [DONE]\n\n"

            except Exception as e:
                yield f"data: {json.dumps({'error': str(e)})}\n\n"

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    async def _completions(self, request: Request) -> JSONResponse:
        """POST /v1/completions — Legacy text completions."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()
        prompt = body.get("prompt", "")
        model = body.get("model", DEFAULT_CHAT_MODEL)

        try:
            result = await caps.atext_completion(
                prompt=prompt,
                model=model,
                temperature=body.get("temperature", 1.0),
                max_tokens=body.get("max_tokens"),
            )

            return JSONResponse(
                {
                    "id": result.id or f"cmpl-{uuid.uuid4().hex[:8]}",
                    "object": "text_completion",
                    "created": int(time.time()),
                    "model": result.model or model,
                    "choices": [
                        {
                            "text": result.content or "",
                            "index": 0,
                            "finish_reason": result.finish_reason or "stop",
                        }
                    ],
                    "usage": result.usage
                    or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                }
            )
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _embeddings(self, request: Request) -> JSONResponse:
        """POST /v1/embeddings — Create embeddings."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()
        input_text = body.get("input", "")
        model = body.get("model") or _default_embedding_model()

        candidates = [model]
        for fallback in _embedding_fallback_models():
            if fallback not in candidates:
                candidates.append(fallback)

        last_err: BaseException | None = None
        for candidate in candidates:
            try:
                result = await caps.aembed(
                    input=input_text,
                    model=candidate,
                )
                data = _result_to_dict(result)
                return JSONResponse(
                    {
                        "object": "list",
                        "data": [
                            {"object": "embedding", "index": i, "embedding": vector}
                            for i, vector in enumerate(data.get("embeddings") or [])
                        ],
                        "model": candidate,
                        "usage": data.get("usage") or {"prompt_tokens": 0, "total_tokens": 0},
                    }
                )
            except Exception as e:
                last_err = e
                if not _is_model_not_found(e):
                    break

        if last_err is not None and _is_model_not_found(last_err):
            return JSONResponse(
                {
                    "error": {
                        "message": (
                            f"Embedding model unavailable: {last_err}. "
                            "Set AIUI_EMBEDDING_MODEL to a model your project can access "
                            "(e.g. text-embedding-ada-002)."
                        ),
                        "type": "model_not_found",
                    }
                },
                status_code=503,
            )
        return JSONResponse(
            {"error": {"message": str(last_err), "type": "api_error"}}, status_code=500
        )

    async def _image_generate(self, request: Request) -> JSONResponse:
        """POST /v1/images/generations — Generate images."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()
        prompt = body.get("prompt", "")
        model = body.get("model", "gpt-image-2.5-flare")

        try:
            result = await caps.aimage_generate(
                prompt=prompt,
                model=model,
                n=body.get("n", 1),
                size=body.get("size", "1024x1024"),
            )

            images = [
                {
                    key: getattr(image, key)
                    for key in ("url", "b64_json", "revised_prompt")
                    if getattr(image, key, None)
                }
                for image in result
            ]
            return JSONResponse({"created": int(time.time()), "data": images})
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _transcribe(self, request: Request) -> JSONResponse:
        """POST /v1/audio/transcriptions — Transcribe audio."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        # Handle multipart form data
        form = await request.form()
        file = form.get("file")
        if not hasattr(file, "read"):
            return _missing_file()
        model = form.get("model", DEFAULT_STT_MODEL)

        try:
            result = await caps.atranscribe(
                audio=await _upload_tuple(file),
                model=model,
                language=form.get("language"),
                prompt=form.get("prompt"),
            )

            data = _result_to_dict(result)
            return JSONResponse({"text": data.get("text", "")})
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _speech(self, request: Request) -> JSONResponse:
        """POST /v1/audio/speech — Text to speech."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()

        response_format = body.get("response_format", "mp3")

        try:
            result = await caps.aspeech(
                text=body.get("input", ""),
                model=body.get("model", DEFAULT_TTS_MODEL),
                voice=body.get("voice", "alloy"),
                response_format=response_format,
                speed=body.get("speed", 1.0),
            )

            # Like OpenAI, the reply is the audio itself, not JSON.
            return Response(
                result.audio,
                media_type=_AUDIO_TYPES.get(response_format, "application/octet-stream"),
            )
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _moderations(self, request: Request) -> JSONResponse:
        """POST /v1/moderations — Content moderation."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()

        model = body.get("model", DEFAULT_MODERATION_MODEL)

        try:
            result = await caps.amoderate(input=body.get("input", ""), model=model)

            return JSONResponse(
                {
                    "id": f"modr-{uuid.uuid4().hex[:8]}",
                    "model": model,
                    "results": [
                        {
                            "flagged": item.flagged,
                            "categories": _flags(item.categories, bool),
                            "category_scores": _flags(item.category_scores, float),
                        }
                        for item in result
                    ],
                }
            )
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _responses(self, request: Request) -> JSONResponse:
        """POST /v1/responses — OpenAI Responses API."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()

        try:
            result = await caps.aresponses_create(
                input=body.get("input", ""),
                model=body.get("model", DEFAULT_CHAT_MODEL),
                instructions=body.get("instructions"),
            )

            return JSONResponse(_jsonable(_result_to_dict(result)))
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    # ── Models ───────────────────────────────────────────────────────

    async def _list_models(self, request: Request) -> JSONResponse:
        """GET /v1/models — List available models."""
        models = [
            {"id": "gpt-6-luna", "object": "model", "owned_by": "openai"},
            {"id": "gpt-6.2-sol", "object": "model", "owned_by": "openai"},
            {"id": "gpt-6.1-terra", "object": "model", "owned_by": "openai"},
            {"id": "claude-sonnet-5-5", "object": "model", "owned_by": "anthropic"},
            {"id": "claude-haiku-5-5", "object": "model", "owned_by": "anthropic"},
            {"id": "gemini-3.8-flash", "object": "model", "owned_by": "google"},
            {"id": "gemini-3.5-flash-lite", "object": "model", "owned_by": "google"},
            {"id": "text-embedding-3-small", "object": "model", "owned_by": "openai"},
            {"id": "text-embedding-3-large", "object": "model", "owned_by": "openai"},
            {"id": "gpt-image-2.5-flare", "object": "model", "owned_by": "openai"},
            {"id": "gpt-transcribe", "object": "model", "owned_by": "openai"},
            {"id": "gpt-audio-1.5", "object": "model", "owned_by": "openai"},
        ]
        return JSONResponse({"object": "list", "data": models})

    async def _get_model(self, request: Request) -> JSONResponse:
        """GET /v1/models/{model_id} — Get model info."""
        model_id = request.path_params["model_id"]
        return JSONResponse(
            {
                "id": model_id,
                "object": "model",
                "created": int(time.time()),
                "owned_by": "praisonai",
            }
        )

    # ── Files ────────────────────────────────────────────────────────

    async def _list_files(self, request: Request) -> JSONResponse:
        """GET /v1/files — List files."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse({"object": "list", "data": []})

        try:
            result = await caps.afile_list()
            return JSONResponse(
                {"object": "list", "data": [_result_to_dict(item) for item in result]}
            )
        except Exception:
            return JSONResponse({"object": "list", "data": []})

    async def _upload_file(self, request: Request) -> JSONResponse:
        """POST /v1/files — Upload a file."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        form = await request.form()
        file = form.get("file")
        if not hasattr(file, "read"):
            return _missing_file()
        purpose = form.get("purpose", "assistants")

        try:
            result = await caps.afile_create(file=await _upload_tuple(file), purpose=purpose)
            return JSONResponse(_result_to_dict(result))
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _get_file(self, request: Request) -> JSONResponse:
        """GET /v1/files/{file_id} — Get file info."""
        caps = _get_capabilities()
        file_id = request.path_params["file_id"]

        if not caps:
            return JSONResponse(
                {"error": {"message": "File not found", "type": "not_found"}}, status_code=404
            )

        try:
            result = await caps.afile_retrieve(file_id=file_id)
            return JSONResponse(_result_to_dict(result))
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    async def _delete_file(self, request: Request) -> JSONResponse:
        """DELETE /v1/files/{file_id} — Delete a file."""
        caps = _get_capabilities()
        file_id = request.path_params["file_id"]

        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        try:
            if await caps.afile_delete(file_id=file_id):
                return JSONResponse({"id": file_id, "object": "file", "deleted": True})
        except Exception as e:
            # Only the upstream status says the file is missing. Message text such
            # as "API key not found" must not read as "already deleted".
            if getattr(e, "status_code", None) != 404:
                return JSONResponse(
                    {"error": {"message": str(e), "type": "api_error"}}, status_code=500
                )

        return _file_not_found(file_id)

    # ── Assistants ───────────────────────────────────────────────────

    async def _list_assistants(self, request: Request) -> JSONResponse:
        """GET /v1/assistants — List assistants."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse({"object": "list", "data": []})

        try:
            result = await caps.aassistant_list()
            return JSONResponse(
                {"object": "list", "data": _result_to_dict(result).get("assistants", [])}
            )
        except Exception:
            return JSONResponse({"object": "list", "data": []})

    async def _create_assistant(self, request: Request) -> JSONResponse:
        """POST /v1/assistants — Create an assistant."""
        caps = _get_capabilities()
        if not caps:
            return JSONResponse(
                {"error": {"message": "Capabilities not available", "type": "server_error"}},
                status_code=503,
            )

        body = await request.json()

        try:
            result = await caps.aassistant_create(
                name=body.get("name", "Assistant"),
                model=body.get("model", DEFAULT_CHAT_MODEL),
                instructions=body.get("instructions"),
                tools=body.get("tools", []),
            )
            return JSONResponse(_result_to_dict(result))
        except Exception as e:
            return JSONResponse(
                {"error": {"message": str(e), "type": "api_error"}}, status_code=500
            )

    # ── API Info ─────────────────────────────────────────────────────

    async def _api_info(self, request: Request) -> JSONResponse:
        """GET /v1 — API information."""
        caps = _get_capabilities()
        return JSONResponse(
            {
                "name": "PraisonAI OpenAI-Compatible API",
                "version": "1.0.0",
                "capabilities_available": caps is not None,
                "endpoints": [
                    {
                        "path": "/v1/chat/completions",
                        "method": "POST",
                        "description": "Chat completions",
                    },
                    {
                        "path": "/v1/completions",
                        "method": "POST",
                        "description": "Text completions",
                    },
                    {
                        "path": "/v1/embeddings",
                        "method": "POST",
                        "description": "Create embeddings",
                    },
                    {
                        "path": "/v1/images/generations",
                        "method": "POST",
                        "description": "Generate images",
                    },
                    {
                        "path": "/v1/audio/transcriptions",
                        "method": "POST",
                        "description": "Transcribe audio",
                    },
                    {"path": "/v1/audio/speech", "method": "POST", "description": "Text to speech"},
                    {
                        "path": "/v1/moderations",
                        "method": "POST",
                        "description": "Content moderation",
                    },
                    {"path": "/v1/models", "method": "GET", "description": "List models"},
                    {"path": "/v1/responses", "method": "POST", "description": "Responses API"},
                    {"path": "/v1/files", "method": "GET/POST", "description": "File management"},
                    {
                        "path": "/v1/assistants",
                        "method": "GET/POST",
                        "description": "Assistants API",
                    },
                ],
            }
        )

    # ── CLI ──────────────────────────────────────────────────────────

    def _cli_info(self) -> str:
        caps = _get_capabilities()
        status = "✓ Available" if caps else "✗ Not available"
        return f"OpenAI-Compatible API: {status}\nBase URL: /v1/"


# Backward-compat alias
PraisonAIOpenAIAPI = OpenAIAPIFeature
