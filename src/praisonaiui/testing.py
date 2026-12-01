"""Official plugin testing harness for PraisonAIUI.

Provides isolated server/registry state and a typed Starlette ``TestClient``
wrapper so third-party plugin packages (and AI coding agents) can test routes,
manifest entries, strict CSP script hashes, WebSocket tickets, static assets,
and ASGI ``lifespan`` hooks in a few lines without copying internal fixtures.

Example::

    from praisonaiui.testing import plugin_test_client
    from my_plugin import Plugin

    def test_my_plugin():
        with plugin_test_client(Plugin()) as harness:
            harness.assert_contract()
            assert harness.client.get("/api/plugins/my_plugin/status").status_code == 200
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from starlette.applications import Starlette
from starlette.routing import BaseRoute
from starlette.testclient import TestClient

from praisonaiui.shell_app import CspOption, create_shell_app


@contextmanager
def isolated_aiui_state(*, data_dir: Optional[Path] = None) -> Iterator[Path]:
    """Snapshot and restore global PraisonAIUI server and plugin registry state.

    Sets ``AIUI_DATA_DIR`` to ``data_dir`` (or a fresh temporary directory) for
    the duration of the block so tests never touch ``~/.praisonai``.
    """
    from praisonaiui import server as srv
    from praisonaiui.plugin_registry import get_plugin_registry

    orig_env = {
        key: os.environ.get(key)
        for key in (
            "AIUI_DATA_DIR",
            "AUTH_ENFORCE",
            "AIUI_REQUIRE_TOKEN",
            "AIUI_URL_TOKEN",
            "GATEWAY_AUTH_TOKEN",
            "AIUI_SHELL",
        )
    }

    tmp_ctx = tempfile.TemporaryDirectory(prefix="aiui-test-") if data_dir is None else None
    resolved_dir = data_dir if data_dir is not None else Path(tmp_ctx.name)  # type: ignore[union-attr]
    resolved_dir.mkdir(parents=True, exist_ok=True)

    orig_pages = dict(srv._pages)
    orig_custom_ids = set(srv._custom_page_ids)
    orig_builtin_ids = set(srv._builtin_page_ids)
    orig_callbacks = dict(srv._callbacks)
    orig_actions = dict(srv._page_actions)
    orig_enabled = srv._enabled_pages
    orig_style = srv._style
    orig_eff = srv._effective_style
    orig_auth_req = srv._auth_required_by_app
    orig_config_cache = srv._config_cache
    orig_config_path = srv._config_path
    orig_theme = srv._theme
    orig_branding = dict(srv._branding)
    orig_custom_css = srv._custom_css
    orig_custom_js = srv._custom_js

    reg = get_plugin_registry()
    orig_manual = list(reg._manual)
    orig_policy = reg.policy
    orig_explicit = reg._explicit

    try:
        os.environ["AIUI_DATA_DIR"] = str(resolved_dir)
        for key in (
            "AUTH_ENFORCE",
            "AIUI_REQUIRE_TOKEN",
            "AIUI_URL_TOKEN",
            "GATEWAY_AUTH_TOKEN",
            "AIUI_SHELL",
        ):
            os.environ.pop(key, None)

        srv._pages.clear()
        srv._custom_page_ids.clear()
        srv._builtin_page_ids.clear()
        srv._callbacks.clear()
        srv._page_actions.clear()
        srv._enabled_pages = None
        srv._style = None
        srv._config_cache = None
        srv._config_path = None
        srv._theme = None
        srv._custom_css = None
        srv._custom_js = None

        reg._manual.clear()
        reg.apply_config(None)
        reg._records = None

        yield resolved_dir
    finally:
        srv._pages.clear()
        srv._pages.update(orig_pages)
        srv._custom_page_ids.clear()
        srv._custom_page_ids.update(orig_custom_ids)
        srv._builtin_page_ids.clear()
        srv._builtin_page_ids.update(orig_builtin_ids)
        srv._callbacks.clear()
        srv._callbacks.update(orig_callbacks)
        srv._page_actions.clear()
        srv._page_actions.update(orig_actions)
        srv._enabled_pages = orig_enabled
        srv._style = orig_style
        srv._effective_style = orig_eff
        srv._auth_required_by_app = orig_auth_req
        srv._config_cache = orig_config_cache
        srv._config_path = orig_config_path
        srv._theme = orig_theme
        srv._branding.clear()
        srv._branding.update(orig_branding)
        srv._custom_css = orig_custom_css
        srv._custom_js = orig_custom_js

        reg._manual.clear()
        reg._manual.extend(orig_manual)
        reg.policy = orig_policy
        reg._explicit = orig_explicit
        reg._records = None

        for key, prev in orig_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev

        if tmp_ctx is not None:
            tmp_ctx.cleanup()


@dataclass
class PluginTestHarness:
    """Active test harness returned by :func:`plugin_test_client`."""

    plugin: Any
    app: Starlette
    client: TestClient
    data_dir: Path
    csp: CspOption = "strict"
    require_auth: bool = False

    @property
    def plugin_name(self) -> str:
        name = getattr(self.plugin, "name", None)
        if not isinstance(name, str) or not name:
            raise ValueError("Plugin must define a non-empty string 'name' attribute")
        return name

    def manifest(self, *, headers: Optional[dict[str, str]] = None) -> dict[str, Any]:
        """Fetch and parse ``GET /api/shell/manifest``."""
        resp = self.client.get("/api/shell/manifest", headers=headers)
        assert resp.status_code == 200, f"GET /api/shell/manifest returned {resp.status_code}: {resp.text}"
        return resp.json()

    def ws_ticket(self, *, headers: Optional[dict[str, str]] = None) -> str:
        """Mint a single-use WebSocket ticket via ``POST /api/auth/ws-ticket``."""
        resp = self.client.post("/api/auth/ws-ticket", headers=headers)
        assert resp.status_code == 200, f"POST /api/auth/ws-ticket returned {resp.status_code}: {resp.text}"
        ticket = resp.json().get("ticket")
        assert isinstance(ticket, str) and ticket, "Expected a non-empty ticket string"
        return ticket

    def assert_contract(
        self,
        *,
        headers: Optional[dict[str, str]] = None,
        check_csp: bool = True,
        check_ws_ticket: bool = True,
        check_static: bool = True,
        check_shell_isolation: bool = True,
    ) -> dict[str, Any]:
        """Verify core PraisonAIUI plugin & shell host contracts.

        Returns the parsed manifest dict on success.
        """
        manifest = self.manifest(headers=headers)
        name = self.plugin_name

        # 1. Plugin record present and healthy.
        plugins = {p["name"]: p for p in manifest.get("plugins", [])}
        assert name in plugins, f"Plugin {name!r} missing from manifest.plugins: {list(plugins)}"
        assert plugins[name]["status"] == "ok", f"Plugin {name!r} status is {plugins[name]}"

        # 2. Every page declared by the plugin renders shell HTML cleanly.
        plugin_pages = [
            p for p in manifest.get("pages", []) if p.get("source") == f"plugin:{name}"
        ]
        pages_hook = getattr(self.plugin, "pages", None)
        if callable(pages_hook):
            declared = list(pages_hook() or [])
            assert len(plugin_pages) == len(declared), (
                f"Expected {len(declared)} pages for plugin {name!r}, found {len(plugin_pages)}"
            )

        for page in plugin_pages:
            pid = page["id"]
            resp = self.client.get(f"/{pid}", headers=headers)
            assert resp.status_code == 200, f"GET /{pid} returned {resp.status_code}"
            assert "text/html" in resp.headers.get("content-type", "")
            if check_csp and self.csp is not None:
                csp_val = resp.headers.get("content-security-policy", "")
                assert "'sha256-" in csp_val, f"Missing sha256 script hash in CSP for /{pid}"
                if "script-src" in csp_val:
                    script_src = csp_val.split("script-src", 1)[1].split(";", 1)[0]
                    assert "'unsafe-inline'" not in script_src, (
                        f"script-src must not allow 'unsafe-inline': {script_src}"
                    )
            if check_static and page.get("module"):
                mod_url = str(page["module"])
                if mod_url.startswith("/"):
                    mod_resp = self.client.get(mod_url, headers=headers)
                    assert mod_resp.status_code == 200, f"GET {mod_url} returned {mod_resp.status_code}"
                    if mod_url.startswith("/_plugins/"):
                        assert mod_resp.headers.get("cache-control") == "no-cache", (
                            f"Expected Cache-Control: no-cache on {mod_url}, got {mod_resp.headers.get('cache-control')!r}"
                        )

        # 2b. Every layout declared by the plugin is present in manifest.layouts and serves its JS/CSS + SRI.
        layouts_hook = getattr(self.plugin, "layouts", None)
        if callable(layouts_hook):
            declared_layouts = list(layouts_hook() or [])
            available_layouts = {
                entry["id"]: entry
                for entry in (manifest.get("layouts") or {}).get("available", [])
                if entry.get("source") == f"plugin:{name}"
            }
            assert len(available_layouts) == len(declared_layouts), (
                f"Expected {len(declared_layouts)} layouts for plugin {name!r}, found {len(available_layouts)}"
            )
            if check_static:
                for entry in available_layouts.values():
                    for field_name, sri_field in (("module", "integrity"), ("css", "cssIntegrity")):
                        asset_url = entry.get(field_name)
                        if asset_url and str(asset_url).startswith("/"):
                            asset_resp = self.client.get(str(asset_url), headers=headers)
                            assert asset_resp.status_code == 200, (
                                f"GET {asset_url} returned {asset_resp.status_code}"
                            )
                            if str(asset_url).startswith("/_plugins/"):
                                assert asset_resp.headers.get("cache-control") == "no-cache", (
                                    f"Expected Cache-Control: no-cache on {asset_url}"
                                )
                                assert str(entry.get(sri_field, "")).startswith("sha384-"), (
                                    f"Expected sha384 {sri_field} for {asset_url}"
                                )

        # 3. WebSocket ticket endpoint works when open or authenticated headers are supplied.
        if check_ws_ticket and (not self.require_auth or headers):
            self.ws_ticket(headers=headers)

        # 4. Shell-only isolation: general agent routes stay unmounted (404).
        if check_shell_isolation:
            sessions_resp = self.client.get("/sessions", headers=headers)
            assert sessions_resp.status_code == 404, (
                f"Expected /sessions to be 404 in shell-only host, got {sessions_resp.status_code}"
            )

        return manifest


@contextmanager
def plugin_test_client(
    plugin: Any,
    *,
    extra_plugins: Optional[Iterable[Any]] = None,
    pages: Optional[Iterable[str]] = None,
    routes: Optional[Sequence[BaseRoute]] = None,
    config: Optional[dict[str, Any]] = None,
    csp: CspOption = "strict",
    require_auth: bool = False,
    data_dir: Optional[Path] = None,
) -> Iterator[PluginTestHarness]:
    """Mount ``plugin`` inside an isolated :func:`create_shell_app` with ASGI lifespan active."""
    all_plugins = [plugin, *(list(extra_plugins) if extra_plugins else [])]
    with isolated_aiui_state(data_dir=data_dir) as resolved_dir:
        app = create_shell_app(
            config=config,
            pages=pages,
            plugins=all_plugins,
            routes=routes,
            csp=csp,
            require_auth=require_auth,
        )
        with TestClient(app) as client:
            yield PluginTestHarness(
                plugin=plugin,
                app=app,
                client=client,
                data_dir=resolved_dir,
                csp=csp,
                require_auth=require_auth,
            )


__all__ = [
    "PluginTestHarness",
    "isolated_aiui_state",
    "plugin_test_client",
]
