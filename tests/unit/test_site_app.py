"""Tests for praisonaiui.site_app.create_site_app (compiled-site ASGI factory)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import praisonaiui as aiui
from praisonaiui.cli import _static_site_app
from praisonaiui.site_app import create_site_app


def _build_compiled_fixture(
    tmp_path: Path,
    *,
    base_path: str = "",
    with_auth: bool = False,
    with_telemetry: bool = True,
) -> Path:
    """Create a realistic compiled-site directory matching `aiui build` output."""
    out = tmp_path / "site"
    (out / "assets").mkdir(parents=True)
    (out / "docs").mkdir(parents=True)

    meta_base = f'<meta name="aiui-base" content="{base_path}/">' if base_path else ""
    md_link = f'<link rel="alternate" type="text/markdown" href="{base_path}/docs/guide.md">'
    (out / "index.html").write_text(
        f"<!doctype html><html><head>{meta_base}</head><body>Home</body></html>",
        encoding="utf-8",
    )
    (out / "docs" / "guide.html").write_text(
        f"<!doctype html><html><head>{meta_base}{md_link}</head><body>Guide HTML</body></html>",
        encoding="utf-8",
    )
    (out / "docs" / "guide.md").write_text("# Guide Markdown\n", encoding="utf-8")
    (out / "assets" / "index-abc1234567.js").write_text("console.log('ok');", encoding="utf-8")
    (out / "assets" / "index.js").write_text("console.log('entry');", encoding="utf-8")

    ui_cfg: dict = {
        "style": "docs",
        "site": {"title": "Fixture Docs"},
        "redirects": [
            {"source": "/old-guide", "destination": "/docs/guide", "permanent": True},
        ],
        "docsFeedback": {"enabled": True},
        "docsMcp": {"enabled": True},
    }
    if with_telemetry:
        ui_cfg["docsTelemetry"] = {"enabled": True}
    (out / "ui-config.json").write_text(json.dumps(ui_cfg), encoding="utf-8")
    (out / "docs-nav.json").write_text(json.dumps({"items": []}), encoding="utf-8")
    (out / "_headers").write_text(
        "/*\n"
        "  Content-Security-Policy: default-src 'self'; frame-ancestors 'none'\n"
        "  X-Frame-Options: DENY\n",
        encoding="utf-8",
    )

    if with_auth:
        from praisonaiui.docs_auth import ACCESS_FILE

        (out / ACCESS_FILE).write_text(
            json.dumps(
                {
                    "docs": "/docs",
                    "pages": {
                        "/docs/open": True,
                        "/docs/guide": False,
                    },
                    "users": [],
                }
            ),
            encoding="utf-8",
        )
        (out / "docs" / "open.html").write_text(
            f"<!doctype html><html><head>{meta_base}</head><body>Open Page</body></html>",
            encoding="utf-8",
        )

    return out


def test_create_site_app_matches_cli_serve_for_canonical_redirects_assets_and_markdown(tmp_path: Path):
    out = _build_compiled_fixture(tmp_path)

    cli_client = TestClient(_static_site_app(out))
    pub_client = TestClient(aiui.create_site_app(out, mode="full"))

    for client in (cli_client, pub_client):
        # Canonical extensionless page served directly (200, no 307).
        r = client.get("/docs/guide", follow_redirects=False)
        assert r.status_code == 200
        assert "Guide HTML" in r.text

        # Redirects return 301 to destination.
        redir = client.get("/old-guide", follow_redirects=False)
        assert redir.status_code == 301
        assert redir.headers["location"] == "/docs/guide"

        # Accept: text/markdown serves the Markdown twin.
        md = client.get("/docs/guide", headers={"Accept": "text/markdown"})
        assert md.status_code == 200
        assert md.headers["content-type"].startswith("text/markdown")
        assert "# Guide Markdown" in md.text

        # Missing assets return 404 (never HTML fallback).
        assert client.get("/assets/does-not-exist.js").status_code == 404
        assert client.get("/missing.png").status_code == 404

        # Default framing headers remain strict.
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY"


def test_create_site_app_static_mode_disables_optional_services_and_supports_base_path(tmp_path: Path):
    out = _build_compiled_fixture(tmp_path, base_path="/preview", with_telemetry=True)
    client = TestClient(create_site_app(out, mode="static"))

    # Root redirects to base path; outside base path is 404.
    assert client.get("/", follow_redirects=False).headers["location"] == "/preview/"
    assert client.get("/other", follow_redirects=False).status_code == 404

    # Canonical page and Markdown twin work under base path.
    assert client.get("/preview/docs/guide").status_code == 200
    md = client.get("/preview/docs/guide", headers={"Accept": "text/markdown"})
    assert md.status_code == 200 and "# Guide Markdown" in md.text

    # Optional live services (feedback, telemetry, MCP, assistant) stay off in mode="static".
    assert client.post("/preview/api/docs/feedback", json={"path": "/docs/guide", "helpful": True}).status_code in (404, 405)
    assert client.post("/preview/api/docs/telemetry", json={"path": "/docs/guide"}).status_code in (404, 405)
    assert client.post("/preview/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}).status_code in (404, 405)
    # Static ui-config.json is never mutated with live MCP/assistant/telemetry server URLs.
    cfg = client.get("/preview/ui-config.json").json()
    assert "assistant" not in cfg


def test_create_site_app_allow_frame_origin_and_auth_enforcement(tmp_path: Path):
    out = _build_compiled_fixture(tmp_path, with_auth=True)

    # Reject unsafe/wildcard framing origins.
    for bad in ("*", "", "javascript:alert(1)", "http://127.0.0.1:8000/path", "http://a:b@127.0.0.1:8000", "http://ok; script-src *"):
        with pytest.raises(ValueError):
            create_site_app(out, mode="static", allow_frame_origin=bad)

    with pytest.raises(ValueError):
        create_site_app(out, mode="invalid")  # type: ignore[arg-type]

    client = TestClient(
        create_site_app(out, mode="static", allow_frame_origin="http://127.0.0.1:8000")
    )

    # Closed page stays protected by DocsAuth even in static preview mode!
    closed = client.get("/docs/guide", follow_redirects=False)
    assert closed.status_code in (302, 303, 307, 401)
    assert "Guide HTML" not in closed.text

    # Open page carries updated CSP frame-ancestors and no X-Frame-Options conflict.
    opened = client.get("/docs/open", follow_redirects=False)
    assert opened.status_code == 200
    csp = opened.headers["content-security-policy"]
    assert "frame-ancestors 'self' http://127.0.0.1:8000" in csp
    assert "default-src 'self'" in csp
    assert "x-frame-options" not in opened.headers
