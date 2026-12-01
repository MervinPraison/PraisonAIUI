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
