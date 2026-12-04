"""`aiui test canvas` round-trips the surfaces and artifacts REST features (#710)."""

from __future__ import annotations

import pytest
import typer
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from praisonaiui import test_runner


def _wire(monkeypatch, tmp_path, features):
    """Route the runner's HTTP helpers into an in-process app with *features* mounted."""
    from praisonaiui.features import artifacts, surfaces
    from praisonaiui.features.artifacts import ArtifactsFeature
    from praisonaiui.features.surfaces import SurfacesFeature

    monkeypatch.setenv("AIUI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PRAISONAI_HOME", raising=False)
    monkeypatch.setattr(artifacts, "_store", None)
    monkeypatch.setattr(surfaces, "_store", None)

    mounted = {"surfaces": SurfacesFeature(), "artifacts": ArtifactsFeature()}
    mounted = {k: v for k, v in mounted.items() if k in features}

    async def api_features(_request):
        return JSONResponse({"features": [{"name": n} for n in mounted]})

    routes = [Route("/api/features", api_features)]
    for feat in mounted.values():
        routes.extend(feat.routes())
    client = TestClient(Starlette(routes=routes))
    calls: list[tuple[str, str]] = []

    def call(method):
        def fn(server, path, body=None):
            calls.append((method, path))
            kw = {"json": body or {}} if method in ("POST", "PUT") else {}
            resp = client.request(method, path, **kw)
            resp.raise_for_status()
            return resp.json()

        return fn

    monkeypatch.setattr(test_runner, "_check_server", lambda server: True)
    monkeypatch.setattr(test_runner, "_get", call("GET"))
    monkeypatch.setattr(test_runner, "_post", call("POST"))
    monkeypatch.setattr(test_runner, "_put", call("PUT"))
    monkeypatch.setattr(test_runner, "_delete", call("DELETE"))
    return calls


def test_passes_against_real_surfaces_and_artifacts_routes(monkeypatch, tmp_path):
    calls = _wire(monkeypatch, tmp_path, {"surfaces", "artifacts"})
    test_runner.test_canvas(server="http://x")  # no typer.Exit
    methods = {m for m, p in calls if p.startswith(("/api/surfaces/", "/api/artifacts/"))}
    assert methods == {"GET", "POST", "PUT", "DELETE"}


def test_skips_features_that_are_not_mounted(monkeypatch, tmp_path):
    calls = _wire(monkeypatch, tmp_path, set())
    test_runner.test_canvas(server="http://x")  # skipped, not failed
    assert calls == [("GET", "/api/features")]


def test_fails_when_round_trip_breaks(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, {"artifacts"})
    monkeypatch.setattr(
        test_runner,
        "_get",
        lambda server, path: (
            {"features": [{"name": "artifacts"}]} if path == "/api/features" else {"artifacts": []}
        ),
    )
    with pytest.raises(typer.Exit):
        test_runner.test_canvas(server="http://x")


def _fake_chat(monkeypatch, *, agent_pushes: bool):
    """Answer ``/api/chat/send``; optionally push to a surface like an A2UI tool call."""
    real_post = test_runner._post
    sent: list[dict] = []

    def post(server, path, body=None):
        if path != "/api/chat/send":
            return real_post(server, path, body)
        sent.append(body)
        if agent_pushes:
            msg = {"createSurface": {"surfaceId": "main"}}
            real_post(server, "/api/surfaces/main/messages", {"messages": [msg]})
        return {"session_id": body["session_id"]}

    monkeypatch.setattr(test_runner, "_post", post)
    monkeypatch.setattr(
        test_runner,
        "_wait_for_response",
        lambda server, sid, timeout=20: [{"role": "user"}, {"role": "assistant"}],
    )
    monkeypatch.setattr(test_runner.time, "sleep", lambda s: None)
    return sent


def test_agent_chat_passes_when_a_surface_changes(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, {"surfaces"})
    sent = _fake_chat(monkeypatch, agent_pushes=True)
    test_runner.test_canvas(server="http://x", agent="assistant")  # no typer.Exit
    assert sent and sent[0]["agent_name"] == "assistant"


def test_agent_chat_fails_when_reply_leaves_surfaces_unchanged(monkeypatch, tmp_path):
    """#736: a success reply with no surface update must not report green."""
    _wire(monkeypatch, tmp_path, {"surfaces"})
    _fake_chat(monkeypatch, agent_pushes=False)
    monkeypatch.setattr(test_runner.time, "time", iter(range(0, 10_000, 5)).__next__)
    with pytest.raises(typer.Exit):
        test_runner.test_canvas(server="http://x", agent="assistant")


def test_agent_chat_not_sent_without_agent(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, {"surfaces"})
    sent = _fake_chat(monkeypatch, agent_pushes=True)
    test_runner.test_canvas(server="http://x")
    assert sent == []


def test_all_passes_agent_to_canvas(monkeypatch):
    """#746: ``aiui test all --agent NAME`` must run the chat -> surface check."""
    seen: list = []
    for name in ("test_endpoints", "test_chat", "test_memory", "test_sessions", "test_features"):
        monkeypatch.setattr(test_runner, name, lambda server: None)
    monkeypatch.setattr(test_runner, "_check_server", lambda server: True)
    monkeypatch.setattr(test_runner, "test_canvas", lambda server, agent=None: seen.append(agent))
    test_runner.test_all(server="http://x", agent="assistant")
    test_runner.test_all(server="http://x")
    assert seen == ["assistant", None]


def test_all_cli_parses_agent_option(monkeypatch):
    """Verify Typer CLI flag parsing forwards ``--agent`` into ``test_canvas``."""
    from typer.testing import CliRunner

    seen: list = []
    for name in ("test_endpoints", "test_chat", "test_memory", "test_sessions", "test_features"):
        monkeypatch.setattr(test_runner, name, lambda server: None)
    monkeypatch.setattr(test_runner, "_check_server", lambda server: True)
    monkeypatch.setattr(test_runner, "test_canvas", lambda server, agent=None: seen.append(agent))

    res = CliRunner().invoke(
        test_runner.test_app, ["all", "--server", "http://x", "--agent", "assistant"]
    )
    assert res.exit_code == 0, res.output
    assert seen == ["assistant"]


def test_all_runs_canvas_even_after_earlier_typer_exit(monkeypatch):
    """An earlier suite raising ``typer.Exit(1)`` must not skip ``canvas --agent``."""
    seen: list = []

    def _fail(_server):
        raise typer.Exit(code=1)

    for name in ("test_endpoints", "test_memory", "test_sessions", "test_features"):
        monkeypatch.setattr(test_runner, name, lambda server: None)
    monkeypatch.setattr(test_runner, "test_chat", _fail)
    monkeypatch.setattr(test_runner, "_check_server", lambda server: True)
    monkeypatch.setattr(test_runner, "test_canvas", lambda server, agent=None: seen.append(agent))

    with pytest.raises(typer.Exit) as exc:
        test_runner.test_all(server="http://x", agent="assistant")
    assert exc.value.exit_code == 1
    assert seen == ["assistant"]
