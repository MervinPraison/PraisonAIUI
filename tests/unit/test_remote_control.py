"""Tests for shell-wide POST /api/ui/control + WS /ws/ui/control remote UI channel."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from praisonaiui.server import create_app


def test_ui_control_post_and_ws_replay_and_live():
    app = create_app()
    with TestClient(app) as client:
        r1 = client.post(
            "/api/ui/control",
            json={"namespace": "code", "action": "focus", "payload": {"run_id": "run_1"}},
        )
        assert r1.status_code == 200
        seq1 = r1.json()["frame"]["seq"]

        with client.websocket_connect(f"/ws/ui/control?after_seq={seq1 - 1}") as ws:
            got1 = ws.receive_json()
            assert got1["seq"] == seq1
            assert got1["namespace"] == "code"
            assert got1["payload"] == {"run_id": "run_1"}

            r2 = client.post(
                "/api/ui/control",
                json={"namespace": "code", "action": "tab", "payload": {"tab": "diff"}},
            )
            assert r2.status_code == 200
            got2 = ws.receive_json()
            assert got2["action"] == "tab"
            assert got2["payload"]["tab"] == "diff"


def test_ui_control_requires_auth_when_enforced(monkeypatch):
    monkeypatch.setenv("AUTH_ENFORCE", "true")
    monkeypatch.setenv("AIUI_AUTH_SECRET", "test-secret-ui-control-12345")
    app = create_app()
    client = TestClient(app)

    assert client.post("/api/ui/control", json={"namespace": "code"}).status_code == 401
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/ui/control"):
            pass


def test_ui_control_stale_cursor_after_restart_replays():
    """A cursor ahead of the server (process restarted) must not suppress frames."""
    from praisonaiui.features import sessions_ext

    app = create_app()
    with TestClient(app) as client:
        seq = client.post("/api/ui/control", json={"namespace": "code"}).json()["frame"]["seq"]
        with client.websocket_connect(f"/ws/ui/control?after_seq={seq + 10_000}") as ws:
            assert ws.receive_json()["seq"] <= sessions_ext._UI_CONTROL_SEQ
