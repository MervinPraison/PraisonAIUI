"""Unit tests for PraisonAIUI MCP OAuth 2.1 routes, catalog policy, and multi-user isolation."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.testclient import TestClient

import praisonaiui.server as srv
from praisonaiui import http_guard
from praisonaiui.features import mcp, mcp_servers
from praisonaiui.features.mcp import MCPServer, MCPStatus
from praisonaiui.schema.models import McpConfig
from praisonaiui.server import create_app

_FAKE_CATALOG = [
    SimpleNamespace(
        id="linear",
        label="Linear",
        url="https://mcp.linear.app/mcp",
        oauth=True,
        docs_url="https://linear.app/docs/mcp",
    ),
]


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    monkeypatch.setenv("AIUI_DATA_DIR", str(tmp_path / "aiui-data"))
    monkeypatch.setenv("PRAISONAI_HOME", str(tmp_path / ".praisonai"))
    monkeypatch.delenv("PRAISONAI_MCP_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.setattr(http_guard, "_KNOWN_SECRETS", set())
    monkeypatch.setattr(mcp_servers, "_catalog_entries", lambda: list(_FAKE_CATALOG))
    srv.reset_state()
    mcp._mcp_servers.clear()
    mcp_servers._pending_oauth.clear()
    yield
    srv.reset_state()
    mcp_servers.configure(None)
    mcp._mcp_servers.clear()
    mcp_servers._pending_oauth.clear()


def _client(mcp_config=None) -> TestClient:
    config = {"mcp": mcp_config} if mcp_config is not None else None
    return TestClient(create_app(config=config), raise_server_exceptions=False)


def _connected(cfg, session_context=None):
    server = MCPServer(cfg["name"], mcp.select_transport(cfg)[0], MCPStatus.CONNECTED, connection_data=cfg)
    mcp._mcp_servers[cfg["name"]] = server
    return server


def _fake_pending(state="st-123", redirect_uri="http://testserver/api/mcp/oauth/callback"):
    return SimpleNamespace(
        auth_url=f"https://auth.example.com/authorize?state={state}&redirect_uri={redirect_uri}",
        state=state,
        code_verifier="verifier-abc",
        redirect_uri=redirect_uri,
        metadata={"token_endpoint": "https://auth.example.com/token"},
        client_info={"client_id": "cid-1"},
    )


def test_catalog_default_closed_and_opt_in_allowed():
    cfg = McpConfig.model_validate({})
    assert cfg.allow.catalog is False

    # Default-closed: catalog visible, but disallowed until opted in.
    c1 = _client({})
    res = c1.get("/api/mcp/catalog")
    assert res.status_code == 200
    data = res.json()
    assert data["allow_catalog"] is False
    if data["connectors"]:
        assert all(not item["allowed"] for item in data["connectors"])
        blocked = c1.post("/api/mcp/oauth/start", json={"name": "linear"})
        assert blocked.status_code == 403

    # Opt-in: catalog connectors become allowed.
    c2 = _client({"allow": {"catalog": True}})
    res2 = c2.get("/api/mcp/catalog")
    assert res2.status_code == 200
    assert res2.json()["allow_catalog"] is True
    if res2.json()["connectors"]:
        assert all(item["allowed"] for item in res2.json()["connectors"])


def test_oauth_web_start_and_callback_flow_and_replay_rejection():
    client = _client({"allow": {"catalog": True}})
    fake_provider = MagicMock()
    fake_provider.begin_auth.side_effect = lambda redirect_uri=None: _fake_pending(
        state="st-web-1", redirect_uri=redirect_uri
    )
    fake_provider.finish_auth.return_value = "tok-real-1"

    with (
        patch("praisonaiagents.mcp.oauth_provider.MCPOAuthProvider", return_value=fake_provider),
        patch.object(mcp, "connect_mcp_server", AsyncMock(side_effect=_connected)) as mock_connect,
    ):
        # Attempt to inject evil redirect_uri -> must be ignored in favor of server origin.
        start = client.post(
            "/api/mcp/oauth/start",
            json={"name": "linear", "redirect_uri": "https://evil.example/steal"},
        )
        assert start.status_code == 200, start.text
        payload = start.json()
        assert payload["mode"] == "web"
        assert payload["redirect_uri"] == "http://testserver/api/mcp/oauth/callback"
        assert "evil.example" not in payload["redirect_uri"]

        # Complete callback
        cb = client.get("/api/mcp/oauth/callback", params={"code": "code-ok", "state": "st-web-1"})
        assert cb.status_code == 200
        assert "text/html" in cb.headers["content-type"]
        assert "aiui:mcp-oauth" in cb.text
        assert '"ok": true' in cb.text
        fake_provider.finish_auth.assert_called_once()
        mock_connect.assert_awaited_once()

        # Replay of same state must fail (single-use).
        replay = client.get("/api/mcp/oauth/callback", params={"code": "code-ok", "state": "st-web-1"})
        assert replay.status_code == 400


def test_oauth_callback_error_escapes_html():
    client = _client({"allow": {"catalog": True}})
    fake_provider = MagicMock()
    fake_provider.begin_auth.return_value = _fake_pending(state="st-err")

    with patch("praisonaiagents.mcp.oauth_provider.MCPOAuthProvider", return_value=fake_provider):
        start = client.post("/api/mcp/oauth/start", json={"name": "linear"})
        assert start.status_code == 200

        cb = client.get(
            "/api/mcp/oauth/callback",
            params={
                "state": "st-err",
                "error": "access_denied",
                "error_description": "<script>alert(1)</script>",
            },
        )
        assert cb.status_code == 400
        assert "<script>alert(1)</script>" not in cb.text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in cb.text


def test_oauth_manual_paste_code_exchange(monkeypatch):
    monkeypatch.setenv("PRAISONAI_MCP_OAUTH_REDIRECT_URI", "https://praison.ai/oauth-callback")
    client = _client({"allow": {"catalog": True}})
    fake_provider = MagicMock()
    fake_provider.begin_auth.side_effect = lambda redirect_uri=None: _fake_pending(
        state="st-man-1", redirect_uri=redirect_uri
    )
    fake_provider.finish_auth.return_value = "tok-manual"

    with (
        patch("praisonaiagents.mcp.oauth_provider.MCPOAuthProvider", return_value=fake_provider),
        patch.object(mcp, "connect_mcp_server", AsyncMock(side_effect=_connected)) as mock_connect,
    ):
        start = client.post("/api/mcp/oauth/start", json={"name": "linear", "mode": "manual"})
        assert start.status_code == 200
        assert start.json()["redirect_uri"] == "https://praison.ai/oauth-callback"

        ex = client.post(
            "/api/mcp/oauth/exchange",
            json={
                "state": "st-man-1",
                "code": "https://praison.ai/oauth-callback?code=pasted-42&state=st-man-1",
            },
        )
        assert ex.status_code == 200, ex.text
        assert ex.json()["server"]["status"] == "connected"
        assert fake_provider.finish_auth.call_args[0][1] == "pasted-42"
        mock_connect.assert_awaited_once()


def test_oauth_csrf_user_binding_and_per_user_storage_isolation():
    client = _client({"allow": {"catalog": True}})
    fake_provider = MagicMock()
    fake_provider.begin_auth.return_value = _fake_pending(state="st-alice")
    fake_provider.finish_auth.return_value = "tok-alice"

    # Storage paths for different users must be isolated from each other and from local default.
    st_alice = mcp_servers._auth_storage_for("alice")
    st_bob = mcp_servers._auth_storage_for("bob")
    st_local = mcp_servers._auth_storage_for(None)
    assert st_alice.filepath != st_bob.filepath
    assert st_alice.filepath != st_local.filepath

    with (
        patch("praisonaiagents.mcp.oauth_provider.MCPOAuthProvider", return_value=fake_provider),
        patch.object(mcp, "connect_mcp_server", AsyncMock(side_effect=_connected)),
    ):
        with patch.object(mcp_servers, "_request_user", return_value="alice"):
            res = client.post("/api/mcp/oauth/start", json={"name": "linear"})
            assert res.status_code == 200

        # Bob cannot hijack or consume Alice's pending state.
        with patch.object(mcp_servers, "_request_user", return_value="bob"):
            hijack_ex = client.post(
                "/api/mcp/oauth/exchange", json={"state": "st-alice", "code": "stolen"}
            )
            assert hijack_ex.status_code == 403
            hijack_cb = client.get(
                "/api/mcp/oauth/callback", params={"state": "st-alice", "code": "stolen"}
            )
            assert hijack_cb.status_code == 403

        # Alice can still complete her own flow.
        with patch.object(mcp_servers, "_request_user", return_value="alice"):
            ok = client.post(
                "/api/mcp/oauth/exchange", json={"state": "st-alice", "code": "alice-code"}
            )
            assert ok.status_code == 200


def test_declared_oauth_client_secret_never_leaks(monkeypatch):
    monkeypatch.setenv("OAUTH_CLIENT_SECRET_TEST", "SUPER_SECRET_OAUTH_999")
    client = _client(
        {
            "servers": {
                "corp": {
                    "url": "https://mcp.corp.example/mcp",
                    "oauth": {
                        "client_id": "corp-id",
                        "client_secret": "${OAUTH_CLIENT_SECRET_TEST}",
                    },
                }
            }
        }
    )
    server = _connected(dict(mcp_servers._declared["corp"]))
    view = mcp_servers.public_view(server)
    assert view["oauth"] is True
    assert "SUPER_SECRET_OAUTH_999" not in str(view)

    res = client.get("/api/mcp/servers")
    assert res.status_code == 200
    assert "SUPER_SECRET_OAUTH_999" not in res.text


def test_client_for_attaches_sdk_oauth_auth():
    fake_auth = object()
    with patch("praisonaiagents.mcp.mcp_http_stream._build_httpx_oauth", return_value=fake_auth) as builder:
        client = mcp._client_for(
            mcp.MCPTransport.STREAMABLE_HTTP,
            {"name": "linear", "url": "https://mcp.linear.app/mcp", "oauth": True},
        )
    assert isinstance(client, mcp.HTTPMCPClient)
    assert client.auth is fake_auth
    builder.assert_called_once()
