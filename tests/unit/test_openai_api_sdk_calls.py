"""The /v1 routes must call ``praisonai.capabilities`` with its real signatures.

The fakes mirror those signatures and return types, so a wrong argument name or
a list read as a dict fails here instead of in a user's app.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from praisonaiui.features import openai_api


@dataclass
class _Speech:
    audio: bytes


@dataclass
class _Transcription:
    text: str


@dataclass
class _Image:
    url: Optional[str] = None
    b64_json: Optional[str] = None
    revised_prompt: Optional[str] = None


@dataclass
class _Moderation:
    flagged: bool
    categories: Dict[str, bool] = field(default_factory=dict)
    category_scores: Dict[str, float] = field(default_factory=dict)


@dataclass
class _Embedding:
    embeddings: List[List[float]]
    usage: Optional[Dict[str, int]] = None


class _OutputText:
    def model_dump(self):
        return {"type": "output_text", "text": "OK"}


@dataclass
class _Response:
    output: List[Dict[str, Any]]


@dataclass
class _File:
    id: str
    filename: str


@dataclass
class _Completion:
    id: str
    content: Optional[str] = None
    role: str = "assistant"
    model: Optional[str] = None
    finish_reason: Optional[str] = None
    usage: Optional[Dict[str, int]] = None
    tool_calls: Optional[List[Dict[str, Any]]] = None


class _ToolModel:
    def model_dump(self):
        return {"type": "code_interpreter"}


@dataclass
class _Assistant:
    id: str
    object: str = "assistant"
    name: Optional[str] = None
    description: Optional[str] = None
    model: Optional[str] = None
    instructions: Optional[str] = None
    tools: Optional[List[Any]] = None
    created_at: Optional[int] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


class _Caps:
    def __init__(self):
        self.seen: Dict[str, Any] = {}
        self.files: Dict[str, _File] = {"file-1": _File("file-1", "a.txt")}
        self.chat_result: Optional[_Completion] = None
        self.assistants: List[_Assistant] = [
            _Assistant(
                id="asst-1",
                name="Tutor",
                model="gpt-6-luna",
                instructions="Help with math",
                tools=[_ToolModel()],
                created_at=1700000000,
            )
        ]

    async def achat_completion(
        self,
        messages,
        model="gpt-6-luna",
        temperature=1.0,
        max_tokens=None,
        tools=None,
        tool_choice=None,
        stream=False,
        **kwargs,
    ):
        self.seen = {
            "messages": messages,
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "tools": tools,
            "tool_choice": tool_choice,
            "stream": stream,
            **kwargs,
        }
        if self.chat_result is not None:
            return self.chat_result
        return _Completion(
            id="chatcmpl-test",
            content="Hello world",
            role="assistant",
            model=model,
            finish_reason="stop",
            usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        )

    async def aspeech(self, text, model=None, voice="alloy", response_format="mp3", speed=1.0):
        self.seen = {"text": text, "model": model, "response_format": response_format}
        return _Speech(b"AUDIO")

    async def atranscribe(self, audio, model="gpt-transcribe", language=None, prompt=None):
        self.seen = {"audio": audio, "model": model, "language": language}
        return _Transcription("hello")

    async def aimage_generate(self, prompt, model="m", n=1, size="1024x1024"):
        return [_Image(b64_json="QUJD")]

    async def amoderate(self, input, model="omni-moderation-latest"):
        self.seen = {"model": model}
        return [_Moderation(True, {"violence": True}, {"violence": 0.9})]

    async def aembed(self, input, model="text-embedding-3-small"):
        return _Embedding([[0.1, 0.2], [0.3, 0.4]])

    async def aresponses_create(self, model, input, instructions=None):
        return _Response([{"type": "message", "content": [_OutputText()]}])

    async def afile_list(self):
        return list(self.files.values())

    async def afile_create(self, file, purpose="assistants"):
        self.seen = {"file": file, "purpose": purpose}
        created = _File("file-2", file[0])
        self.files[created.id] = created
        return created

    async def afile_delete(self, file_id):
        self.seen = {"file_id": file_id}
        return self.files.pop(file_id, None) is not None

    async def aassistant_list(
        self,
        custom_llm_provider="openai",
        limit=20,
        order="desc",
        after=None,
        before=None,
        api_key=None,
        api_base=None,
        **kwargs,
    ):
        self.seen = {
            "limit": limit,
            "order": order,
            "after": after,
            "before": before,
        }
        return list(self.assistants)

    async def aassistant_create(self, name=None, model="gpt-6-luna", instructions=None, tools=None):
        created = _Assistant(
            id=f"asst-{len(self.assistants) + 1}",
            name=name,
            model=model,
            instructions=instructions,
            tools=tools or [],
        )
        self.assistants.append(created)
        return created


@pytest.fixture
def caps(monkeypatch):
    fake = _Caps()
    monkeypatch.setattr(openai_api, "_capabilities", fake)
    return fake


@pytest.fixture
def client(caps):
    return TestClient(Starlette(routes=openai_api.OpenAIAPIFeature().routes()))


def test_speech_returns_the_audio(client, caps):
    res = client.post("/v1/audio/speech", json={"input": "Hi"})
    assert res.status_code == 200, res.text
    assert res.content == b"AUDIO"
    assert res.headers["content-type"] == "audio/mpeg"
    assert caps.seen == {"text": "Hi", "model": "gpt-audio-1.5", "response_format": "mp3"}


def test_transcription_passes_the_upload(client, caps):
    res = client.post(
        "/v1/audio/transcriptions",
        files={"file": ("a.wav", b"RIFF", "audio/wav")},
        data={"language": "en"},
    )
    assert res.json() == {"text": "hello"}
    assert caps.seen == {
        "audio": ("a.wav", b"RIFF", "audio/wav"),
        "model": "gpt-transcribe",
        "language": "en",
    }


@pytest.mark.parametrize("path", ["/v1/audio/transcriptions", "/v1/files"])
def test_missing_upload_is_a_400(client, path):
    assert client.post(path, data={"purpose": "assistants"}).status_code == 400


def test_images_are_returned(client):
    res = client.post("/v1/images/generations", json={"prompt": "a cat"})
    assert res.json()["data"] == [{"b64_json": "QUJD"}]


def test_moderation_results_are_returned(client, caps):
    res = client.post("/v1/moderations", json={"input": "x"})
    assert res.json()["results"] == [
        {"flagged": True, "categories": {"violence": True}, "category_scores": {"violence": 0.9}}
    ]
    assert caps.seen == {"model": "omni-moderation-latest"}


def test_moderation_drops_values_that_are_not_flags(client, caps, monkeypatch):
    async def broken(input, model):
        return [_Moderation(False, {"get": dict.get}, {"items": dict.items})]

    monkeypatch.setattr(caps, "amoderate", broken)
    res = client.post("/v1/moderations", json={"input": "x"})
    assert res.json()["results"] == [{"flagged": False, "categories": {}, "category_scores": {}}]


def test_responses_output_is_serialised(client):
    res = client.post("/v1/responses", json={"input": "x"})
    assert res.json()["output"][0]["content"] == [{"type": "output_text", "text": "OK"}]


def test_embeddings_return_every_vector(client):
    res = client.post("/v1/embeddings", json={"input": ["a", "b"]})
    assert [d["embedding"] for d in res.json()["data"]] == [[0.1, 0.2], [0.3, 0.4]]
    assert [d["index"] for d in res.json()["data"]] == [0, 1]


def test_files_list_and_upload(client, caps):
    assert client.get("/v1/files").json()["data"] == [{"id": "file-1", "filename": "a.txt"}]
    res = client.post("/v1/files", files={"file": ("b.txt", b"hi", "text/plain")})
    assert res.json() == {"id": "file-2", "filename": "b.txt"}
    assert caps.seen["file"] == ("b.txt", b"hi", "text/plain")


def test_delete_missing_file_returns_404(client, caps):
    res = client.delete("/v1/files/file-does-not-exist")
    assert res.status_code == 404, res.text
    assert res.json()["error"]["type"] == "not_found"
    assert caps.seen == {"file_id": "file-does-not-exist"}


def test_delete_existing_file_then_second_delete_returns_404(client, caps):
    first = client.delete("/v1/files/file-1")
    assert first.status_code == 200, first.text
    assert first.json() == {"id": "file-1", "object": "file", "deleted": True}
    assert "file-1" not in caps.files

    second = client.delete("/v1/files/file-1")
    assert second.status_code == 404, second.text
    assert second.json()["error"]["type"] == "not_found"


@pytest.mark.parametrize("result", [False, None])
def test_delete_file_falsy_result_returns_404(client, caps, monkeypatch, result):
    async def delete_none(file_id):
        return result

    monkeypatch.setattr(caps, "afile_delete", delete_none)
    res = client.delete("/v1/files/file-x")
    assert res.status_code == 404, res.text
    assert res.json()["error"]["type"] == "not_found"


class _StatusError(Exception):
    """An SDK error: LiteLLM and OpenAI ones carry the upstream ``status_code``."""

    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


def test_delete_file_upstream_404_returns_404(client, caps, monkeypatch):
    async def raise_missing(file_id):
        raise _StatusError(404, "No such File object: file-missing")

    monkeypatch.setattr(caps, "afile_delete", raise_missing)
    res = client.delete("/v1/files/file-missing")
    assert res.status_code == 404, res.text
    assert res.json()["error"]["type"] == "not_found"


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("upstream unavailable"),
        _StatusError(401, "API key not found"),
        _StatusError(500, "The project does not exist"),
        FileNotFoundError(2, "No such file or directory", "/missing/ca.pem"),
    ],
)
def test_delete_file_other_errors_return_500(client, caps, monkeypatch, exc):
    """A failed delete must not read as "the file is already gone"."""

    async def raise_error(file_id):
        raise exc

    monkeypatch.setattr(caps, "afile_delete", raise_error)
    res = client.delete("/v1/files/file-1")
    assert res.status_code == 500, res.text
    assert res.json()["error"]["type"] == "api_error"


def _parse_sse_chunks(body: str) -> tuple[list[dict[str, Any]], bool]:
    chunks: list[dict[str, Any]] = []
    done = False
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[len("data: ") :]
        if payload == "[DONE]":
            done = True
            break
        chunks.append(json.loads(payload))
    return chunks, done


def test_stream_chat_forwards_tools_and_streams_tool_calls(client, caps):
    tools = [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get weather for a city",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            },
        }
    ]
    tool_choice = {"type": "function", "function": {"name": "get_weather"}}
    tool_calls = [
        {
            "id": "call_weather_1",
            "type": "function",
            "function": {"name": "get_weather", "arguments": '{"city": "London"}'},
        },
        {
            "id": "call_weather_2",
            "type": "function",
            "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'},
        },
    ]
    caps.chat_result = _Completion(
        id="chatcmpl-tools-1",
        content=None,
        role="assistant",
        model="gpt-6-luna",
        finish_reason="tool_calls",
        tool_calls=tool_calls,
    )

    payload = {
        "model": "gpt-6-luna",
        "messages": [{"role": "user", "content": "Weather in London and Paris?"}],
        "tools": tools,
        "tool_choice": tool_choice,
        "parallel_tool_calls": False,
    }

    # Non-streaming baseline
    non_stream_res = client.post("/v1/chat/completions", json={**payload, "stream": False})
    assert non_stream_res.status_code == 200
    non_stream_seen = dict(caps.seen)

    # Streaming must forward the exact same tool arguments
    stream_res = client.post("/v1/chat/completions", json={**payload, "stream": True})
    assert stream_res.status_code == 200
    assert stream_res.headers["content-type"].startswith("text/event-stream")
    assert caps.seen["tools"] == tools == non_stream_seen["tools"]
    assert caps.seen["tool_choice"] == tool_choice == non_stream_seen["tool_choice"]
    assert caps.seen["parallel_tool_calls"] is False
    assert non_stream_seen["parallel_tool_calls"] is False

    chunks, done = _parse_sse_chunks(stream_res.text)
    assert done is True
    assert chunks, "expected at least one SSE chunk"
    assert all(c["id"] == "chatcmpl-tools-1" for c in chunks)
    assert all(c["model"] == "gpt-6-luna" for c in chunks)

    # Reconstruct tool calls from streamed deltas
    streamed_tool_calls = [
        tc
        for chunk in chunks
        for tc in (chunk["choices"][0]["delta"].get("tool_calls") or [])
    ]
    assert streamed_tool_calls == [
        {
            "index": 0,
            "id": "call_weather_1",
            "type": "function",
            "function": {"name": "get_weather", "arguments": '{"city": "London"}'},
        },
        {
            "index": 1,
            "id": "call_weather_2",
            "type": "function",
            "function": {"name": "get_weather", "arguments": '{"city": "Paris"}'},
        },
    ]
    assert chunks[0]["choices"][0]["delta"].get("role") == "assistant"
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_stream_chat_preserves_content_and_tool_calls_and_infers_finish_reason(client, caps):
    caps.chat_result = _Completion(
        id="chatcmpl-both",
        content="Checking the weather now.",
        role="assistant",
        model=None,
        finish_reason=None,
        tool_calls=[
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "get_weather", "arguments": '{"city": "Tokyo"}'},
            }
        ],
    )

    res = client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-6-luna",
            "messages": [{"role": "user", "content": "Weather in Tokyo?"}],
            "tools": [{"type": "function", "function": {"name": "get_weather"}}],
            "stream": True,
        },
    )
    assert res.status_code == 200
    assert "parallel_tool_calls" not in caps.seen

    chunks, done = _parse_sse_chunks(res.text)
    assert done is True
    content = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
    assert content == "Checking the weather now."
    streamed_tool_calls = [
        tc
        for chunk in chunks
        for tc in (chunk["choices"][0]["delta"].get("tool_calls") or [])
    ]
    assert len(streamed_tool_calls) == 1
    assert streamed_tool_calls[0]["index"] == 0
    assert streamed_tool_calls[0]["function"]["name"] == "get_weather"
    assert all(c["model"] == "gpt-6-luna" for c in chunks)
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_stream_chat_plain_text_still_streams_with_stop_finish_reason(client, caps):
    res = client.post(
        "/v1/chat/completions",
        json={
            "model": "gpt-6-luna",
            "messages": [{"role": "user", "content": "Say hi"}],
            "stream": True,
        },
    )
    assert res.status_code == 200
    chunks, done = _parse_sse_chunks(res.text)
    assert done is True
    text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
    assert text == "Hello world"
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_stream_chat_sends_role_for_an_empty_completion(client, caps):
    caps.chat_result = _Completion(id="chatcmpl-empty", content=None, finish_reason="length")

    res = client.post("/v1/chat/completions", json={"messages": [], "stream": True})

    chunks, done = _parse_sse_chunks(res.text)
    assert done is True
    assert [c["choices"][0]["delta"] for c in chunks] == [{"role": "assistant"}, {}]
    assert chunks[-1]["choices"][0]["finish_reason"] == "length"


def test_assistants_list_returns_existing_and_created_assistants(client, caps):
    res = client.get("/v1/assistants")
    assert res.status_code == 200
    body = res.json()
    assert body["object"] == "list"
    assert len(body["data"]) == 1
    assert body["data"][0]["id"] == "asst-1"
    assert body["data"][0]["name"] == "Tutor"
    assert body["data"][0]["model"] == "gpt-6-luna"
    assert body["data"][0]["tools"] == [{"type": "code_interpreter"}]

    created = client.post(
        "/v1/assistants",
        json={"name": "Coder", "instructions": "Write tests"},
    )
    assert created.status_code == 200
    assert created.json()["id"] == "asst-2"

    after = client.get("/v1/assistants").json()
    assert [a["id"] for a in after["data"]] == ["asst-1", "asst-2"]


def test_assistants_list_forwards_pagination_params(client, caps):
    res = client.get("/v1/assistants?limit=5&order=asc&after=asst-1&before=asst-9")
    assert res.status_code == 200
    assert caps.seen == {
        "limit": 5,
        "order": "asc",
        "after": "asst-1",
        "before": "asst-9",
    }


@pytest.mark.parametrize("bad_limit", ["abc", "0", "-3"])
def test_assistants_list_rejects_invalid_limit(client, bad_limit):
    res = client.get(f"/v1/assistants?limit={bad_limit}")
    assert res.status_code == 400
    assert res.json()["error"]["type"] == "invalid_request_error"


def test_assistants_list_handles_zero_arg_stub_and_dict_results(client, caps, monkeypatch):
    async def zero_arg_list():
        return [{"id": "asst-plain", "object": "assistant", "name": "Plain"}]

    monkeypatch.setattr(caps, "aassistant_list", zero_arg_list)
    res = client.get("/v1/assistants")
    assert res.status_code == 200
    assert res.json() == {
        "object": "list",
        "data": [{"id": "asst-plain", "object": "assistant", "name": "Plain"}],
    }

    async def dict_list():
        return {"assistants": [{"id": "asst-dict", "object": "assistant", "name": "Legacy"}]}

    monkeypatch.setattr(caps, "aassistant_list", dict_list)
    res = client.get("/v1/assistants")
    assert res.status_code == 200
    assert res.json() == {
        "object": "list",
        "data": [{"id": "asst-dict", "object": "assistant", "name": "Legacy"}],
    }

    async def data_dict_list():
        return {"data": [{"id": "asst-data", "object": "assistant", "name": "DataKey"}]}

    monkeypatch.setattr(caps, "aassistant_list", data_dict_list)
    res = client.get("/v1/assistants")
    assert res.status_code == 200
    assert res.json() == {
        "object": "list",
        "data": [{"id": "asst-data", "object": "assistant", "name": "DataKey"}],
    }


def test_assistants_list_returns_empty_when_capabilities_unavailable(monkeypatch):
    monkeypatch.setattr(openai_api, "_get_capabilities", lambda: None)
    client = TestClient(Starlette(routes=openai_api.OpenAIAPIFeature().routes()))
    res = client.get("/v1/assistants")
    assert res.status_code == 200
    assert res.json() == {"object": "list", "data": []}
