"""The /v1 routes must call ``praisonai.capabilities`` with its real signatures.

The fakes mirror those signatures and return types, so a wrong argument name or
a list read as a dict fails here instead of in a user's app.
"""

from __future__ import annotations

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


class _Caps:
    def __init__(self):
        self.seen: Dict[str, Any] = {}
        self.files: Dict[str, _File] = {"file-1": _File("file-1", "a.txt")}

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
