"""Server module - FastAPI + SSE for real-time AI chat."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator, Callable, Dict, Optional

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from starlette.routing import Mount, Route, request_response

from praisonaiui import page_params
from praisonaiui.datastore import BaseDataStore, JSONFileDataStore
from praisonaiui.features import auto_register_defaults, get_features
from praisonaiui.http_guard import ws_ticket_handler
from praisonaiui.provider import BaseProvider, ReplyText, RunEventType
from praisonaiui.schemas import (  # noqa: F401  (re-exported via praisonaiui.__getattr__)
    get_component_schemas,
    register_component_schema,
    reset_component_schemas,
)
from praisonaiui.static_gzip import (  # noqa: F401  (gzip_static: re-exported)
    CachedGzipStaticFiles,
    NoCacheStaticFiles,
    gzip_body,
    gzip_file_response,
    gzip_static,
)
from praisonaiui.utils import json_for_html

# Registry for callbacks
_callbacks: dict[str, Callable] = {}
_agents: dict[str, dict[str, Any]] = {}
# Registry for dashboard pages (protocol-driven)
_pages: dict[str, dict[str, Any]] = {}
# Registry for page action handlers (form submissions)
_page_actions: dict[str, Callable] = {}
# Registry for sidebar page badges (static str/int or zero-arg callable)
_page_badges: dict[str, Any] = {}
# User-defined page whitelist — None means "show all built-in pages"
_enabled_pages: Optional[set[str]] = None
_all_pages_listed = False  # set_pages("all") / set_pages("ops"): every layout lists every group
_pages_configured = False  # True once set_pages() / only_my_pages() was explicitly called

# Named page presets for set_pages() and `aiui run --preset`.
PAGE_PRESETS: dict[str, Optional[tuple[str, ...]]] = {
    "minimal": ("chat",),
    "agent": ("chat", "sessions", "approvals", "usage", "memory"),
    "ops": None,
    "all": None,
}
# Track which page IDs were added by @aiui.page() (always shown)
_custom_page_ids: set[str] = set()
# Built-in page ids the last create_app() put into _pages (from plugin records)
_builtin_page_ids: set[str] = set()


# Pluggable datastore (default: SDK-backed store if available, else JSON file store)
def _init_default_datastore() -> BaseDataStore:
    """Try SDK-backed store first (unifies with praisonai-agents session store),
    fall back to AIUI's own JSONFileDataStore."""
    try:
        from praisonaiui.datastore_sdk import SDKFileDataStore

        return SDKFileDataStore()
    except (ImportError, Exception):
        return JSONFileDataStore()


_datastore: BaseDataStore = _init_default_datastore()
# Pluggable AI provider (default: PraisonAI)
_provider: Optional[BaseProvider] = None  # lazy-init to avoid circular import
# Track active tasks per session for server-side abort
_active_tasks: dict[str, asyncio.Task] = {}
# Server start time for uptime calculation
_server_start_time: float = time.time()


def _get_data_dir() -> Path:
    """Return the AIUI data directory, configurable via AIUI_DATA_DIR env var."""
    data_dir = Path(os.environ.get("AIUI_DATA_DIR", str(Path.home() / ".praisonaiui")))
    data_dir.mkdir(parents=True, exist_ok=True)
    # Align SDK data dir → same location so schedules, memory, sessions
    # all live in one place instead of split across ~/.praisonai/ and ~/.praisonaiui/
    os.environ.setdefault("PRAISONAI_HOME", str(data_dir))
    return data_dir


# Server config path (set during create_app)
_config_path: Optional[Path] = None
_config_cache: Optional[dict] = None
# Explicit style set via aiui.set_style() — None means "not set"
_style: Optional[str] = None
# Branding config set via aiui.set_branding() — overrides YAML/defaults.
# An empty logo means "no logo": every UI draws the PraisonAI brand glyph.
_branding: dict[str, str] = {"title": "PraisonAI", "logo": ""}
# Theme config set via aiui.set_theme() — overrides YAML site.theme
_theme: Optional[dict[str, Any]] = None
# Custom CSS set via aiui.set_custom_css()
_custom_css: Optional[str] = None
# Custom JS set via aiui.set_custom_js() — contents of a local .js file
_custom_js: Optional[str] = None
# Chat features override set via aiui.set_chat_features()
_chat_features: Optional[dict[str, Any]] = None
# External agent settings panel entries set via aiui.set_settings()
_agent_settings: Optional[list[dict[str, Any]]] = None
# Dashboard config set via aiui.set_dashboard()
_dashboard_config: Optional[dict[str, Any]] = None
# Feedback configuration
_feedback_enabled: bool = True


def reset_state() -> None:
    """Reset all mutable server state to initial values.

    Intended for test isolation — call in test fixtures to avoid
    state leaking between tests.  Not for production use.
    """
    global _style, _branding, _theme, _custom_css, _custom_js, _chat_features
    global _dashboard_config, _agent_settings, _provider, _config_path, _config_cache
    global _chat_mode, _chat_preview, _brand_color, _effective_style, _selected_profile, _feedback_enabled
    global _jobs_api_config
    _callbacks.clear()
    _agents.clear()
    _pages.clear()
    _page_actions.clear()
    _page_badges.clear()
    page_params.reset()
    _enabled_pages_ref = globals()
    _enabled_pages_ref["_enabled_pages"] = None
    _enabled_pages_ref["_all_pages_listed"] = False
    _enabled_pages_ref["_pages_configured"] = False
    _custom_page_ids.clear()
    _builtin_page_ids.clear()
    _active_tasks.clear()
    _logs = sys.modules.get("praisonaiui.features.logs")
    if _logs is not None:  # never import a feature module just to reset it
        _logs.get_log_buffer().clear()
    _style = None
    _branding = {"title": "PraisonAI", "logo": ""}
    _theme = None
    _custom_css = None
    _custom_js = None
    _chat_features = None
    _agent_settings = None
    _dashboard_config = None
    _provider = None
    _config_path = None
    _config_cache = None
    _chat_mode = None
    _chat_preview = None
    _brand_color = None
    _effective_style = "chat"
    _selected_profile = {"id": None}
    _feedback_enabled = True
    _jobs_api_config = {"apiBase": "/api/jobs", "backend": "aiui"}
    try:
        from praisonaiui.jobs_proxy import set_jobs_proxy

        set_jobs_proxy(None)
    except ImportError:
        pass
    # Reset ThemeManager singleton (custom themes, mode, etc.)
    try:
        from praisonaiui.features.theme import reset_theme_manager

        reset_theme_manager()
    except Exception:
        pass
    # Reset the entry-point plugin registry (register_plugin, set_extensions)
    try:
        from praisonaiui.plugin_registry import get_plugin_registry

        get_plugin_registry().reset()
    except Exception:
        pass
    global _auth_required_by_app
    _auth_required_by_app = False
    _shell_cache.clear()
    _shell_theme_extra.clear()
    # Reset user-registered component schemas (built-ins are preserved)
    try:
        reset_component_schemas()
    except Exception:
        pass


#: The style of a server nobody chose one for (``create_app``, ``aiui run``).
DEFAULT_STYLE = "app"
#: Printed when the legacy ``dashboard`` style is chosen.
LEGACY_DASHBOARD_NOTICE = "dashboard is the legacy UI; use --style app for the new shell"


def set_style(style: str) -> None:
    """Set the UI style from Python code (call before server starts).

    Valid values: 'app' (the React app shell, the default), 'dashboard' (the
    legacy vanilla UI), 'chat', 'agents', 'playground', 'docs', 'custom'.
    ``AIUI_SHELL=app`` turns 'dashboard' into 'app'; ``AIUI_SHELL=legacy``
    turns 'app' back into 'dashboard'.
    This takes priority over auto-detection but is overridden by CLI --style.
    """
    global _style
    _style = style


def set_branding(title: str = "PraisonAI", logo: str = "") -> None:
    """Set the sidebar branding (title and logo).

    ``logo`` is an image URL or path (``/static/logo.svg``, ``https://…``,
    ``data:image/…``) or a short text mark. Empty (the default) draws the
    PraisonAI brand glyph. Configurable from ``app.py`` or ``config.yaml``
    (under ``site.title`` and ``site.logo``).  Call before the server starts.

    Example::

        aiui.set_branding(title="MyApp", logo="/static/logo.svg")
    """
    global _branding
    _branding = {"title": title, "logo": logo}


def set_theme(
    preset: str = "zinc",
    dark_mode: Optional[bool] = True,
    radius: str = "md",
) -> None:
    """Set the UI theme from Python code.

    Controls the color palette, dark/light mode, and border radius.
    Takes priority over YAML ``site.theme`` but can be overridden by
    the development dashboard.

    Args:
        preset: Color palette name. Options: zinc, slate, stone, gray,
                neutral, red, orange, amber, yellow, lime, green,
                emerald, teal, cyan, sky, blue, indigo, violet,
                purple, fuchsia, pink, rose (or any custom theme name).
        dark_mode: True for dark background, False for light, None to
                leave the colour mode to YAML ``site.theme`` or, without
                one, to the viewer's choice and the OS.
        radius: Corner roundness. Options: none, sm, md, lg, xl.

    Example::

        import praisonaiui as aiui
        aiui.set_theme(preset="blue", dark_mode=True, radius="lg")
    """
    global _theme
    _theme = {"preset": preset, "radius": radius}
    if dark_mode is not None:
        _theme["darkMode"] = dark_mode
    # Sync with ThemeManager so /api/theme returns correct state
    try:
        from praisonaiui.features.theme import get_theme_manager

        mgr = get_theme_manager()
        if preset in mgr.list_themes():
            mgr.set_theme(preset)
        if dark_mode is not None:
            mgr.set_mode("dark" if dark_mode else "light")
        mgr.set_radius(radius)
    except Exception:
        pass  # Graceful fallback if theme feature not loaded


def set_custom_css(css: str) -> None:
    """Inject custom CSS into the UI.

    The CSS string is added as an inline ``<style>`` tag in the served
    HTML page. Use this to override any default styles.

    Args:
        css: Raw CSS string.

    Example::

        import praisonaiui as aiui
        aiui.set_custom_css('''
            :root {
                --db-accent: #22c55e;
                --db-bg: #000000;
            }
            .chat-msg-user .chat-msg-content {
                background: #22c55e;
            }
        ''')
    """
    global _custom_css
    _custom_css = css


def set_custom_js(path: str | Path) -> None:
    """Inject a local JavaScript file into the UI.

    Reads the file at ``path`` and serves it at ``/custom.js``. A
    ``<script src="/custom.js">`` tag is injected into the host HTML
    *after* the plugin loader. ``window.aiui`` registry APIs
    (``registerView``, ``registerComponent``, ``registerSlot``,
    ``registerSurfaceRenderer``) can be called directly at load time:
    calls made before the dashboard module is ready are queued and
    replayed, and a view registered for the active page re-renders it.

    Use this to ship client-side extensions from your Python app without
    modifying the package bundle.

    Args:
        path: Local filesystem path (``str`` or ``pathlib.Path``) to a
            ``.js`` file.

    Raises:
        FileNotFoundError: if ``path`` does not exist.

    Example::

        import praisonaiui as aiui
        aiui.set_custom_js("plugin.js")

    Where ``plugin.js`` contains::

        window.aiui.registerComponent('timeline', function(comp) {
            // ...render DOM and return it
        });
    """
    global _custom_js
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"Custom JS file not found: {p}")
    _custom_js = p.read_text(encoding="utf-8")


def set_chat_features(
    *,
    history: bool = True,
    streaming: bool = True,
    file_upload: bool = False,
    audio: bool = False,
    reasoning: bool = True,
    tools: bool = True,
    multimedia: bool = True,
    feedback: bool = False,
) -> None:
    """Configure which chat features are enabled in the UI.

    Controls visibility of chat sub-features like the session history
    sidebar, file upload button, audio input, etc.

    Args:
        history: Show session history sidebar (default True).
        streaming: Enable streaming responses (default True).
        file_upload: Show file upload button (default False).
        audio: Show audio input button (default False).
        reasoning: Show reasoning/thinking steps (default True).
        tools: Show tool call displays (default True).
        multimedia: Enable multimedia rendering (default True).
        feedback: Show feedback buttons (default False).

    Example::

        import praisonaiui as aiui
        aiui.set_chat_features(history=False)  # Hide session sidebar
    """
    global _chat_features
    _chat_features = {
        "history": history,
        "streaming": streaming,
        "fileUpload": file_upload,
        "audio": audio,
        "reasoning": reasoning,
        "tools": tools,
        "multimedia": multimedia,
        "feedback": feedback,
    }


def set_settings(entries: list[dict[str, Any]]) -> None:
    """Expose external agent settings for the dashboard settings panel.

    Args:
        entries: List of setting descriptors (id, label, type, value, etc.).

    Example::

        import praisonaiui as aiui
        aiui.set_settings([{"id": "model", "label": "Model", "value": "gpt-4o-mini"}])
    """
    global _agent_settings
    _agent_settings = list(entries)


def set_dashboard(
    *,
    sidebar: bool = True,
    page_header: bool = True,
    modules: list[str] | None = None,
    plugin_dirs: list[str] | None = None,
    plugins: list[str] | None = None,
    groups: dict[str, Any] | None = None,
) -> None:
    """Configure dashboard layout options.

    Controls visibility of dashboard UI elements like the sidebar
    navigation panel.

    Args:
        sidebar: Show the left sidebar navigation (default True).
        page_header: Show the page title/description header (default True).
        modules: Optional JS modules to load (``jobs``, ``auth``, ``api``).
        plugin_dirs: Extra paths to scan for ``dashboard-plugins`` manifests.
        plugins: Allowlist of dashboard plugin names to enable. ``None``
            (default) enables every discovered plugin (bundled, home and
            ``plugin_dirs``); ``[]`` disables all. Applies to both the sidebar
            pages and the browser plugin manifest. This scopes navigation only;
            it is not an authorization boundary for API routes.
        groups: App shell sidebar groups, merged over the built-in defaults:
            ``order`` (group names in display order), ``last`` (the group
            pinned last) and ``folded`` (groups that start collapsed), e.g.
            ``{"folded": []}``. The legacy dashboard ignores it.

    Example::

        import praisonaiui as aiui
        aiui.set_style("dashboard")
        aiui.set_dashboard(sidebar=False)  # Chat-only dashboard, no sidebar
        aiui.set_dashboard(modules=["jobs", "auth"])
    """
    global _dashboard_config
    _dashboard_config = {
        "sidebar": sidebar,
        "pageHeader": page_header,
        "modules": list(modules) if modules else [],
        "pluginDirs": list(plugin_dirs) if plugin_dirs else [],
    }
    if plugins is not None:
        _dashboard_config["plugins"] = list(plugins)
    if groups is not None:
        _dashboard_config["groups"] = dict(groups)


def _dashboard_plugin_allowlist() -> list[str] | None:
    """Plugin-name allowlist from ``set_dashboard(plugins=...)`` (``None`` = all).

    Without one, an explicit :func:`set_pages` list keeps only the folders
    whose page it names: folders in ``~/.praisonai/dashboard-plugins`` are
    shared by every app on the machine, and a focused app must not get them.
    """
    allowed = (_dashboard_config or {}).get("plugins")
    allowed = list(allowed) if allowed is not None else None
    if allowed is None and _enabled_pages is not None:
        allowed = [
            m["name"]
            for m in _discover_all_dashboard_folders()
            if ((m.get("page") or {}).get("id") or m["name"]) in _enabled_pages
        ]
    return _without_disabled_builtin_folders(allowed)


def _dashboard_folder_dirs() -> list[str]:
    """Extra dashboard-plugin dirs from ``set_dashboard()`` and the YAML ``dashboard`` section."""
    extra: list[str] = []
    for cfg in (_dashboard_config or {}, _resolved_dashboard_config() or {}):
        for d in cfg.get("pluginDirs") or cfg.get("plugin_dirs") or []:
            if d not in extra:
                extra.append(d)
    return extra


def _discover_all_dashboard_folders() -> list[dict[str, Any]]:
    """Every dashboard-plugin folder on this machine, before any allowlist."""
    try:
        from praisonaiui.dashboard_plugins import discover_dashboard_plugins

        return discover_dashboard_plugins(_dashboard_folder_dirs(), None)
    except Exception:  # noqa: BLE001 - never break page listing over this
        logging.getLogger(__name__).debug("dashboard-plugin discovery failed", exc_info=True)
        return []


def _without_disabled_builtin_folders(allowed: list[str] | None) -> list[str] | None:
    """Drop bundled dashboard-plugin folders owned by a disabled built-in.

    A built-in may ship one of its pages as a bundled ``dashboard-plugins``
    folder (kanban does). Without this, switching the built-in off would let
    the folder put the same page straight back. A folder of the same name
    that the user installed (home dir, ``plugin_dirs``) is not affected.
    """
    try:
        from praisonaiui.plugin_registry import get_plugin_registry

        reg = get_plugin_registry()
        owned = {
            str(name)
            for rec in reg.builtin_records()
            if rec.status == "disabled"
            for name in getattr(rec.plugin, "dashboard_plugins", ()) or ()
        }
        if not owned:
            return allowed
        from praisonaiui import dashboard_plugins as _dp

        # Callers scan different extra dirs (set_dashboard() or the YAML
        # dashboard section), so list names over all of them. Extra dirs only
        # add names: a name's first folder (home, then bundled) is the same
        # whichever extras are scanned.
        extra = _dashboard_folder_dirs()
        bundled = _dp._BUILTIN_PLUGIN_ROOT.resolve()
        return [
            m["name"]
            for m in _dp.discover_dashboard_plugins(extra, allowed)
            if not (m["name"] in owned and Path(m["root"]).parent == bundled)
        ]
    except Exception:  # noqa: BLE001 - never break page listing over this
        logging.getLogger(__name__).debug("dashboard-plugin ownership check failed", exc_info=True)
        return allowed


_jobs_api_config: dict[str, str] = {"apiBase": "/api/jobs", "backend": "aiui"}


def set_jobs_proxy(url: str | None, *, token: str | None = None) -> None:
    """Forward ``/api/jobs/*`` to an external jobs server ``/api/v1/runs/*``.

    *token* is sent upstream as a Bearer credential; aiui's own credentials never are.
    """
    from praisonaiui.jobs_proxy import set_jobs_proxy as _set

    _set(url, token=token)


def get_jobs_proxy_url() -> str | None:
    from praisonaiui.jobs_proxy import get_jobs_proxy_url as _get

    return _get()


def set_jobs_api(*, api_base: str = "/api/jobs", backend: str = "aiui") -> None:
    """Configure dashboard jobs view API paths."""
    global _jobs_api_config
    _jobs_api_config = {
        "apiBase": api_base.rstrip("/") or "/api/jobs",
        "backend": backend,
    }


def set_jobs_backend(name: str) -> None:
    """Shortcut: ``praisonai`` → ``/api/v1/runs``, ``aiui`` → ``/api/jobs``."""
    if name == "praisonai":
        set_jobs_api(api_base="/api/v1/runs", backend="praisonai")
    else:
        set_jobs_api(api_base="/api/jobs", backend="aiui")


# Chat mode config set via aiui.set_chat_mode()
_chat_mode: Optional[dict[str, Any]] = None

# Chat + canvas split preview (opt-in via chat-canvas page)
_chat_preview: Optional[dict[str, Any]] = None


def set_chat_preview(
    enabled: bool = True,
    *,
    surface_id: str = "main",
    width: str = "40%",
) -> None:
    """Configure same-window chat + canvas split preview.

    When enabled, use the ``chat-canvas`` dashboard page (chat left, live
    A2UI surface right). The vanilla ``chat`` page is unchanged.

    Args:
        enabled: Expose preview settings in ``/ui-config.json``.
        surface_id: Default A2UI surface id for the preview panel.
        width: CSS width of the preview column (e.g. ``"40%"``, ``"420px"``).

    Example::

        import praisonaiui as aiui
        aiui.set_chat_preview(enabled=True, surface_id="main", width="38%")
        aiui.set_pages(["chat-canvas", "chat", "canvas"])
    """
    global _chat_preview
    _chat_preview = {
        "enabled": enabled,
        "surfaceId": surface_id,
        "width": width,
    }


def set_chat_mode(
    mode: str = "fullpage",
    *,
    position: tuple[int, int] | None = None,
    size: tuple[int, int] | None = None,
    resizable: bool = True,
    minimized: bool = False,
) -> None:
    """Configure chat window display mode.

    Controls how the chat interface is rendered — as a full page,
    floating window, or sidebar panel.

    Args:
        mode: Display mode. Options:
            - "fullpage" (default): Chat fills the main content area
            - "floating": Resizable floating window (bottom-right)
            - "sidebar": Fixed panel on the right side
        position: (bottom, right) pixel offset for floating mode.
            Default: (20, 20)
        size: (width, height) initial size for floating mode.
            Default: (400, 500)
        resizable: Allow resizing the floating window. Default True.
        minimized: Start minimized (floating mode only). Default False.

    Example::

        import praisonaiui as aiui
        aiui.set_chat_mode("floating", position=(20, 20), size=(420, 550))
    """
    global _chat_mode
    _chat_mode = {
        "mode": mode,
        "position": list(position) if position else [20, 20],
        "size": list(size) if size else [400, 500],
        "resizable": resizable,
        "minimized": minimized,
    }


# Brand color set via aiui.set_brand_color()
_brand_color: Optional[str] = None


def set_brand_color(color: str) -> None:
    """Set the brand/primary accent color.

    This color is used for primary buttons, links, and highlights
    throughout the UI. Overrides the theme's default accent color.

    Args:
        color: Hex color (e.g. "#6366f1") or CSS color value.

    Example::

        import praisonaiui as aiui
        aiui.set_brand_color("#818cf8")  # Indigo-400
    """
    global _brand_color
    _brand_color = color


def set_sidebar_config(
    *,
    collapsible: bool = True,
    default_collapsed: bool = False,
    width: int = 260,
    min_width: int = 200,
    max_width: int = 360,
) -> None:
    """Configure sidebar behavior.

    Args:
        collapsible: Allow sidebar to be collapsed. Default True.
        default_collapsed: Start with sidebar collapsed. Default False.
        width: Default sidebar width in pixels. Default 260.
        min_width: Minimum width when resizing. Default 200.
        max_width: Maximum width when resizing. Default 360.

    Example::

        import praisonaiui as aiui
        aiui.set_sidebar_config(collapsible=True, width=280)
    """
    global _dashboard_config
    if _dashboard_config is None:
        _dashboard_config = {}
    _dashboard_config.update(
        {
            "sidebarCollapsible": collapsible,
            "sidebarCollapsed": default_collapsed,
            "sidebarWidth": width,
            "sidebarMinWidth": min_width,
            "sidebarMaxWidth": max_width,
        }
    )


def _safe_accent_var(key: str, value: Any) -> bool:
    """Only values that cannot break out of the dashboard's ``<style>`` tag."""
    from praisonaiui.features.theme import is_valid_accent, normalize_rgb_triple
    from praisonaiui.themes import _CSS_LENGTH

    if not isinstance(value, str):
        return False
    if key == "--db-accent-rgb":
        return normalize_rgb_triple(value) == value
    if key == "--db-radius":
        return bool(_CSS_LENGTH.match(value.strip()))
    return is_valid_accent(value)


def register_theme(name: str, variables: dict[str, str]) -> None:
    """Register a custom theme preset via the protocol-driven ThemeManager.

    The theme becomes available in the theme picker UI and via the
    ``/api/theme`` API.  Only ``accent`` is required — ``accentRgb`` is
    auto-derived from the hex color if not provided.

    Args:
        name: Unique theme name (e.g. "ocean", "sunset").
        variables: Dict with at least ``{"accent": "#hexcolor"}``.

    Example::

        import praisonaiui as aiui
        aiui.register_theme("ocean", {"accent": "#0077b6"})
        aiui.register_theme("sunset", {"accent": "#ff6b35", "accentRgb": "255,107,53"})
    """
    from praisonaiui.features.theme import get_theme_manager

    get_theme_manager().register_theme(name, variables)


def set_pages(page_ids: "list[str] | str") -> None:
    """Choose which pages the app shows, besides its own.

    Only the listed page ids appear: built-in pages, the app shell's layout
    pages (``start``, ``artifacts``, ``connect``, ...) and dashboard-plugin
    folders (``~/.praisonai/dashboard-plugins``, shared by every app on the
    machine). Pages the app registers itself (``@aiui.page()``,
    ``register_page``, ``register_plugin``) and installed entry-point plugins
    always appear. Call before the server starts (typically in ``app.py``).
    An id that names no page is reported with a warning at startup.

    Example::

        import praisonaiui as aiui
        aiui.set_pages(["chat"])   # Chat plus the app's own pages

    Pass an empty list (or call :func:`only_my_pages`) to show only the
    app's own pages. If never called, every page is shown.

    ``set_pages("minimal")`` shows only Chat plus the app's own pages.
    ``set_pages("agent")`` adds core agent ops pages (Chat, Sessions,
    Approvals, Usage, Memory). ``set_pages("ops")`` / ``set_pages("all")``
    shows every page and makes every layout's sidebar list them all, grouped
    (Agent, Work, Control, ...), as the legacy dashboard did: each page in its
    React version where there is one, else the legacy view inside the app shell.
    """
    global _enabled_pages, _all_pages_listed, _pages_configured
    if isinstance(page_ids, str):
        if page_ids not in PAGE_PRESETS:
            valid = ", ".join(repr(k) for k in PAGE_PRESETS)
            raise ValueError(
                f"set_pages() takes a list of page ids or a preset ({valid}), not {page_ids!r}"
            )
        preset = PAGE_PRESETS[page_ids]
        if preset is None:
            _enabled_pages, _all_pages_listed = None, True
        else:
            _enabled_pages, _all_pages_listed = set(preset), False
        _pages_configured = True
        return
    _enabled_pages = set(page_ids)
    _all_pages_listed = False
    _pages_configured = True


def only_my_pages(*keep: str) -> None:
    """Show only the app's own pages, plus the built-in page ids in ``keep``.

    ``aiui.only_my_pages("chat")`` is ``aiui.set_pages(["chat"])``: the
    app's pages and Chat, and nothing from aiui or other apps.
    """
    set_pages(list(keep))


def _unknown_set_pages_ids(known: set[str]) -> list[str]:
    """The :func:`set_pages` ids that name no page from any source."""
    if not _enabled_pages:
        return []
    return sorted(_enabled_pages - known)


def _config_page_whitelist(builtin_pages: list[dict]) -> Optional[set[str]]:
    """The built-in page whitelist from config.yaml ``pages:``, or None.

    ``pages.enabled: [chat, logs]`` shows only those built-ins;
    ``pages.disabled: [usage]`` shows every built-in except those.
    """
    try:
        from praisonaiui.config_store import get_config_store
    except ImportError:
        return None
    try:
        cfg = get_config_store()
        pages_cfg = (cfg.get_section("pages") if cfg else None) or {}
    except Exception as exc:  # noqa: BLE001 - a bad config must not stop the server
        logging.getLogger(__name__).warning("config.yaml pages: could not be read: %s", exc)
        return None
    if not isinstance(pages_cfg, dict):
        logging.getLogger(__name__).warning(
            "config.yaml pages: must be a mapping with enabled/disabled lists; ignored"
        )
        return None
    enabled = pages_cfg.get("enabled")
    disabled = pages_cfg.get("disabled")
    if enabled and isinstance(enabled, list):
        return {str(p) for p in enabled}
    if disabled and isinstance(disabled, list):
        hidden = {str(p) for p in disabled}
        return {p["id"] for p in builtin_pages if p["id"] not in hidden}
    return None


def remove_page(page_id: str) -> None:
    """Remove a page from the sidebar by its ID.

    Works for both built-in and custom pages.
    """
    _pages.pop(page_id, None)
    _custom_page_ids.discard(page_id)


def set_feedback_enabled(enabled: bool = True) -> None:
    """Enable or disable per-message feedback (thumbs up/down).

    When enabled, thumbs up/down buttons appear on assistant messages
    and feedback is stored via the datastore's record_feedback method.

    Args:
        enabled: Whether to enable feedback (default: True)
    """
    global _feedback_enabled
    _feedback_enabled = enabled


def get_style() -> Optional[str]:
    """Get the explicitly set style, or None if not set."""
    return _style


def detect_style() -> str:
    """Auto-detect the best UI style from registered callbacks and agents.

    Detection heuristics (in priority order):
      1. profiles callback + registered agents → 'agents'
      2. page:* callbacks registered → 'app' (the app shell lists the pages)
      3. reply callback → 'chat'
      4. fallback → 'chat'

    ``aiui run`` turns 'chat' into 'app' too; 'dashboard' is never detected
    (it is the legacy UI: ask for it with ``--style dashboard``).
    """
    has_profiles = "profiles" in _callbacks
    has_agents = bool(_agents)
    has_pages = any(k.startswith("page:") for k in _callbacks)

    if has_profiles and has_agents:
        return "agents"
    if has_pages:
        return "app"
    return "chat"


# ── Shared config helpers ────────────────────────────────────────────


def _get_site_section() -> dict:
    """Read the 'site' section from the config store, or return {}."""
    try:
        from praisonaiui.config_store import get_config_store

        cs = get_config_store()
        return (cs.get_section("site") if cs else {}) or {}
    except Exception:
        return {}


def _shell_default_theme() -> str:
    """The colour mode the app shell starts in before the viewer picks one.

    ``set_theme(dark_mode=...)`` wins, then YAML ``site.theme`` (``mode:
    light|dark|system`` or ``darkMode``). Without either the shell follows
    the OS (``system``).
    """
    if isinstance(_theme, dict) and isinstance(_theme.get("darkMode"), bool):
        return "dark" if _theme["darkMode"] else "light"
    section = _get_site_section().get("theme")
    if isinstance(section, dict):
        mode = section.get("mode")
        if mode in ("light", "dark", "system"):
            return mode
        dark = section.get("darkMode", section.get("dark_mode"))
        if isinstance(dark, bool):
            return "dark" if dark else "light"
    return "system"


# ── Dynamic HTML & plugin config generation ─────────────────────────


def _build_html(style: str, request: Optional[Request] = None) -> str:
    """Generate the host HTML based on style. No template files needed.

    The SDK owns the HTML. Users never write HTML.

    ``request`` only matters for style ``app``: it decides whether plugin
    browser surfaces are default-deny for this viewer (see
    :func:`_plugin_js_restricted`). Without it the safe (restricted) view is
    rendered.
    """
    # Branding-driven title: set_branding() → YAML config → default
    _site_section = _get_site_section()
    _site_title = (
        _site_section.get("title", _branding["title"]) if _site_section else _branding["title"]
    )
    # "app" is the React shell for the same product dashboard: same tab title.
    title = f"{_site_title} Dashboard" if style in ("dashboard", "app") else _site_title
    cache_bust = int(_server_start_time)

    # Anti-flicker: hide React content until plugins render (uses theme CSS vars)
    anti_flicker = ""
    theme_bootstrap = (
        '<script id="aiui-theme-bootstrap">'
        "(function(){try{var t=localStorage.getItem('aiui-theme-preference');"
        "if(t==='dark'||(t==='system'&&matchMedia('(prefers-color-scheme: dark)').matches))"
        "document.documentElement.classList.add('dark');"
        "else if(t==='light')document.documentElement.classList.remove('dark');"
        "}catch(e){}})();"
        "</script>"
    )
    if style == "app":
        # A viewer with no stored preference gets the app's default
        # (set_theme / YAML; see _shell_default_theme, also on
        # <html data-aiui-theme-default> for next-themes), else the OS mode,
        # before first paint (no light frame for a dark app).
        theme_bootstrap = (
            '<script id="aiui-theme-bootstrap">'
            "(function(){var d=document.documentElement,t=null;"
            "try{t=localStorage.getItem('aiui-theme-preference');}catch(e){}"
            "if(t!=='dark'&&t!=='light'&&t!=='system')t=d.getAttribute('data-aiui-theme-default');"
            "try{if(t!=='dark'&&t!=='light')"
            "t=matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light';}catch(e){}"
            "if(t==='dark')d.classList.add('dark');"
            "else if(t==='light')d.classList.remove('dark');"
            "})();"
            "</script>"
        )
    if style == "docs":
        anti_flicker = (
            '<style id="aiui-anti-flicker">'
            "html,body{background:var(--background)!important;color:var(--foreground)}"
            "#root>*{opacity:0;transition:opacity .15s ease}"
            "</style>"
        )
    # Dashboard style: legacy plugins own #root — skip React to prevent DOM war
    react_script = (
        ""
        if style == "dashboard"
        else f'<script type="module" crossorigin src="/assets/index.js?v={cache_bust}"></script>'
    )

    # Inject custom CSS if set via set_custom_css() or YAML site.custom_css
    # A tiny observer script keeps it as the last <style> in <head> so that
    # plugin-injected styles (DASHBOARD_STYLE, chat-view-styles, etc.) never
    # override user CSS via cascade order.
    custom_css_tag = ""
    _css = _custom_css
    if not _css and _site_section:
        _css = _site_section.get("custom_css") or _site_section.get("customCss")
    if isinstance(_css, str) and _css:  # a list of files is for `aiui build`
        custom_css_tag = (
            f'<style id="aiui-custom-css">{_css}</style>'
            '<script id="aiui-css-guard">'
            "(function(){"
            'var c=document.getElementById("aiui-custom-css");'
            "if(!c)return;"
            "new MutationObserver(function(ms){"
            "for(var i=0;i<ms.length;i++){"
            "for(var j=0;j<ms[i].addedNodes.length;j++){"
            "var n=ms[i].addedNodes[j];"
            'if(n.tagName==="STYLE"&&n.id!=="aiui-custom-css"){'
            "document.head.appendChild(c);"
            "}}}"
            "}).observe(document.head,{childList:true});"
            "})()"
            "</script>"
        )

    # Server-side theme variable injection (dashboard style)
    # Only inject accent-related vars with !important so that:
    #   1. Correct accent shows before JS runs (no flash of wrong color)
    #   2. User custom CSS can still override non-accent vars (--db-bg etc.)
    #   3. DASHBOARD_STYLE defaults handle remaining vars normally
    theme_vars_tag = ""
    _ACCENT_KEYS = {"--db-accent", "--db-accent-glow", "--db-accent-rgb", "--db-radius"}
    if style == "dashboard":
        try:
            from praisonaiui.features.theme import get_theme_manager

            mgr = get_theme_manager()
            tvars = mgr.get_vars()
            accent_pairs = ";".join(
                f"{k}:{v}!important"
                for k, v in tvars.items()
                if k in _ACCENT_KEYS and _safe_accent_var(k, v)
            ).replace("</", "<\\/")
            if accent_pairs:
                theme_vars_tag = f'<style id="aiui-server-theme">:root{{{accent_pairs}}}</style>'
        except Exception:
            pass

    # React app shell (style "app"): the shell owns #root and hosts the legacy
    # views; plugin bundles share its React through the import map.
    html_open = '<html lang="en">'
    shell_head = ""
    if style == "app":
        # ADR 0003: the Pro tokens and the default layout's look on first paint
        from praisonaiui.layouts import first_paint

        tokens, look_script = first_paint(style, restricted=_plugin_js_restricted(getattr(request, "scope", None)))
        html_open = (
            '<html lang="en" data-aiui-shell="react" '
            f'data-aiui-theme-default="{_shell_default_theme()}"{tokens}>'
        )
        theme_bootstrap += look_script
        theme_vars_tag = _shell_theme_tag()
        shell_head = _shell_head(cache_bust, request) + _shell_modulepreload_tags(request)

    canonical_script = (
        '<script id="aiui-canonical-url">'
        "(function(){var p=location.pathname.replace(/\\/+$/, '')||'/';"
        "if(p!==location.pathname){history.replaceState(null,'',"
        "p+location.search+location.hash);}})();"
        "</script>"
    )

    return (
        f"<!doctype html>{html_open}<head>"
        '<meta charset="UTF-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1.0">'
        f"{canonical_script}"
        f"{theme_bootstrap}"
        f'<link rel="stylesheet" href="/assets/index.css?v={cache_bust}">'
        f"{shell_head}"
        f"{anti_flicker}"
        f"{theme_vars_tag}"
        f"{custom_css_tag}"
        f"<title>{title}</title>"
        '</head><body style="margin:0">'
        '<div id="root"></div>'
        f"{react_script}"
        f'<script src="/plugins/plugin-loader.js?v={cache_bust}"></script>'
        f"{_custom_js_tag(cache_bust)}"
        "</body></html>"
    )


def _shell_modulepreload_tags(request: Optional[Request]) -> str:
    """``<link rel=modulepreload>`` for the chunks the app shell loads at boot.

    Without them the browser finds the shell mount chunk (and, on /chat, the
    chat page chunk) only after index.js has run: one more round trip before
    first paint. The list is the static closure of the index.html entry plus
    the shell mount chunk, and on the chat page also the ChatPage chunk, read
    from the build's aiui-manifest.json (the same walk as
    src/frontend/scripts/lib/build-manifest.mjs ``staticClosure``). index.js
    itself is left out: its script tag loads it with ``?v=``. Returns "" when
    the build has no manifest.
    """
    data = _cached_json_file(_frontend_templates_dir() / "aiui-manifest.json")
    if not isinstance(data, dict):
        return ""
    entry = data.get("index.html")
    if not isinstance(entry, dict):
        return ""

    def chunk(key: Any) -> dict[str, Any]:
        c = data.get(key) if isinstance(key, str) else None
        return c if isinstance(c, dict) else {}

    # The shell mount chunk has no src key (Rollup merges shell/mount.tsx with
    # modules it shares): it is the entry's lazy import named "mount".
    roots = ["index.html"] + [k for k in entry.get("dynamicImports") or [] if chunk(k).get("name") == "mount"]
    path = request.url.path if request is not None else "/"
    if path.strip("/").split("/", 1)[0] == "chat":
        roots += [
            k for k, c in data.items()
            if isinstance(c, dict) and c.get("name") == "ChatPage" and c.get("isDynamicEntry")
        ]

    seen: set[str] = set()
    stack = list(roots)
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        stack.extend(k for k in chunk(key).get("imports") or [] if isinstance(k, str))

    entry_file = entry.get("file")
    files = sorted(
        f for f in (chunk(k).get("file") for k in seen)
        if isinstance(f, str) and f.endswith(".js") and f != entry_file and _SAFE_ASSET_FILE.match(f)
    )
    return "".join(f'<link rel="modulepreload" crossorigin href="/{f}">' for f in files)


# A Vite output path (assets/<name>-<hash>.js): never markup-significant.
_SAFE_ASSET_FILE = re.compile(r"^assets/[A-Za-z0-9._-]+\.js$")


def _frontend_templates_dir() -> Path:
    """Directory holding the built React frontend (``assets/``, ``aiui-manifest.json``,
    ``aiui-externals.json``).

    Defaults to the packaged ``templates/frontend``. ``AIUI_TEMPLATES_DIR`` points
    it at another build, e.g. one copied with
    ``node scripts/sync-templates.mjs --dest <dir>``, without touching the
    packaged (tracked) files.
    """
    override = os.environ.get("AIUI_TEMPLATES_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).parent / "templates" / "frontend"


def _custom_js_tag(cache_bust: int) -> str:
    """Return a <script src="/custom.js"> tag if set_custom_js() was called."""
    if _custom_js is None:
        return ""
    return _CUSTOM_JS_QUEUE + f'<script src="/custom.js?v={cache_bust}"></script>'


# Registration stubs for /custom.js: the dashboard module loads
# asynchronously, so until it defines the real registry APIs these stubs
# queue calls on ``window.aiui.__queue``; dashboard.js replays them.
_CUSTOM_JS_QUEUE = (
    "<script>(function(a){a.__queue=a.__queue||[];"
    "['registerView','registerComponent','registerSlot','registerSurfaceRenderer']"
    ".forEach(function(n){if(!a[n])a[n]=function(){a.__queue.push([n,arguments]);};});"
    "})(window.aiui=window.aiui||{});</script>"
)


async def _serve_custom_js(request: Request) -> Response:
    """Serve the user's custom.js set via aiui.set_custom_js()."""
    if _custom_js is None:
        return Response(status_code=404)
    return Response(
        content=_custom_js,
        media_type="application/javascript",
    )


# Shared effective style — set by create_app(), read by _plugins_config()
_effective_style: str = "chat"


async def _plugins_config(request: Request) -> JSONResponse:
    """Dynamic plugins.json — style-aware, protocol-driven.

    Replaces the static plugins.json file. Each style loads only the
    plugins it needs, keeping the frontend lean.
    Uses _effective_style (set by create_app) so it stays in sync with
    the /ui-config.json endpoint.
    """
    style = _effective_style
    # Base plugins (always loaded)
    plugins: list[str] = ["fetch-retry"]
    if style in ("dashboard", "app"):
        # Under "app" the React shell imports dashboard.js itself (as a
        # runtime, never buildDashboard()), but the optional modules
        # allowlist (jobs/auth/api) is honoured exactly as for "dashboard".
        if style == "dashboard":
            plugins.append("dashboard")
        dash_cfg = _dashboard_config or {}
        for mod in dash_cfg.get("modules") or []:
            if mod in ("jobs", "auth", "api") and mod not in plugins:
                plugins.append(mod)
    elif style == "docs":
        # Code highlighting, copy buttons and mermaid come from the React
        # markdown renderer (Streamdown + Shiki + the bundled mermaid), so the
        # legacy highlight.js / code-copy / CDN mermaid plugins are not loaded.
        plugins += [
            "topnav",
            "content-loader",
            "nav-intercept",
            "homepage",
        ]
    # chat / agents / playground: Streamdown renders every markdown surface,
    # so only the base plugins load.
    return JSONResponse({"plugins": plugins})


async def _serve_index(request: Request) -> Response:
    """Serve dynamically generated HTML based on active style.

    Unmatched ``/api/*`` paths return a JSON 404 instead of the SPA shell so
    API clients never receive HTML with a 200 status.
    """
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            {"error": "Not Found", "path": request.url.path},
            status_code=404,
        )
    style = _effective_style  # Single source of truth (set by create_app)
    return gzip_body(request.scope, HTMLResponse(_build_html(style, request)))


#: Styles whose UI opens ``/<page id>`` as that page (dashboard.js
#: ``selectPage`` and the app shell router). Other styles have no page URLs.
_PAGE_PATH_STYLES = ("dashboard", "app")


def _is_page_navigation(scope: dict) -> bool:
    """True for a browser opening ``/<page id>`` (see ``NavigationRoute``).

    Some page ids (``agents``, ``sessions``) share their path with a JSON API
    that is matched before the page fallback. A navigation gets the page;
    API clients (``fetch`` sends ``*/*``) keep getting JSON.
    """
    from praisonaiui.http_guard import is_browser_navigation

    if _effective_style not in _PAGE_PATH_STYLES:
        return False
    page_id = scope.get("path", "")[1:]
    if not page_id or "/" in page_id or not is_browser_navigation(scope):
        return False
    if page_id in _pages:
        return True
    # Pages from plugins and dashboard-plugin folders (the rest of the nav).
    dash = _resolved_dashboard_config() or {}
    extra = dash.get("pluginDirs") or dash.get("plugin_dirs") or []
    return any(r.id == page_id for r in _page_records(_plugin_js_restricted(scope), extra))


# ── React app shell (style="app") ────────────────────────────────────
#
# ADR-0001 §2/§8. One Vite build: the shell is the same /assets/index.js entry
# (main.tsx switches on <html data-aiui-shell="react">). The server adds:
#   - an import map that points plugin bare specifiers (react, @aiui/sdk, …)
#     at /_aiui/externals/*.js shims re-exporting the shell's own instances;
#   - the shell manifest inline (<script id="aiui-boot">) and at
#     GET /api/shell/manifest;
#   - window.__AIUI_BUILD__ (cache-bust string for lazily imported legacy views).

# Set by create_app(): require_auth=True, YAML auth.requireAuth, or URL-token
# auth opted in. AUTH_ENFORCE (env) is read per request.
_auth_required_by_app: bool = False
# mtime-keyed caches for files read from the frontend templates dir
_shell_cache: dict[str, Any] = {}
# YAML site.theme accent/density for style "app" (see _sync_yaml_theme_for_shell)
_shell_theme_extra: dict[str, str] = {}

# Bare specifier -> shim slug (/_aiui/externals/<slug>.js). Mirrors
# SHELL_EXTERNALS in src/frontend/src/sdk/manifest.ts.
_SHELL_EXTERNALS: dict[str, str] = {
    "react": "react",
    "react/jsx-runtime": "react-jsx-runtime",
    "react-dom": "react-dom",
    "react-dom/client": "react-dom-client",
    "@aiui/sdk": "sdk",
}

# Used only when the served frontend build has no aiui-externals.json (a
# bundle built before scripts/gen-externals.mjs existed). Generated from
# React/ReactDOM 19.2.4 (production + development builds) and SDK_EXPORTS in
# src/frontend/src/sdk/manifest.ts; tests/unit/test_app_shell.py checks both.
_FALLBACK_EXTERNALS: dict[str, list[str]] = {
    "react": [
        "Activity", "Children", "Component", "Fragment", "Profiler", "PureComponent",
        "StrictMode", "Suspense", "__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE",
        "__COMPILER_RUNTIME", "act", "cache", "cacheSignal", "captureOwnerStack",
        "cloneElement", "createContext", "createElement", "createRef", "forwardRef",
        "isValidElement", "lazy", "memo", "startTransition", "unstable_useCacheRefresh",
        "use", "useActionState", "useCallback", "useContext", "useDebugValue",
        "useDeferredValue", "useEffect", "useEffectEvent", "useId", "useImperativeHandle",
        "useInsertionEffect", "useLayoutEffect", "useMemo", "useOptimistic", "useReducer",
        "useRef", "useState", "useSyncExternalStore", "useTransition", "version",
    ],
    "react/jsx-runtime": ["Fragment", "jsx", "jsxs"],
    "react-dom": [
        "__DOM_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE", "createPortal",
        "flushSync", "preconnect", "prefetchDNS", "preinit", "preinitModule", "preload",
        "preloadModule", "requestFormReset", "unstable_batchedUpdates", "useFormState",
        "useFormStatus", "version",
    ],
    "react-dom/client": ["createRoot", "hydrateRoot", "version"],
    "@aiui/sdk": [
        "SDK_VERSION", "registerPage", "registerBlock", "registerSlot",
        "registerToolRenderer", "registerView", "getPage", "getBlock", "getSlot",
        "getToolRenderers", "subscribe", "useRegistryVersion", "Markdown",
        "SDK_FEATURES", "navigate", "notify", "fetchJson", "useManifest",
        "registerCommand", "onActivate", "getPageId", "usePageId", "useThemeMode",
        "dismiss", "registerSettingsSection", "registerNavGroup", "registerThemePreset",
        "registerLayout", "getLayouts", "useLayout", "setLayout", "provideLayoutData",
        "useLayoutData", "notifications", "useNotifications", "pageHref", "pageLinkProps",
        "useLiveData", "getWsTicket", "openWebSocket", "BlockTree",
        "useWebSocket", "setThemeMode", "toggleThemeMode", "useRemoteControl",
    ],
}

_JS_IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*$")
_JS_RESERVED = frozenset(
    "break case catch class const continue debugger default delete do else enum export "
    "extends false finally for function if import in instanceof new null return super "
    "switch this throw true try typeof var void while with yield let static implements "
    "interface package private protected public await arguments eval".split()
)

# Built-in pages the app shell renders natively in React (kind="native" in
# praisonaiui.builtin.catalog). Filled by create_app() from the enabled
# built-in records; every other built-in page is hosted through
# LegacyViewHost (kind="legacy") until it is ported.
_NATIVE_PAGES: set[str] = set()

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _shell_version() -> str:
    """The running package version (the source tree's, not stale dist metadata)."""
    from praisonaiui.__version__ import __version__

    return __version__


def _auth_enforced() -> bool:
    """True when the server requires auth (require_auth / token opt-in / AUTH_ENFORCE)."""
    if _auth_required_by_app:
        return True
    return os.environ.get("AUTH_ENFORCE", "").lower() in ("true", "1", "yes")


def _is_loopback_host(host: Any) -> bool:
    if not host:
        return False
    host = str(host).strip("[]").lower()
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        import ipaddress

        ip = ipaddress.ip_address(host)
        mapped = getattr(ip, "ipv4_mapped", None)
        return bool(ip.is_loopback or (mapped is not None and mapped.is_loopback))
    except ValueError:
        return False


def _is_loopback_scope(scope: Optional[dict]) -> bool:
    """True when this connection came from and arrived at a loopback address,
    with no proxy forwarding headers (a reverse proxy on localhost would
    otherwise make every remote viewer look local)."""
    if not scope:
        return False
    for key, _value in scope.get("headers") or []:
        if key.lower() in (b"x-forwarded-for", b"forwarded", b"x-real-ip"):
            return False
    client = scope.get("client")
    if not client or not _is_loopback_host(client[0]):
        return False
    server = scope.get("server")
    if server and not _is_loopback_host(server[0]):
        return False
    return True


def _plugin_js_restricted(scope: Optional[dict]) -> bool:
    """Whether entry-point plugin browser surfaces are default-deny for this request.

    Restricted when auth is enforced or the request is not purely loopback.
    Then only plugins named in ``extensions.enabled`` (and in-process
    ``register_plugin`` objects) contribute pages, blocks, tool renderers and
    ``/_plugins/<name>/`` files.
    """
    return _auth_enforced() or not _is_loopback_scope(scope)


def _cached_json_file(path: Path) -> Optional[Any]:
    """Parse a JSON file, cached by (path, mtime). None when missing/invalid."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    key = str(path)
    hit = _shell_cache.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    _shell_cache[key] = (mtime, data)
    return data


def _shell_externals() -> dict[str, list[str]]:
    """Named exports per bare specifier, from the build's aiui-externals.json.

    The file is written at build time from Object.keys() of the bundled React
    (scripts/gen-externals.mjs), so the shims always match the React the
    shell actually ships. Falls back to :data:`_FALLBACK_EXTERNALS`.
    """
    data = _cached_json_file(_frontend_templates_dir() / "aiui-externals.json")
    modules = data.get("modules") if isinstance(data, dict) else None
    out: dict[str, list[str]] = {}
    for spec in _SHELL_EXTERNALS:
        names = modules.get(spec) if isinstance(modules, dict) else None
        if not isinstance(names, list) or not names:
            names = _FALLBACK_EXTERNALS[spec]
        out[spec] = [
            n for n in names
            if isinstance(n, str) and _JS_IDENT_RE.match(n) and n not in _JS_RESERVED
        ]
    return out


def _shell_external_js(spec: str) -> str:
    names = ", ".join(_shell_externals()[spec])
    key = json.dumps(spec)
    return (
        "const s = window.__AIUI_SDK__;\n"
        f"const m = s && s.modules && s.modules[{key}];\n"
        f"if (!m) throw new Error('aiui shell not booted: ' + {key});\n"
        "export default m;\n"
        f"export const {{ {names} }} = m;\n"
    )


async def _serve_shell_external(request: Request) -> Response:
    """ESM shim: ``export default`` + named re-exports from window.__AIUI_SDK__."""
    slug = request.path_params["name"].removesuffix(".js")
    spec = next((k for k, v in _SHELL_EXTERNALS.items() if v == slug), None)
    if spec is None:
        return Response(status_code=404)
    # The import map adds ?v=<build>, so a versioned URL never changes.
    cache = (
        "public, max-age=31536000, immutable" if request.query_params.get("v") else "no-cache"
    )
    return Response(
        _shell_external_js(spec),
        media_type="text/javascript",
        headers={"Cache-Control": cache},
    )


def _json_for_html(value: Any) -> str:
    """JSON safe to inline in <script>; see :func:`praisonaiui.utils.json_for_html`."""
    return json_for_html(value)


def _resolved_dashboard_config() -> Optional[dict[str, Any]]:
    """set_dashboard() > YAML ``dashboard:`` section (same rule as /ui-config.json)."""
    if _dashboard_config:
        return _dashboard_config
    try:
        from praisonaiui.config_store import get_config_store

        cs = get_config_store()
        section = cs.get_section("dashboard") if cs else None
        if section and isinstance(section, dict):
            return {
                "sidebar": section.get("sidebar", True),
                "pageHeader": section.get("pageHeader", section.get("page_header", True)),
                "modules": section.get("modules") or [],
                "pluginDirs": section.get("pluginDirs") or section.get("plugin_dirs") or [],
                **({"groups": section["groups"]} if isinstance(section.get("groups"), dict) else {}),
            }
    except Exception:
        pass
    return None


def _page_records(
    restricted: bool,
    extra_dirs: list,
    *,
    log_shadows: bool = False,
    dashboard: bool = False,
) -> list:
    """Every page, one record per id: page table (app ``register_page`` and
    built-ins), then plugin pages, then dashboard-plugin folders.

    ``dashboard=True`` merges only the pages the legacy dashboard can render
    (``api_row``), so a plugin page it cannot show (a React module) does not
    hide a folder page with the same id from ``GET /api/pages``.
    """
    from praisonaiui.builtin import page_sources as ps
    from praisonaiui.dashboard_plugins import discover_dashboard_plugins
    from praisonaiui.plugin_registry import get_plugin_registry

    reg = get_plugin_registry()
    # Shell-only presentation of the built-in pages (nav icon, layout); the
    # page table (/api/pages, the legacy dashboard) never carries it.
    spec_by_id = {s.id: s for s in reg.pages(origin="builtin")}
    table = [
        ps.table_page(
            p,
            custom=p["id"] in _custom_page_ids,
            has_handler=f"page:{p['id']}" in _callbacks,
            native=p["id"] in _NATIVE_PAGES,
            has_action=p["id"] in _page_actions,
            builtin_spec=spec_by_id.get(p["id"]),
            badge=_resolve_page_badge(p["id"]),
        )
        for p in _pages.values()
    ]
    shell = ps.shell_pages(reg, _effective_style, restricted=restricted)  # ADR 0003
    if _enabled_pages is not None:  # set_pages() lists the layout pages too
        shell = [r for r in shell if r.id in _enabled_pages]
    plugins = [*shell, *(ps.plugin_page(s) for s in reg.pages(restricted=restricted))]
    folders = ps.folder_pages(
        discover_dashboard_plugins(extra_dirs, _dashboard_plugin_allowlist())
    )
    records = [*table, *plugins, *folders]
    if dashboard:
        records = [r for r in records if r.api_row is not None]
    return ps.merge_pages(records, log_shadows=log_shadows)


def _builtin_manifest_state(
    reg: Any, scope: Optional[dict[str, Any]]
) -> Optional[dict[str, list[str]]]:
    """Return disabled built-ins and (for shell-only hosts) built-ins with unmounted routes."""
    records = reg.builtin_records()
    disabled = sorted(rec.name for rec in records if rec.status != "ok")

    unmounted: list[str] = []
    if scope:
        app = scope.get("app")
        state = getattr(app, "state", None)
        if getattr(state, "aiui_shell_only", False):
            mounted_paths: frozenset[str] = getattr(state, "aiui_mounted_paths", frozenset())
            for rec in records:
                if rec.status != "ok":
                    continue
                if not getattr(rec.plugin, "feature_refs", ()):
                    continue
                short = rec.name.removeprefix("builtin.")
                prefix = f"/api/{short}"
                if not any(p == prefix or p.startswith(f"{prefix}/") for p in mounted_paths):
                    unmounted.append(rec.name)
            unmounted.sort()

    out: dict[str, list[str]] = {}
    if disabled:
        out["disabled"] = disabled
    if unmounted:
        out["unmounted"] = unmounted
    return out or None


def _build_shell_manifest(
    *,
    restricted: bool = True,
    include_errors: bool = True,
    scope: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Everything the React shell needs to draw nav and lazy-load page modules.

    Mirrors ``ShellManifest`` in src/frontend/src/sdk/manifest.ts.
    Precedence on id collision: app (register_page) > builtin > entry-point
    plugin > dashboard-plugin folder. A shadowed page logs a warning.
    """
    from praisonaiui.builtin.catalog import NAV_GROUPS
    from praisonaiui.layouts import layouts_manifest
    from praisonaiui.plugin_registry import SDK_API_VERSION, get_plugin_registry

    reg = get_plugin_registry()
    dash = _resolved_dashboard_config() or {}
    extra_dirs = dash.get("pluginDirs") or dash.get("plugin_dirs") or []
    records = _page_records(restricted, extra_dirs, log_shadows=True)
    pages = [r.shell_row for r in records]
    groups: dict[str, Any] = {**NAV_GROUPS, **(dash.get("groups") or {})}
    # Groups every layout's sidebar lists like a plugin's declared group:
    # the app's own pages, or every group under set_pages("all").
    shown = sorted(
        {str(p.get("group") or "Other") for p in pages if _all_pages_listed or p.get("source") == "app"}
    )
    if shown:
        groups["shown"] = shown
    site_section = _get_site_section()
    builtins_state = _builtin_manifest_state(reg, scope)
    manifest_out: dict[str, Any] = {
        "sdk": SDK_API_VERSION,
        "version": _shell_version(),
        "style": _effective_style,
        # Same title/logo resolution as the host HTML and /ui-config.json.
        "site": {
            "title": site_section.get("title", _branding["title"]),
            "logo": site_section.get("logo", _branding["logo"]),
            # The chat hides thumbs up/down up front instead of finding out
            # from the first 403 of POST /api/chat/feedback.
            "feedbackEnabled": _feedback_enabled,
            **_shell_site_theme(),
        },
        "layout": {
            "sidebar": dash.get("sidebar", True),
            "pageHeader": dash.get("pageHeader", dash.get("page_header", True)),
            "groups": groups,
        },
        "pages": pages,
        "blocks": [b.to_dict() for b in reg.blocks(restricted=restricted)],
        "toolRenderers": [t.to_dict() for t in reg.tool_renderers(restricted=restricted)],
        "plugins": reg.records_for_manifest(restricted=restricted, include_errors=include_errors),
        "layouts": layouts_manifest(reg, _effective_style, restricted=restricted),  # ADR 0003
        "legacy": {
            "customJs": "/custom.js" if _custom_js is not None else None,
            "viewsBase": "/plugins/views/",
        },
    }
    if builtins_state:
        manifest_out["builtins"] = builtins_state
    return manifest_out


def _shell_site_theme() -> dict[str, Any]:
    """``{"theme": {preset, mode, radius}}`` from set_theme() / the ThemeManager.

    The shell uses ``mode`` as its default colour mode when the viewer has no
    stored preference (the legacy dashboard defaults to dark the same way).
    """
    try:
        from praisonaiui.features.theme import get_theme_manager

        mgr = get_theme_manager()
        return {
            "theme": {
                "preset": mgr.get_theme(),
                "mode": mgr.get_mode(),
                "radius": mgr.get_radius(),
            }
        }
    except Exception:  # noqa: BLE001 - the manifest must always build
        return {}


def _shell_importmap(cache_bust: int, manifest: Optional[dict[str, Any]]) -> str:
    imports = {
        spec: f"/_aiui/externals/{slug}.js?v={cache_bust}"
        for spec, slug in _SHELL_EXTERNALS.items()
    }
    importmap: dict[str, Any] = {"imports": imports}
    integrity: dict[str, str] = {}
    if manifest:
        layouts = (manifest.get("layouts") or {}).get("available") or []
        for item in [*manifest.get("pages", []), *manifest.get("blocks", []),
                     *manifest.get("toolRenderers", []), *layouts]:
            mod, sri = item.get("module"), item.get("integrity")
            if mod and sri and str(mod).startswith("/_plugins/"):
                integrity[mod] = sri
    if integrity:
        # Browsers that support import-map integrity enforce SRI on these.
        importmap["integrity"] = integrity
    return f'<script type="importmap">{_json_for_html(importmap)}</script>'


def _shell_head(cache_bust: int, request: Optional[Request]) -> str:
    """Import map, build id and inline boot manifest for style ``app``.

    With auth enforced, '/' is served to unauthenticated visitors, so only
    ``{sdk, version, style}`` is inlined and the shell fetches the full
    manifest from the (auth-gated) /api/shell/manifest. Plugin error strings
    are never inlined.
    """
    from praisonaiui.plugin_registry import SDK_API_VERSION

    scope = request.scope if request is not None else None
    manifest: Optional[dict[str, Any]] = None
    if _auth_enforced():
        boot: dict[str, Any] = {
            "sdk": SDK_API_VERSION,
            "version": _shell_version(),
            "style": _effective_style,
        }
    else:
        try:
            manifest = _build_shell_manifest(
                restricted=_plugin_js_restricted(scope),
                include_errors=False,
                scope=scope,
            )
            boot = manifest
        except Exception as exc:  # noqa: BLE001 - never break the page
            logging.getLogger(__name__).warning("shell manifest failed: %s", exc)
            boot = {"sdk": SDK_API_VERSION, "version": _shell_version(), "style": _effective_style}
    return (
        f"{_shell_importmap(cache_bust, manifest)}"
        f"<script>window.__AIUI_BUILD__={_json_for_html(str(cache_bust))}</script>"
        f'<script id="aiui-boot" type="application/json">{_json_for_html(boot)}</script>'
    )


def _sync_yaml_theme_for_shell(config: Optional[dict]) -> None:
    """Style ``app``: apply YAML ``site.theme`` to the ThemeManager at startup.

    The shell's server theme tag, its manifest and the legacy views it hosts
    all read the ThemeManager (``/api/theme``), so the YAML theme has to land
    there. ``set_theme()`` still wins (it already synced the manager), and
    runtime changes through ``/api/theme`` win after startup. The legacy
    ``dashboard`` style never calls this, so its output is unchanged.

    ``accent`` and ``density`` (optional ``site.theme`` keys) have no
    ThemeManager equivalent; they are kept for :func:`_shell_theme_tag`.
    """
    _shell_theme_extra.clear()
    section: Any = None
    site = config.get("site") if isinstance(config, dict) else None
    if isinstance(site, dict):
        section = site.get("theme")
    if not isinstance(section, dict):
        section = (_get_site_section() or {}).get("theme")
    if not isinstance(section, dict) or _theme is not None:
        return
    for key in ("accent", "density"):
        value = section.get(key)
        if isinstance(value, str) and value.strip():
            _shell_theme_extra[key] = value.strip()
    try:
        from praisonaiui.features.theme import get_theme_manager

        mgr = get_theme_manager()
        preset = section.get("preset")
        if isinstance(preset, str) and preset in mgr.list_themes():
            mgr.set_theme(preset)
        dark = section.get("darkMode", section.get("dark_mode"))
        if isinstance(dark, bool):
            mgr.set_mode("dark" if dark else "light")
        radius = section.get("radius")
        if isinstance(radius, str):
            mgr.set_radius(radius)
    except Exception as exc:  # noqa: BLE001 - theming must never break startup
        logging.getLogger(__name__).debug("YAML theme sync skipped: %s", exc)


def _shell_theme_tag() -> str:
    """Seed theme for style ``app`` (no !important: runtime themes still win).

    Only seeds and the ``--db-accent-rgb`` triple are emitted, never the
    ``--db-accent`` / ``--db-accent-glow`` / ``--db-radius`` overrides the
    dashboard style forces with !important: under the shell those come from
    the token bridge, and user CSS must be able to override them.
    """
    try:
        from praisonaiui.features.theme import PRESET_COLORS, get_theme_manager
        from praisonaiui.themes import get_pro_seed_css, get_radius_value, get_seed_theme_css

        mgr = get_theme_manager()
        preset = mgr.get_theme()
        # ThemeManager's accent: the preset's own accent (get_seed_theme_css
        # treats it as the preset itself) or a register_theme() custom accent.
        accent: Optional[str] = (
            _brand_color
            or _shell_theme_extra.get("accent")
            or mgr.get_vars(preset).get("--db-accent")
        )
        css = get_seed_theme_css(
            # A register_theme() name is not a seed preset: its accent carries it.
            preset=preset if preset in PRESET_COLORS else None,
            radius=get_radius_value(mgr.get_radius()),
            accent=accent,
            density=_shell_theme_extra.get("density"),
        )
        # Pro accent seeds (layouts, styles/pro.css); "" for the Pro default.
        pro = get_pro_seed_css(preset, accent).replace("</", "<\\/")
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug("seed theme css unavailable: %s", exc)
        return ""
    pro_tag = f'<style id="aiui-server-pro-theme">{pro}</style>' if pro else ""
    if not css:
        return pro_tag
    css = css.replace("</", "<\\/")  # never close the <style> early
    return f'<style id="aiui-server-theme">{css}</style>{pro_tag}'


async def api_shell_manifest(request: Request) -> JSONResponse:
    return gzip_body(
        request.scope,
        JSONResponse(
            _build_shell_manifest(
                restricted=_plugin_js_restricted(request.scope),
                scope=request.scope,
            )
        ),
    )


async def api_plugins_list(request: Request) -> JSONResponse:
    from praisonaiui.plugin_registry import get_plugin_registry

    reg = get_plugin_registry()
    restricted = _plugin_js_restricted(request.scope)
    plugins: list[dict[str, Any]] = []
    # ``?origin=builtin`` or ``?origin=all`` also lists the first-party
    # plugins. The default stays third-party only.
    origin = request.query_params.get("origin", "")
    if origin in ("builtin", "all"):
        plugins.extend(rec.to_dict() for rec in reg.builtin_records())
    if origin != "builtin":
        plugins.extend(reg.records_for_manifest(restricted=restricted))
    return JSONResponse({"plugins": plugins})


_HASHED_ASSET_RE = re.compile(r"-([A-Za-z0-9_-]{8})\.[A-Za-z0-9]+$")
_NO_CACHE_ASSETS = frozenset({"index.js", "index.css"})


def _hashed_asset_names(frontend_dir: Path) -> Optional[set[str]]:
    """Basenames of the content-hashed files listed in aiui-manifest.json
    (None when the build has no Vite manifest, i.e. an unhashed bundle)."""
    data = _cached_json_file(frontend_dir / "aiui-manifest.json")
    if not isinstance(data, dict):
        return None
    names: set[str] = set()
    for chunk in data.values():
        if not isinstance(chunk, dict):
            continue
        for f in [chunk.get("file"), *(chunk.get("css") or []), *(chunk.get("assets") or [])]:
            if isinstance(f, str):
                names.add(f.rsplit("/", 1)[-1])
    return names - _NO_CACHE_ASSETS


class _AssetStaticFiles(CachedGzipStaticFiles):
    """/assets with cache headers that survive upgrades.

    - Content-hashed chunks (``name-[hash].ext`` from the Vite build) never
      change: ``public, max-age=31536000, immutable``.
    - ``index.js`` / ``index.css`` keep fixed names (loaded with ``?v=``) and
      anything not known to be hashed: ``no-cache`` (revalidate via ETag).
    - Gzip bytes come from a cache, compressed once off the event loop.
    """

    def __init__(self, *args: Any, frontend_dir: Path, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._frontend_dir = frontend_dir

    def cache_control_for(self, name: str) -> str:
        if name in _NO_CACHE_ASSETS:
            return "no-cache"
        hashed = _hashed_asset_names(self._frontend_dir)
        if hashed is None:
            return "no-cache"
        if name in hashed:
            return "public, max-age=31536000, immutable"
        # Hashed files the Vite manifest does not list (fonts/images pulled in
        # by CSS url()). An all-lowercase suffix ("mermaid-renderer.js") is a
        # word rather than a hash: fail safe to revalidation.
        m = _HASHED_ASSET_RE.search(name)
        if m and not (m.group(1).isalpha() and m.group(1).islower()):
            return "public, max-age=31536000, immutable"
        return "no-cache"

    def file_response(self, full_path, stat_result, scope, status_code: int = 200) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = self.cache_control_for(os.path.basename(str(full_path)))
        return response


def set_datastore(store: BaseDataStore) -> None:
    """Set the datastore implementation (call before server starts)."""
    global _datastore
    _datastore = store


def get_datastore() -> BaseDataStore:
    """Get the current datastore instance."""
    return _datastore


def set_provider(provider: BaseProvider) -> None:
    """Set the AI provider (call before server starts).

    Any class implementing ``BaseProvider`` can be plugged in.
    Default: ``PraisonAIProvider`` (uses the @aiui.reply callback system).
    """
    global _provider
    _provider = provider


def get_provider() -> BaseProvider:
    """Get the current AI provider, lazy-initialising the default."""
    global _provider
    if _provider is None:
        from praisonaiui.providers import PraisonAIProvider

        _provider = PraisonAIProvider()
    return _provider


def register_callback(event: str, func: Callable) -> None:
    """Register a callback for an event."""
    _callbacks[event] = func


def register_agent(name: str, agent: Any) -> None:
    """Register an agent."""
    _agents[name] = {
        "name": name,
        "agent": agent,
        "created_at": datetime.utcnow().isoformat(),
    }


def _resolve_page_badge(page_id: str) -> Optional[str]:
    """Evaluate a page's static or dynamic sidebar badge, safely."""
    raw = _page_badges.get(page_id)
    if raw is None:
        return None
    if callable(raw):
        try:
            raw = raw()
        except Exception:
            return None
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    return text or None


def register_page(
    id: str,
    *,
    title: str,
    icon: str = "📄",
    group: str = "Custom",
    description: str = "",
    api_endpoint: Optional[str] = None,
    handler: Optional[Callable] = None,
    order: int = 100,
    refresh_every: Optional[float] = None,
    badge: Any = None,
) -> None:
    """Register a dashboard page.

    Built-in pages and user-defined pages use the same protocol.
    Users can override built-in pages by registering with the same id.

    Args:
        id: Unique page identifier (e.g. 'metrics')
        title: Display title in sidebar
        icon: Sidebar icon: a lucide icon name (``"users"``), an emoji or an
            image URL (``https://...`` or a root path ``/...``).
        group: Tab group name (e.g. 'Control', 'Settings', 'Custom')
        description: Brief subtitle shown in header
        api_endpoint: API path for page data (default: /api/pages/{id}/data)
        handler: Optional function returning page data as a dict; it may take
            ``params`` (the query string, see ``page_params``)
        order: Sort order within group (lower = first, default 100)
        refresh_every: Re-fetch the page every N seconds while it is visible
        badge: Optional short text/count (or zero-arg callable) shown beside
            the page title in the sidebar
    """
    page_params.set_refresh_every(id, refresh_every)  # validates before registering
    endpoint = api_endpoint or f"/api/pages/{id}/data"
    _pages[id] = {
        "id": id,
        "title": title,
        "icon": icon,
        "group": group,
        "description": description,
        "api_endpoint": endpoint,
        "order": order,
    }
    if badge is None:
        _page_badges.pop(id, None)
    else:
        _page_badges[id] = badge
    _custom_page_ids.add(id)
    if handler:
        register_callback(f"page:{id}", handler)


def register_page_action(page_id: str):
    """Decorator to register a form action handler for a page.

    The decorated async function receives the form data dict and should
    return a dict that will be JSON-serialized back to the client.

    Example::

        @aiui.register_page_action("settings")
        async def handle_settings(data):
            save_settings(data)
            return {"status": "saved"}
    """

    def decorator(fn: Callable) -> Callable:
        _page_actions[page_id] = fn
        return fn

    return decorator


_DEEP_HEALTH_CACHE: Dict[str, Any] = {}
_DEEP_HEALTH_CACHE_TIME: float = 0.0
_DEEP_HEALTH_TTL: float = 5.0


async def health(request: Request) -> JSONResponse:
    """Health check endpoint - deep health with feature checks.

    The provider check and every feature check run concurrently under a single
    overall deadline so neither the provider nor a slow feature can serialise
    the response. A short-TTL cache absorbs repeated probes. Pass ?deep=false
    for an immediate liveness response. Use /health/live for the fastest
    liveness probe or /health/ready for the readiness probe.
    """
    import asyncio
    import time

    if request.query_params.get("deep", "true").lower() == "false":
        return await health_live(request)

    global _DEEP_HEALTH_CACHE, _DEEP_HEALTH_CACHE_TIME

    now = time.monotonic()
    if _DEEP_HEALTH_CACHE and (now - _DEEP_HEALTH_CACHE_TIME) < _DEEP_HEALTH_TTL:
        cached = dict(_DEEP_HEALTH_CACHE)
        cached["timestamp"] = datetime.utcnow().isoformat()
        cached["cached"] = True
        return JSONResponse(cached)

    provider = get_provider()
    provider_info = {"name": type(provider).__name__}

    async def _safe_provider() -> Dict[str, Any]:
        try:
            return await asyncio.wait_for(provider.health(), timeout=0.5)
        except Exception:
            return {}

    sdk_gaps: list = []
    integrated_flag: Optional[bool] = None

    async def _safe_health(name: str, feat) -> tuple[str, Dict[str, Any]]:
        try:
            result = await asyncio.wait_for(feat.health(), timeout=0.5)
            return (name, result)
        except asyncio.TimeoutError:
            return (name, {"healthy": False, "detail": "timeout"})
        except Exception as e:
            return (name, {"healthy": False, "detail": str(e)})

    try:
        from praisonaiui.backends import is_integrated_mode
        from praisonaiui.features import get_features

        integrated_flag = is_integrated_mode()
        features = get_features()
        feature_tasks = [_safe_health(name, feat) for name, feat in features.items()]

        provider_result, *feature_results = await asyncio.gather(
            _safe_provider(), *feature_tasks
        )
        provider_info.update(provider_result)

        for name, fh in feature_results:
            if fh.get("sdk_gap"):
                sdk_gaps.append(
                    {
                        "feature": name,
                        "message": fh.get("sdk_gap_message", "SDK gap"),
                    }
                )
    except Exception:
        try:
            provider_info.update(await _safe_provider())
        except Exception:
            pass

    payload: Dict[str, Any] = {
        "status": "ok",
        "timestamp": datetime.utcnow().isoformat(),
        "provider": provider_info,
    }
    if sdk_gaps:
        payload["sdk_gaps"] = sdk_gaps
    if integrated_flag is not None:
        payload["integrated"] = integrated_flag

    _DEEP_HEALTH_CACHE = payload
    _DEEP_HEALTH_CACHE_TIME = time.monotonic()
    return JSONResponse(payload)


async def health_live(request: Request) -> JSONResponse:
    """Fast liveness check - confirms server is running.

    Returns immediately with minimal checks. Use for load balancer health probes.
    Target: <500ms response time.
    """
    return JSONResponse({
        "status": "ok",
        "timestamp": datetime.utcnow().isoformat(),
    })


async def health_ready(request: Request) -> JSONResponse:
    """Readiness check with parallel feature health checks.

    Performs health checks on all features in parallel with timeout.
    Use ?deep=false for basic readiness without feature checks.
    """
    import asyncio

    # Check for deep query parameter
    deep = request.query_params.get("deep", "true").lower() != "false"

    provider = get_provider()
    provider_info = {"name": type(provider).__name__}

    async def _safe_provider() -> Dict[str, Any]:
        # Bounded like feature checks so a slow provider cannot hang readiness
        # (or the cold /api/health dashboard request that delegates here).
        try:
            result = await asyncio.wait_for(provider.health(), timeout=0.5)
        except Exception:
            return {}
        return result if isinstance(result, dict) else {}

    # Start the provider check now so it runs concurrently with feature checks.
    provider_task = asyncio.ensure_future(_safe_provider())

    features_health = {}
    sdk_gaps: list = []
    integrated_flag: Optional[bool] = None

    if deep:
        try:
            from praisonaiui.backends import is_integrated_mode
            from praisonaiui.features import get_features

            integrated_flag = is_integrated_mode()

            async def _safe_health(name: str, feat) -> tuple[str, Dict[str, Any]]:
                """Wrapper to safely call feature health with timeout."""
                try:
                    result = await asyncio.wait_for(feat.health(), timeout=0.5)
                    return (name, result)
                except asyncio.TimeoutError:
                    return (name, {"healthy": False, "detail": "timeout"})
                except Exception as e:
                    return (name, {"healthy": False, "detail": str(e)})

            # Run all feature health checks in parallel
            features = get_features()
            health_tasks = [_safe_health(name, feat) for name, feat in features.items()]
            results = await asyncio.gather(*health_tasks)

            # Process results
            for name, health_data in results:
                features_health[name] = health_data
                if health_data.get("sdk_gap"):
                    sdk_gaps.append({
                        "feature": name,
                        "message": health_data.get("sdk_gap_message", "SDK gap"),
                    })
        except Exception:
            pass

    provider_info.update(await provider_task)

    payload: Dict[str, Any] = {
        "status": "ok",
        "timestamp": datetime.utcnow().isoformat(),
        "provider": provider_info,
    }

    if deep and features_health:
        payload["features"] = features_health

    if sdk_gaps:
        payload["sdk_gaps"] = sdk_gaps

    if integrated_flag is not None:
        payload["integrated"] = integrated_flag

    return JSONResponse(payload)


# Health cache for dashboard polling
_health_cache: Dict[str, Any] = {}
_health_cache_time: float = 0


async def health_cached(request: Request) -> JSONResponse:
    """Cached health endpoint for dashboard - 30 second TTL.

    Returns cached deep health status to avoid repeated expensive checks.
    """
    import json
    import time

    global _health_cache, _health_cache_time

    current_time = time.time()
    if _health_cache and (current_time - _health_cache_time) < 30:
        return JSONResponse(_health_cache)

    # Refresh cache by calling health_ready
    response = await health_ready(request)
    # Extract JSON content from response
    _health_cache = json.loads(response.body.decode())
    _health_cache_time = current_time

    return JSONResponse(_health_cache)


async def list_agents(request: Request) -> Response:
    """List all registered agents (merges registry + provider).

    Returns the enriched third-party-chat-frontend-compatible schema
    (``agent_id``, ``name``, ``description``, ``model``, ``storage``,
    Issue #48) while keeping the legacy ``created_at`` field for
    backward compatibility. A browser navigation to ``/agents`` never gets
    here: it opens the Agents page (``_is_page_navigation``).
    """
    agents = [
        {
            "agent_id": name,
            "name": info["name"],
            "description": info.get("description", ""),
            "storage": bool(info.get("storage", False)),
            "created_at": info["created_at"],
        }
        for name, info in _agents.items()
    ]
    # Also ask the provider for agents
    try:
        provider = get_provider()
        provider_agents = await provider.list_agents()
        existing_names = {a["name"] for a in agents}
        for pa in provider_agents:
            if pa.get("name") not in existing_names:
                # Ensure every entry carries an agent_id for client routing.
                if "agent_id" not in pa:
                    pa = {**pa, "agent_id": pa.get("name", "")}
                agents.append(pa)
    except Exception:
        pass
    return JSONResponse({"agents": agents})


async def list_teams(request: Request) -> JSONResponse:
    """List all multi-agent teams (Issue #48).

    Delegates to ``provider.list_teams()``; default providers return ``[]``
    so single-agent backends transparently return an empty list.
    """
    teams: list[dict[str, Any]] = []
    try:
        provider = get_provider()
        provider_teams = await provider.list_teams()
        for pt in provider_teams:
            if "team_id" not in pt:
                pt = {**pt, "team_id": pt.get("name", "")}
            teams.append(pt)
    except Exception:
        pass
    return JSONResponse({"teams": teams})


async def run_team_by_id(request: Request) -> StreamingResponse:
    """Run a specific team by ID with SSE streaming (Issue #48).

    Mirrors ``run_agent_by_id``; ``BaseProvider.run_team`` falls back to
    ``run()`` when the provider doesn't override it, so single-agent
    backends still work when a client addresses them as a team.
    """
    team_id = request.path_params["team_id"]
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    body["team"] = team_id
    # Team run is modelled as an agent run with agent_name=team_id so the
    # SSE plumbing (session persistence, event forwarding) is identical.
    body.setdefault("agent", team_id)
    request._body = body
    return await run_agent(request, body)


async def delete_team_session(request: Request) -> JSONResponse:
    """Delete a session scoped to a team (Issue #48).

    Provider-agnostic — delegates to the same session-delete path as the
    per-agent API.
    """
    return await delete_session(request)


async def list_sessions(request: Request) -> Response:
    """List sessions, newest first; ``?limit=&offset=`` pages (a browser
    navigation opens the Sessions page instead)."""
    from praisonaiui.datastore import list_sessions_page, page_params

    sessions, total = await list_sessions_page(_datastore, *page_params(request.query_params))
    return JSONResponse({"sessions": sessions, "total": total})


async def get_session(request: Request) -> JSONResponse:
    """Get a specific session."""
    session_id = request.path_params["session_id"]
    session = await _datastore.get_session(session_id)
    if session is None:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    return JSONResponse(session)


async def get_session_runs(request: Request) -> JSONResponse:
    """Get runs (message history) for a session."""
    session_id = request.path_params["session_id"]
    session = await _datastore.get_session(session_id)
    if session is None:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    messages = await _datastore.get_messages(session_id)
    return JSONResponse({"runs": messages})


async def delete_session(request: Request) -> JSONResponse:
    """Delete a session."""
    session_id = request.path_params["session_id"]
    deleted = await _datastore.delete_session(session_id)
    if not deleted:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    from praisonaiui.features.artifacts import forget_session_artifacts

    forget_session_artifacts(session_id)
    return JSONResponse({"status": "deleted"})


async def create_session(request: Request) -> JSONResponse:
    """Create a new session."""
    session = await _datastore.create_session()
    return JSONResponse({"session_id": session["id"]})


async def patch_session(request: Request) -> JSONResponse:
    """Update session metadata (rename, tag)."""
    session_id = request.path_params["session_id"]
    session = await _datastore.get_session(session_id)
    if session is None:
        return JSONResponse({"error": "Session not found"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)
    title = body.get("title") if isinstance(body, dict) else None
    if title is not None:
        if not isinstance(title, str) or not title.strip():
            return JSONResponse({"error": "title must be a non-empty string"}, status_code=400)
        await _datastore.update_session(session_id, title=title.strip()[:200])
    return JSONResponse({"status": "updated", "session_id": session_id})


# ---------------------------------------------------------------------------
# Dashboard API endpoints
# ---------------------------------------------------------------------------


async def api_feedback(request: Request) -> JSONResponse:
    """Record user feedback for a message."""
    if not _feedback_enabled:
        return JSONResponse({"error": "Feedback is disabled"}, status_code=403)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    # Validate required fields
    session_id = body.get("session_id")
    message_id = body.get("message_id")
    value = body.get("value")
    comment = body.get("comment")

    if not session_id or not message_id or value is None:
        return JSONResponse(
            {"error": "Missing required fields: session_id, message_id, value"}, status_code=400
        )

    # Validate value range
    if value not in [-1, 0, 1]:
        return JSONResponse({"error": "value must be -1, 0, or 1"}, status_code=400)

    # Note: Session validation disabled for backwards compatibility
    # In production, you may want to validate that sessions exist:
    # try:
    #     session = await _datastore.get_session(session_id)
    #     if session is None:
    #         return JSONResponse({"error": "Session not found"}, status_code=404)
    # except Exception:
    #     pass

    # Record feedback
    await _datastore.record_feedback(session_id, message_id, value, comment)

    # Fire callback hook
    feedback_cb = _callbacks.get("on:feedback")
    if feedback_cb:
        try:
            await feedback_cb(
                {
                    "session_id": session_id,
                    "message_id": message_id,
                    "value": value,
                    "comment": comment,
                }
            )
        except Exception:
            pass  # Don't fail the API if callback fails

    return JSONResponse({"status": "recorded"})


async def api_feedback_list(request: Request) -> JSONResponse:
    """List feedback with summary statistics."""
    if not _feedback_enabled:
        return JSONResponse({"error": "Feedback is disabled"}, status_code=403)

    # Get optional session filter
    session_id = request.query_params.get("session_id")

    # List all feedback
    feedback_list = await _datastore.list_feedback(session_id)

    # Calculate summary statistics and group by session in a single pass
    total = len(feedback_list)
    positive = 0
    negative = 0
    neutral = 0
    by_session = {}

    for feedback in feedback_list:
        sid = feedback.get("session_id", "unknown")
        if sid not in by_session:
            by_session[sid] = {"positive": 0, "negative": 0, "neutral": 0, "total": 0}

        value = feedback.get("value", 0)
        if value > 0:
            positive += 1
            by_session[sid]["positive"] += 1
        elif value < 0:
            negative += 1
            by_session[sid]["negative"] += 1
        else:
            neutral += 1
            by_session[sid]["neutral"] += 1
        by_session[sid]["total"] += 1

    return JSONResponse(
        {
            "feedback": feedback_list,
            "summary": {
                "total": total,
                "positive": positive,
                "negative": negative,
                "neutral": neutral,
                "by_session": by_session,
            },
        }
    )


async def api_overview(request: Request) -> JSONResponse:
    """Dashboard overview — health, version, stats."""
    count = getattr(_datastore, "count_sessions", None)
    total_sessions = await count() if count else len(await _datastore.list_sessions())
    profiles_cb = _callbacks.get("profiles")
    profiles = []
    if profiles_cb:
        result = profiles_cb()
        if asyncio.iscoroutine(result):
            result = await result
        profiles = result if isinstance(result, list) else []
    provider = get_provider()
    provider_name = type(provider).__name__
    # Fetch provider health data for richer dashboard info
    try:
        provider_health = await provider.health()
    except Exception:
        provider_health = {"status": "unknown"}

    # Gather loaded features and channel status
    features = get_features()
    channels_info = {"total": 0, "running": 0}
    for feat in features.values():
        if feat.name == "channels":
            try:
                h = await feat.health()
                channels_info = {
                    "total": h.get("total_channels", 0),
                    "running": h.get("running_channels", 0),
                }
            except Exception:
                pass
            break

    try:
        from praisonaiui.features.usage import get_usage_aggregates

        usage_stats = get_usage_aggregates()
        total_requests = int(usage_stats.get("total_requests", 0))
    except Exception:  # usage feature unavailable: no requests counted
        total_requests = 0

    return JSONResponse(
        {
            "status": "ok",
            "runtimeType": "AIUI",
            "version": _get_version(),
            "uptime_seconds": round(time.time() - _server_start_time, 1),
            "python_version": sys.version,
            "provider": provider_name,
            "provider_health": provider_health,
            "features_loaded": len(features),
            "channels": channels_info,
            "stats": {
                "total_sessions": total_sessions,
                "active_tasks": len(_active_tasks),
                "registered_agents": len(_agents),
                "registered_profiles": len(profiles),
                "total_requests": total_requests,
            },
            "agents": list(_agents.keys()),
            "config": {
                "model": os.environ.get(
                    "PRAISONAI_MODEL", os.environ.get("DEFAULT_AI_MODEL", "gpt-4o-mini")
                ),
                "data_dir": str(_get_data_dir()),
            },
        }
    )


async def api_config_handler(request: Request) -> JSONResponse:
    """Read or write server config."""
    global _config_cache
    if request.method == "GET":
        config = _config_cache or {}
        if _config_path and _config_path.exists():
            config = load_config_from_yaml(_config_path) or {}
            _config_cache = config
        return JSONResponse(
            {
                "config": config,
                "config_path": str(_config_path) if _config_path else None,
            }
        )
    elif request.method == "PUT":
        if not _config_path:
            return JSONResponse({"error": "No config file path set"}, status_code=400)
        try:
            body = await request.json()
            config_data = body.get("config", body)
            import yaml

            with open(_config_path, "w", encoding="utf-8") as f:
                yaml.dump(config_data, f, default_flow_style=False, allow_unicode=True)
            _config_cache = config_data
            return JSONResponse({"status": "saved", "config_path": str(_config_path)})
        except Exception as e:
            return JSONResponse({"error": str(e)}, status_code=500)
    return JSONResponse({"error": "Method not allowed"}, status_code=405)


async def api_logs(request: Request) -> JSONResponse:
    """Return recent log entries (kept for imports: LogsFeature serves the route)."""
    from praisonaiui.features.logs import list_logs

    return await list_logs(request)


async def api_debug(request: Request) -> JSONResponse:
    """Debug info — versions, env, loaded modules."""
    import platform

    from praisonaiui.__version__ import __version__ as ui_version

    # The PyPI distribution is "aiui", so metadata lookup of "praisonaiui" fails;
    # report the module version, the same source as `aiui --version` / doctor.
    pkg_versions = {"praisonaiui": ui_version}
    for pkg in ["praisonaiagents", "openai", "starlette", "uvicorn"]:
        try:
            from importlib.metadata import version as pkg_version

            pkg_versions[pkg] = pkg_version(pkg)
        except Exception:
            pkg_versions[pkg] = "not installed"
    _logs = sys.modules.get("praisonaiui.features.logs")
    return JSONResponse(
        {
            "python": sys.version,
            "platform": platform.platform(),
            "packages": pkg_versions,
            "callbacks_registered": list(_callbacks.keys()),
            "agents_registered": list(_agents.keys()),
            "datastore_type": type(_datastore).__name__,
            "config_path": str(_config_path) if _config_path else None,
            "log_buffer_size": len(_logs.get_log_buffer()) if _logs is not None else 0,
        }
    )


async def api_provider(request: Request) -> JSONResponse:
    """Return provider info: name, health, supported features."""
    provider = get_provider()
    info = {
        "name": type(provider).__name__,
        "module": type(provider).__module__,
    }
    try:
        health_data = await provider.health()
        info.update(health_data)
    except Exception as exc:
        info["health_error"] = str(exc)
    try:
        agents = await provider.list_agents()
        info["agents"] = agents
    except Exception:
        info["agents"] = []
    return JSONResponse(info)


async def api_provider_health(request: Request) -> JSONResponse:
    """Return JSON health information for the active provider gateway."""
    provider = get_provider()
    try:
        health = await provider.health()
    except Exception as exc:
        health = {"status": "error", "detail": str(exc)}
    agents: list = []
    try:
        listed = await provider.list_agents()
        if isinstance(listed, list):
            agents = listed
    except Exception:
        agents = []
    status = health.get("status", "unknown")
    detail = health.get("detail") or (
        "ok" if status in ("ok", "healthy") else str(health)
    )
    body = {
        **health,
        "type": health.get("provider", type(provider).__name__),
        "status": status,
        "agents": len(agents),
        "detail": detail,
    }
    return JSONResponse(body)


async def api_action_click(request: Request) -> JSONResponse:
    """Handle action button clicks and dispatch to registered callbacks.

    POST /api/actions/{action_id}/click
    Body: {
        "payload": {...},       # Optional data from Action.payload
        "message_id": "...",    # ID of the message containing the action
        "session_id": "...",    # Current session ID
        "action_name": "..."    # Name of the action (for callback lookup)
    }
    """
    action_id = request.path_params["action_id"]

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON in request body"}, status_code=400)

    action_name = body.get("action_name")
    if not action_name:
        return JSONResponse({"error": "action_name is required"}, status_code=400)

    payload = body.get("payload")
    message_id = body.get("message_id")
    session_id = body.get("session_id")

    # Security: verify that the action belongs to the specified message and session
    if session_id and message_id:
        try:
            messages = await _datastore.get_messages(session_id)
            # Find the message and verify it has the requested action
            message_found = False
            action_found = False
            for msg in messages:
                if msg.get("id") == message_id:
                    message_found = True
                    actions = msg.get("actions", [])
                    for action_dict in actions:
                        if (
                            action_dict.get("id") == action_id
                            and action_dict.get("name") == action_name
                        ):
                            action_found = True
                            break
                    break

            if not message_found:
                return JSONResponse(
                    {"error": f"Message {message_id} not found in session {session_id}"},
                    status_code=404,
                )
            if not action_found:
                return JSONResponse(
                    {
                        "error": f"Action {action_name} (id: {action_id}) not found in message {message_id}"
                    },
                    status_code=404,
                )

        except Exception as e:
            logging.warning(f"Could not verify action security: {e}")
            # Continue anyway - don't break functionality if datastore has issues

    # Create a stream queue for action.remove() functionality
    import asyncio

    stream_queue: asyncio.Queue = asyncio.Queue()

    try:
        from praisonaiui.actions import dispatch_action_callback

        await dispatch_action_callback(
            action_name=action_name,
            action_id=action_id,
            payload=payload,
            message_id=message_id,
            session_id=session_id,
            stream_queue=stream_queue,
        )

        return JSONResponse({"success": True})

    except ValueError as e:
        # No callback registered for this action name
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        # Internal error in callback execution
        logging.exception(f"Error executing action callback '{action_name}'")
        return JSONResponse({"error": f"Internal error: {str(e)}"}, status_code=500)


def _builtin_page_entry(spec: Any) -> dict[str, Any]:
    """Page-table row for a first-party ``PageSpec``.

    The key order is part of the ``GET /api/pages`` wire format (the response
    is serialized in insertion order), so it is fixed here.
    """
    entry: dict[str, Any] = {"id": spec.id, "title": spec.title, "icon": spec.icon}
    if spec.icon_svg:
        entry["icon_svg"] = spec.icon_svg
    entry["group"] = spec.group
    entry["description"] = spec.description
    entry["order"] = spec.order
    for opt in ("layout", "position"):
        if getattr(spec, opt):
            entry[opt] = getattr(spec, opt)
    entry["api_endpoint"] = spec.api_endpoint or f"/api/{spec.id}"
    return entry


async def api_pages(request: Request) -> JSONResponse:
    """List registered dashboard pages (protocol-driven).

    The same merged page list as the shell manifest (see
    :mod:`praisonaiui.builtin.page_sources`), merged over only what the
    legacy dashboard can render (plugin pages other than ``blocks`` drop
    out before the merge, so they never hide a folder page).
    """
    extra_dirs = (_dashboard_config or {}).get("pluginDirs") or []
    records = _page_records(_plugin_js_restricted(request.scope), extra_dirs, dashboard=True)
    pages = [r.api_row for r in records]
    pages = sorted(pages, key=lambda p: (p.get("order", 100), p["id"]))
    return gzip_body(request.scope, JSONResponse({"pages": pages}))


async def api_component_schemas(request: Request) -> JSONResponse:
    """Return the merged component schema registry (built-in + user-registered).

    Use this endpoint to power client-side validators, codegen, and docs.
    """
    return JSONResponse({"schemas": get_component_schemas()})


#: Seconds one feature's ``info()`` may take in ``GET /api/features``.
_FEATURE_INFO_TIMEOUT = 2.0


async def api_features(request: Request) -> JSONResponse:
    """List all registered feature protocols.

    Calls ``info()`` on every registered feature concurrently (via
    ``asyncio.gather``), each with a timeout, so one slow feature (a
    third-party one, or a slow import such as LiteLLM) cannot hold the
    whole response, and with it the Overview page.
    """
    features = list(get_features().values())

    async def _safe_info(f):
        try:
            return await asyncio.wait_for(f.info(), timeout=_FEATURE_INFO_TIMEOUT)
        except asyncio.TimeoutError:
            return {"name": f.name, "status": "timeout"}
        except Exception:
            return {"name": f.name, "status": "error"}

    infos = await asyncio.gather(*(_safe_info(f) for f in features))
    return JSONResponse({"features": list(infos), "count": len(infos)})


# The /api/mcp/* handlers live in features/mcp_servers.py (builtin.mcp);
# the names stay importable from here.
from praisonaiui.features.mcp_servers import (  # noqa: E402, F401
    api_mcp_connect,
    api_mcp_disconnect,
    api_mcp_servers,
)

# ── OAuth / thread-sharing handlers (issue #22) ─────────────────────


async def oauth_authorize_handler(request: Request) -> Response:
    """Handle OAuth authorization request."""
    provider_name = request.path_params["provider"]
    try:
        from praisonaiui.oauth_providers import (
            create_oauth_provider,
            create_oauth_state,
            get_oauth_config_from_env,
        )

        config = get_oauth_config_from_env(provider_name)
        if not config:
            return JSONResponse(
                {"error": f"OAuth provider '{provider_name}' not configured"},
                status_code=400,
            )
        if "redirect_uri" not in config:
            base_url = str(request.base_url).rstrip("/")
            config["redirect_uri"] = f"{base_url}/api/auth/oauth/{provider_name}/callback"
        provider = create_oauth_provider(provider_name, **config)
        return_url = request.query_params.get("return_url", "/")
        state = create_oauth_state(provider_name, return_url)
        return provider.create_authorize_response(state)
    except ImportError:
        return JSONResponse(
            {"error": "OAuth providers not available (missing httpx dependency)"},
            status_code=500,
        )
    except Exception as e:
        return JSONResponse({"error": f"OAuth setup error: {e!s}"}, status_code=500)


async def oauth_callback_handler(request: Request) -> Response:
    """Handle OAuth callback from provider."""
    provider_name = request.path_params["provider"]
    try:
        from praisonaiui.auth import User, _oauth_callbacks, create_token, with_session_cookie
        from praisonaiui.oauth_providers import (
            create_oauth_provider,
            get_oauth_config_from_env,
            validate_oauth_state,
        )

        code = request.query_params.get("code")
        state = request.query_params.get("state")
        error = request.query_params.get("error")
        if error:
            return JSONResponse({"error": f"OAuth error: {error}"}, status_code=400)
        if not code or not state:
            return JSONResponse({"error": "Missing authorization code or state"}, status_code=400)
        state_data = validate_oauth_state(state)
        if not state_data or state_data["provider"] != provider_name:
            return JSONResponse({"error": "Invalid or expired state parameter"}, status_code=400)
        config = get_oauth_config_from_env(provider_name)
        if not config:
            return JSONResponse(
                {"error": f"OAuth provider '{provider_name}' not configured"},
                status_code=500,
            )
        if "redirect_uri" not in config:
            base_url = str(request.base_url).rstrip("/")
            config["redirect_uri"] = f"{base_url}/api/auth/oauth/{provider_name}/callback"
        provider = create_oauth_provider(provider_name, **config)
        token_data = await provider.exchange_code_for_token(code)
        user_info = await provider.get_user_info(token_data)

        if provider_name == "github":
            default_user = User(
                identifier=f"github:{user_info['login']}",
                display_name=user_info.get("name") or user_info["login"],
                metadata={
                    "avatar": user_info.get("avatar_url"),
                    "login": user_info["login"],
                },
            )
        elif provider_name == "google":
            default_user = User(
                identifier=f"google:{user_info['id']}",
                display_name=user_info.get("name") or user_info["email"],
                metadata={
                    "avatar": user_info.get("picture"),
                    "email": user_info["email"],
                },
            )
        elif provider_name == "azure":
            default_user = User(
                identifier=f"azure:{user_info['id']}",
                display_name=user_info.get("displayName") or user_info["userPrincipalName"],
                metadata={"email": user_info.get("userPrincipalName")},
            )
        elif provider_name == "okta":
            default_user = User(
                identifier=f"okta:{user_info['sub']}",
                display_name=user_info.get("name") or user_info["preferred_username"],
                metadata={"email": user_info.get("email")},
            )
        else:
            default_user = User(
                identifier=f"{provider_name}:{user_info.get('id', user_info.get('sub', 'unknown'))}",
                display_name=user_info.get("name", user_info.get("login", "Unknown")),
            )

        cb = _oauth_callbacks.get(provider_name)
        if cb:
            try:
                user = await cb(provider_name, token_data, user_info, default_user)
                if user is None:
                    return JSONResponse(
                        {"error": "Authentication denied by application"},
                        status_code=401,
                    )
            except Exception as e:
                return JSONResponse({"error": f"OAuth callback error: {e!s}"}, status_code=500)
        else:
            user = default_user

        token = create_token(user.identifier)
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"user": user.to_dict(), "token": token})
        # Same-origin path only, and the token in the fragment: browsers never
        # send a fragment to a server, a log or a Referer (R8). The dashboard
        # reads it and strips it from history.
        from praisonaiui.oauth_providers import safe_return_url

        return_url = safe_return_url(state_data.get("return_url", "/"))
        redirect = RedirectResponse(url=f"{return_url}#token={token}", status_code=302)
        return with_session_cookie(redirect, request, token)  # and the httpOnly cookie
    except ImportError:
        return JSONResponse({"error": "OAuth providers not available"}, status_code=500)
    except Exception as e:
        return JSONResponse({"error": f"OAuth callback error: {e!s}"}, status_code=500)


async def create_thread_share_handler(request: Request) -> JSONResponse:
    """Create a share token for a thread."""
    from praisonaiui.auth import validate_token

    thread_id = request.path_params["thread_id"]
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return JSONResponse({"error": "Authentication required"}, status_code=401)
    user_id = validate_token(auth_header[7:])
    if not user_id:
        return JSONResponse({"error": "Invalid token"}, status_code=401)
    session = await _datastore.get_session(thread_id)
    if not session:
        return JSONResponse({"error": "Thread not found"}, status_code=404)
    try:
        from praisonaiui.features.sharing import create_share_token, get_share_url

        share_token = create_share_token(thread_id, user_id)
        base_url = str(request.base_url).rstrip("/")
        share_url = get_share_url(share_token, base_url)
        return JSONResponse({"url": share_url, "token": share_token})
    except ImportError:
        return JSONResponse({"error": "Sharing feature not available"}, status_code=500)


async def revoke_thread_share_handler(request: Request) -> JSONResponse:
    """Revoke share token(s) for a thread."""
    from praisonaiui.auth import validate_token

    thread_id = request.path_params["thread_id"]
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return JSONResponse({"error": "Authentication required"}, status_code=401)
    user_id = validate_token(auth_header[7:])
    if not user_id:
        return JSONResponse({"error": "Invalid token"}, status_code=401)
    try:
        from praisonaiui.features.sharing import revoke_share_token

        return JSONResponse(
            {"revoked": revoke_share_token(thread_id, user_id), "thread_id": thread_id}
        )
    except ImportError:
        return JSONResponse({"error": "Sharing feature not available"}, status_code=500)


async def view_shared_thread_handler(request: Request) -> Response:
    """View a shared thread (read-only)."""
    share_token = request.path_params["token"]
    try:
        from praisonaiui.auth import User, _users, validate_token
        from praisonaiui.features.sharing import (
            check_shared_thread_access,
            get_thread_by_share_token,
        )

        thread_id = get_thread_by_share_token(share_token)
        if not thread_id:
            return JSONResponse({"error": "Invalid or expired share link"}, status_code=404)
        session = await _datastore.get_session(thread_id)
        if not session:
            return JSONResponse({"error": "Thread not found"}, status_code=404)

        user = None
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            uid = validate_token(auth_header[7:])
            if uid:
                if uid in _users:
                    user_data = _users[uid]
                    user = User(
                        identifier=user_data["id"],
                        display_name=user_data["username"],
                        metadata={},
                    )
                else:
                    user = User(identifier=uid, display_name=uid)

        if not await check_shared_thread_access(thread_id, user):
            return JSONResponse({"error": "Access denied"}, status_code=403)

        if "application/json" in request.headers.get("accept", ""):
            messages = await _datastore.get_messages(thread_id)
            return JSONResponse(
                {
                    "thread_id": thread_id,
                    "session": session,
                    "messages": messages,
                    "read_only": True,
                }
            )
        return HTMLResponse(_build_html(_effective_style, request))
    except ImportError:
        return JSONResponse({"error": "Sharing feature not available"}, status_code=500)


async def api_gateway_status(request: Request) -> JSONResponse:
    """GET /api/gateway/status — real gateway connectivity and agent info."""
    try:
        from praisonaiui.features._gateway_ref import get_gateway

        gw = get_gateway()
        if gw is None:
            return JSONResponse(
                {
                    "status": "not_connected",
                    "connected": False,
                    "agents": [],
                    "agent_count": 0,
                    "message": "Gateway instance not initialized",
                }
            )
        agents = []
        try:
            for aid in gw.list_agents():
                agent = gw.get_agent(aid)
                name = getattr(agent, "name", aid) if agent else aid
                agents.append({"id": aid, "name": name})
        except Exception:
            pass
        return JSONResponse(
            {
                "status": "connected",
                "connected": True,
                "agents": agents,
                "agent_count": len(agents),
            }
        )
    except ImportError:
        return JSONResponse(
            {
                "status": "unavailable",
                "connected": False,
                "agents": [],
                "agent_count": 0,
                "message": "Gateway module not installed",
            }
        )


async def api_page_data(request: Request) -> JSONResponse:
    """Serve data for a custom user-registered page."""
    page_id = request.path_params["page_id"]
    handler = _callbacks.get(f"page:{page_id}")
    if not handler:
        return JSONResponse({"error": f"No handler for page '{page_id}'"}, status_code=404)
    try:
        result = await page_params.call_page_handler(handler, page_params.query_params(request))
        if not isinstance(result, dict):
            result = {"data": result}
        return JSONResponse(page_params.with_refresh(page_id, result))
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


async def api_page_action(request: Request) -> Response:
    """Handle form action submissions for a page (JSON or streaming NDJSON)."""
    page_id = request.path_params["page_id"]
    handler = _page_actions.get(page_id)
    if not handler:
        return JSONResponse(
            {"error": f"No action handler for page '{page_id}'"},
            status_code=404,
        )
    try:
        data = await request.json()
        return await page_params.dispatch_page_action(handler, data)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


def _get_version() -> str:
    """Get praisonaiui version."""
    try:
        from importlib.metadata import version

        return version("praisonaiui")
    except Exception:
        return "dev"


def track_usage(session_id: str = "unknown", model: str = "unknown", tokens: int = 0):
    """Track token usage stats. Called from callbacks."""
    from praisonaiui.features.usage import track_usage as track_feature_usage

    input_tokens = int(tokens) if int(tokens) > 0 else 0
    track_feature_usage(
        model=model or "unknown",
        input_tokens=input_tokens,
        output_tokens=0,
        session_id=session_id or "unknown",
        agent_name="unknown",
    )


async def get_starters(request: Request) -> JSONResponse:
    """Return starter messages from registered callback."""
    callback = _callbacks.get("starters")
    if callback:
        try:
            result = callback()
            if asyncio.iscoroutine(result):
                result = await result
            return JSONResponse({"starters": result or []})
        except Exception as e:
            return JSONResponse({"error": str(e)}, status_code=500)
    return JSONResponse({"starters": []})


async def get_profiles(request: Request) -> JSONResponse:
    """Return chat profiles from registered callback."""
    callback = _callbacks.get("profiles")
    if callback:
        try:
            result = callback()
            if asyncio.iscoroutine(result):
                result = await result
            return JSONResponse({"profiles": result or []})
        except Exception as e:
            return JSONResponse({"error": str(e)}, status_code=500)
    return JSONResponse({"profiles": []})


# Track currently selected profile per session
_selected_profile: dict = {"id": None}


async def select_profile(request: Request) -> JSONResponse:
    """Handle profile selection from UI."""
    try:
        body = await request.json()
        profile_id = body.get("profile_id")
        if not profile_id:
            return JSONResponse({"error": "profile_id required"}, status_code=400)
        _selected_profile["id"] = profile_id
        # Call profile_select callback if registered
        callback = _callbacks.get("profile_select")
        if callback:
            result = callback(profile_id)
            if asyncio.iscoroutine(result):
                await result
        return JSONResponse({"status": "ok", "profile_id": profile_id})
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


def get_selected_profile() -> str | None:
    """Get the currently selected profile ID."""
    return _selected_profile.get("id")


async def welcome_handler(request: Request) -> StreamingResponse:
    """Run welcome callback via SSE stream."""
    callback = _callbacks.get("welcome")

    async def event_stream() -> AsyncGenerator[str, None]:
        if callback:
            try:
                # Create a temporary context for welcome
                msg = MessageContext(text="", session_id="")
                stream_queue: asyncio.Queue = asyncio.Queue()
                msg._stream_queue = stream_queue

                async def run_welcome():
                    try:
                        # Set context so aiui.say() works
                        from praisonaiui.callbacks import _set_context

                        _set_context(msg)
                        result = callback()
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception as e:
                        await stream_queue.put({"type": "error", "error": str(e)})
                    finally:
                        from praisonaiui.callbacks import _set_context

                        _set_context(None)
                        await stream_queue.put({"type": "done"})

                task = asyncio.create_task(run_welcome())
                while True:
                    try:
                        event = await asyncio.wait_for(stream_queue.get(), timeout=30.0)
                        if event.get("type") == "done":
                            break
                        yield f"data: {json.dumps(event)}\n\n"
                    except asyncio.TimeoutError:
                        break
                await task
            except Exception as e:
                yield f"data: {json.dumps({'type': 'error', 'error': str(e)})}\n\n"
        yield f"data: {json.dumps({'type': 'end'})}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def run_agent_by_id(request: Request) -> StreamingResponse:
    """Run a specific agent by ID with SSE streaming."""
    agent_id = request.path_params["agent_id"]
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    body["agent"] = agent_id
    # Delegate to run_agent
    request._body = body
    return await run_agent(request, body)


async def run_agent(request: Request, body: dict = None) -> StreamingResponse:
    """Run an agent with SSE streaming."""
    if body is None:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    message = body.get("message", "")
    session_id = body.get("session_id")
    agent_name = body.get("agent")
    attachment_ids = body.get("attachment_ids") or []
    if not isinstance(attachment_ids, list):
        attachment_ids = []

    # Create session if not exists
    if not session_id:
        session = await _datastore.create_session()
        session_id = session["id"]
    else:
        existing = await _datastore.get_session(session_id)
        if existing is None:
            session = await _datastore.create_session(session_id)
            session_id = session["id"]

    # Add user message to session
    user_msg: dict = {
        "role": "user",
        "content": message,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if attachment_ids:
        from praisonaiui.features.chat import attachment_refs

        refs = attachment_refs(attachment_ids)
        if refs:
            user_msg["attachments"] = refs
    await _datastore.add_message(session_id, user_msg)

    async def event_stream() -> AsyncGenerator[str, None]:
        """Generate SSE events via the pluggable provider."""
        # Send session info
        yield f"data: {json.dumps({'type': 'session', 'session_id': session_id})}\n\n"

        provider = get_provider()
        full_response = ""
        reply_text = ReplyText()
        tool_step_counter = 0
        seen_tool_ids: set = set()
        collected_tool_calls: list = []  # Collect for persistence
        collected_elements: list = []
        reply_status: Optional[str] = None
        reply_error: Optional[str] = None

        # Inject knowledge context if available. The store blocks (chromadb,
        # embedding calls), so it runs in a worker thread, off the event loop.
        augmented_message = message
        try:
            from praisonaiui.features import knowledge as _knowledge

            def _knowledge_hits(text: str) -> list:
                k_mgr = _knowledge.get_knowledge_manager()
                return k_mgr.search(text, limit=5) if k_mgr.list_all() else []

            k_results = await _knowledge._off_loop(_knowledge_hits, message)
            if k_results:
                context_lines = [r.get("text", "") for r in k_results if r.get("text")]
                if context_lines:
                    context_block = "\n".join(context_lines)
                    augmented_message = (
                        f"[Knowledge Context]\n{context_block}\n"
                        f"[/Knowledge Context]\n\n{message}"
                    )
        except asyncio.CancelledError:
            raise
        except BaseException:
            pass  # Knowledge failures (incl. pyo3 Rust panics) must never break chat

        # The same attachment handling as the WebSocket chat (it used to be
        # ignored here, while the UI showed the file as sent).
        from praisonaiui.features.attachments import current_attachments, prepare_attachments

        augmented_message, image_paths, attachment_files = prepare_attachments(
            augmented_message, attachment_ids
        )
        current_attachments.set(tuple(attachment_files))

        try:
            async for run_event in provider.run(
                augmented_message,
                session_id=session_id,
                agent_name=agent_name,
                **({"attachments": image_paths} if image_paths else {}),
            ):
                # Accumulate full response from content events
                if run_event.type == RunEventType.RUN_CONTENT:
                    # Per message: a streamed message's final text never doubles it.
                    if run_event.token:
                        reply_text.token(run_event.token, run_event.message_id)
                    elif run_event.content:
                        reply_text.message(run_event.message_id or run_event.event_id, run_event.content)
                    full_response = reply_text.text
                elif run_event.type == RunEventType.RUN_COMPLETED:
                    # Prefer SDKs final response over accumulated tokens —
                    # this matches what finalizeDelta() shows in the live view.
                    if run_event.content:
                        full_response = run_event.content
                elif run_event.type == RunEventType.MESSAGE_ELEMENT:
                    extra = run_event.extra_data or {}
                    element = extra.get("element")
                    if isinstance(element, dict):
                        try:
                            from praisonaiui.features.chat import _collect_element

                            _collect_element(collected_elements, element)
                        except ImportError:
                            collected_elements.append(element)

                # Enrich tool call events with description/icon/step_number
                if run_event.type in (
                    RunEventType.TOOL_CALL_STARTED,
                    RunEventType.TOOL_CALL_COMPLETED,
                    RunEventType.TEAM_TOOL_CALL_STARTED,
                    RunEventType.TEAM_TOOL_CALL_COMPLETED,
                ):
                    payload = run_event.to_dict()
                    is_completed = run_event.type in (
                        RunEventType.TOOL_CALL_COMPLETED,
                        RunEventType.TEAM_TOOL_CALL_COMPLETED,
                    )
                    if not is_completed:
                        tc_id = payload.get("tool_call_id")
                        if tc_id and tc_id not in seen_tool_ids:
                            tool_step_counter += 1
                            seen_tool_ids.add(tc_id)
                        elif not tc_id:
                            tool_step_counter += 1
                    try:
                        from praisonaiui.features.chat import _enrich_tool_payload

                        _enrich_tool_payload(payload, tool_step_counter, is_completed=is_completed)
                    except ImportError:
                        # Fallback: basic enrichment if chat module unavailable
                        name = payload.get("name", "")
                        payload.setdefault("icon", "🔧")
                        payload.setdefault("description", f"🔧 Using {name}")
                        payload.setdefault("step_number", tool_step_counter)
                    extra = run_event.extra_data or {}
                    if extra.get("a2ui"):
                        payload["a2ui"] = extra["a2ui"]
                        payload["surface_id"] = extra.get("surface_id", "main")
                        if is_completed:
                            try:
                                from praisonaiui.features.surfaces import ingest_a2ui_extra

                                await ingest_a2ui_extra(extra, session_id=session_id)
                            except ImportError:
                                pass
                    if extra.get("elements"):
                        payload["elements"] = extra["elements"]
                        try:
                            from praisonaiui.features.chat import _collect_element

                            for el in extra["elements"]:
                                if isinstance(el, dict):
                                    _collect_element(collected_elements, el)
                        except ImportError:
                            for el in extra["elements"]:
                                if isinstance(el, dict):
                                    collected_elements.append(el)
                    collected_tool_calls.append(payload)
                    yield f"data: {json.dumps(payload)}\n\n"
                else:
                    # Emit the event as SSE
                    yield f"data: {json.dumps(run_event.to_dict())}\n\n"

        except asyncio.CancelledError:
            # Client disconnected (the SSE Stop aborts the fetch). Persist the
            # partial reply in its own task: this one is being cancelled, so
            # anything it awaits from here on may be cancelled too.
            asyncio.ensure_future(
                _persist_reply(
                    full_response, collected_tool_calls, collected_elements, "cancelled", None
                )
            )
            cancel_cb = _callbacks.get("cancel")
            if cancel_cb:
                try:
                    r = cancel_cb()
                    if asyncio.iscoroutine(r):
                        await r
                except Exception:
                    pass
            yield f"data: {json.dumps({'type': 'run_cancelled'})}\n\n"
            return

        except Exception as e:
            reply_status, reply_error = "error", str(e)
            yield f"data: {json.dumps({'type': 'error', 'error': str(e)})}\n\n"

        await _persist_reply(
            full_response, collected_tool_calls, collected_elements, reply_status, reply_error
        )
        yield f"data: {json.dumps({'type': 'end'})}\n\n"

    async def _persist_reply(
        full_response: str,
        collected_tool_calls: list,
        collected_elements: list,
        status: Optional[str],
        error: Optional[str],
    ) -> None:
        """Save the assistant reply (with tool calls) to the session.

        A reply cut short by Stop (``cancelled``) or by a provider error
        (``error``) says so; without the flag a reload shows the partial text
        as a complete answer.
        """
        if not (full_response or collected_elements):
            return
        msg_data: dict = {
            "role": "assistant",
            "content": full_response or "",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        if collected_tool_calls:
            msg_data["toolCalls"] = collected_tool_calls
        if collected_elements:
            msg_data["elements"] = collected_elements
        if status:
            msg_data["status"] = status
        if error:
            msg_data["error"] = error
        await _datastore.add_message(session_id, msg_data)

        # Auto-store the conversation turn in memory, in a worker thread
        # (SQLite, vector store and embedding calls block).
        try:
            from praisonaiui.features import memory as _memory

            await _memory.remember_turn(
                message,
                full_response,
                session_id=session_id,
                agent_id=agent_name,
            )
        except Exception:
            pass  # Memory failures must never break chat

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def cancel_run(request: Request) -> JSONResponse:
    """Cancel an active run for a session (server-side abort).

    This endpoint allows clients to cancel an ongoing LLM call,
    stopping the task and cleaning up resources.
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON"}, status_code=400)

    session_id = body.get("session_id")
    if not session_id:
        return JSONResponse({"error": "session_id required"}, status_code=400)

    task = _active_tasks.get(session_id)
    if task and not task.done():
        task.cancel()
        _active_tasks.pop(session_id, None)
        return JSONResponse(
            {
                "status": "cancelled",
                "session_id": session_id,
            }
        )

    return JSONResponse(
        {
            "status": "no_active_run",
            "session_id": session_id,
        }
    )


class MessageContext:
    """Context object passed to reply callbacks."""

    def __init__(
        self,
        text: str,
        session_id: Optional[str] = None,
        agent_name: Optional[str] = None,
    ):
        self.text = text
        self.content = text  # Alias for compatibility
        self.session_id = session_id
        self.agent_name = agent_name
        self._stream_queue: Optional[asyncio.Queue] = None
        self._response_queue: Optional[asyncio.Queue] = None
        self._pending_ask: Optional[asyncio.Future] = None
        # Files sent with the message: [{id, name, content_type, path}].
        self.attachments: list = []

    def __str__(self) -> str:
        return self.text

    def __repr__(self) -> str:
        return (
            f"MessageContext(text={self.text!r}, "
            f"session_id={self.session_id!r}, "
            f"agent_name={self.agent_name!r})"
        )

    def reply(self, text: str) -> str:
        """Return a reply string.

        Convenience helper so handlers can write ``return msg.reply('...')``.
        """
        return text

    async def stream(self, token: str) -> None:
        """Stream a token to the client."""
        if self._stream_queue:
            await self._stream_queue.put({"type": "token", "token": token})

    async def think(self, step: str) -> None:
        """Send a thinking/reasoning step."""
        if self._stream_queue:
            await self._stream_queue.put({"type": "thinking", "step": step})

    async def tool(self, name: str, args: dict = None, result: Any = None) -> None:
        """Send a tool call event."""
        if self._stream_queue:
            await self._stream_queue.put(
                {
                    "type": "tool_call",
                    "name": name,
                    "args": args or {},
                    "result": result,
                }
            )

    async def ask(self, question: str, options: list = None, timeout: float = 300.0) -> str:
        """Ask user a question and wait for response.

        Args:
            question: The question to ask
            options: Optional list of choices
            timeout: Timeout in seconds (default 5 minutes)

        Returns:
            The user's response text
        """
        if not self._stream_queue:
            return ""

        # Create a future to wait for the response
        loop = asyncio.get_event_loop()
        self._pending_ask = loop.create_future()

        # Send the ask event to the client
        await self._stream_queue.put(
            {
                "type": "ask",
                "question": question,
                "options": options or [],
            }
        )

        try:
            # Wait for user response with timeout
            response = await asyncio.wait_for(self._pending_ask, timeout=timeout)
            return response
        except asyncio.TimeoutError:
            return ""
        finally:
            self._pending_ask = None

    def resolve_ask(self, response: str) -> None:
        """Resolve a pending ask with the user's response."""
        if self._pending_ask and not self._pending_ask.done():
            self._pending_ask.set_result(response)


def load_config_from_yaml(config_path: Path) -> Optional[dict]:
    """Load configuration from YAML file."""
    if not config_path.exists():
        return None
    try:
        from praisonaiui.schema.loader import load_config_file

        return load_config_file(config_path)  # $ref includes resolved
    except Exception:
        return None


def _init_gateway_standalone(config: Optional[dict] = None) -> None:
    """Initialize gateway in standalone mode if not already set.

    Gap S1: When running standalone (not via AIUIGateway.start()), we need to
    initialize a gateway so that gateway-dependent features work.

    Tries ``praisonai.gateway.WebSocketGateway`` first (full gateway), then
    falls back to ``StandaloneGateway`` (in-process, no wrapper needed).
    """
    _log = logging.getLogger(__name__)
    try:
        from praisonaiui.features._gateway_ref import get_gateway, set_gateway

        # Skip if gateway already initialized (e.g., by AIUIGateway.start())
        if get_gateway() is not None:
            return

        gw = None

        # Strategy 1: Full WebSocketGateway from praisonai wrapper
        try:
            from praisonai.gateway import WebSocketGateway

            gateway_config = {}
            if config and isinstance(config, dict):
                gateway_config = config.get("gateway", {})

            if gateway_config:
                gw = WebSocketGateway(
                    host=gateway_config.get("host", "127.0.0.1"),
                    port=gateway_config.get("port", 8765),
                )
            else:
                gw = WebSocketGateway()

            set_gateway(gw)
            _log.info("Gateway auto-initialized (WebSocketGateway)")
        except ImportError as exc:
            _log.info(
                "praisonai.gateway not available (%s) — using StandaloneGateway",
                exc,
            )

        # Strategy 2: Lightweight StandaloneGateway (no praisonai needed)
        if gw is None:
            try:
                from praisonaiui.features._standalone_gateway import (
                    StandaloneGateway,
                )

                gw = StandaloneGateway()
                set_gateway(gw)
                _log.info(
                    "Gateway auto-initialized (StandaloneGateway — "
                    "in-process, no praisonai wrapper)"
                )
            except Exception as exc:
                _log.warning("Could not create StandaloneGateway: %s", exc)

        if gw is None:
            _log.warning(
                "No gateway available — 35+ gateway-dependent features "
                "will be degraded (cron, channels, agents, etc.)"
            )
    except ImportError:
        # _gateway_ref module not available
        pass


class AuthEnforcementMiddleware:
    """Optional middleware that enforces API-key auth when AUTH_ENFORCE=true.

    Deny by default: every HTTP request and every WebSocket handshake needs
    a valid API key (:func:`praisonaiui.features.auth.verify_api_key`), except
    the public surface in :func:`praisonaiui.http_guard.is_public_http`: the
    HTML shell for page navigations, static code (``/assets``, ``/plugins``,
    ``/_aiui/externals``, ``/_plugins``), health checks and the login
    endpoints. So ``/sessions``, ``/run``, ``/agents/{id}/runs``, ``/v1/*``,
    ``/agui`` … are gated like ``/api/*``, and so is any route added later.

    HTTP sends the key as ``Authorization: Bearer <key>``. Browsers cannot set
    headers on a WebSocket, so a handshake carries a single-use ticket from
    ``POST /api/auth/ws-ticket`` as ``?ticket=`` (older clients: the key as
    ``?token=``, redacted from the logs). A rejected handshake is closed
    before it is accepted (HTTP 403, close code 1008).
    """

    EXEMPT_PATHS = frozenset(
        {
            "/health",
            "/api/health",
            "/health/live",
            "/health/ready",
            "/api/health/live",
            "/api/health/ready",
            "/api/auth/login",
            "/login",
            "/api/protocol",
            "/api/protocol/negotiate",
        }
    )

    def __init__(self, app):
        self.app = app
        self.enforce = os.environ.get("AUTH_ENFORCE", "").lower() in ("true", "1", "yes")

    @staticmethod
    def _websocket_token(scope) -> str:
        from praisonaiui.http_guard import websocket_token

        return websocket_token(scope)

    async def _check_websocket(self, scope, receive, send) -> bool:
        """Return True when the handshake may proceed; otherwise reject it."""
        from praisonaiui.http_guard import reject_websocket, websocket_has_ticket

        if scope.get("path", "") in self.EXEMPT_PATHS:
            return True
        if websocket_has_ticket(scope):
            return True
        token = self._websocket_token(scope)
        if token:
            from praisonaiui.features.auth import verify_api_key

            if verify_api_key(token):
                return True
        await reject_websocket(receive, send)
        return False

    async def _check_http(self, scope, receive, send) -> bool:
        from praisonaiui.http_guard import bearer_token, header, is_public_http

        if scope.get("path", "") in self.EXEMPT_PATHS or is_public_http(scope):
            return True
        if not header(scope, b"authorization").startswith("Bearer "):
            response = JSONResponse(
                {
                    "error": "Authorization required",
                    "hint": "Set Authorization: Bearer <token>",
                },
                status_code=401,
            )
            await response(scope, receive, send)
            return False
        from praisonaiui.features.auth import verify_api_key

        if not verify_api_key(bearer_token(scope)):
            response = JSONResponse({"error": "Invalid or expired token"}, status_code=401)
            await response(scope, receive, send)
            return False
        return True

    async def __call__(self, scope, receive, send):
        if self.enforce and scope["type"] == "websocket":
            if not await self._check_websocket(scope, receive, send):
                return
        elif self.enforce and scope["type"] == "http":
            if not await self._check_http(scope, receive, send):
                return
        await self.app(scope, receive, send)


@asynccontextmanager
async def _lifespan_handler(app: Starlette):
    """Lifespan handler for startup and shutdown hooks."""
    # Startup
    try:
        from praisonaiui.features.lifecycle import run_startup_hooks

        await run_startup_hooks()
    except ImportError:
        pass  # Lifecycle feature not loaded
    except Exception as e:
        logging.getLogger(__name__).error(f"Startup hooks failed: {e}")

    from praisonaiui.plugin_registry import get_plugin_registry

    try:
        async with get_plugin_registry().lifespan(app):
            yield
    finally:
        # Shutdown
        try:
            from praisonaiui.features.lifecycle import run_shutdown_hooks

            await run_shutdown_hooks()
        except ImportError:
            pass  # Lifecycle feature not loaded
        except Exception as e:
            logging.getLogger(__name__).error(f"Shutdown hooks failed: {e}")


def create_app(
    config: Optional[dict] = None,
    static_dir: Optional[Path] = None,
    require_auth: bool = False,
    config_path: Optional[Path] = None,
) -> Starlette:
    """Create the Starlette application.

    With ``require_auth=True`` (or YAML ``auth.requireAuth``) ``POST /register``
    is open only for the first user, for a signed-in user, or with YAML
    ``auth.allowSignup`` (see :class:`praisonaiui.auth.AuthMiddleware`).

    URL-token auth (``TokenQueryMiddleware``) is opt-in: it activates only
    when ``AIUI_REQUIRE_TOKEN`` is truthy, YAML ``auth.requireToken`` is set,
    or ``require_auth=True``. A bare ``GATEWAY_AUTH_TOKEN`` /
    ``AIUI_URL_TOKEN`` env var (e.g. leaked into a developer shell after a
    gateway run) no longer forces 401 on standalone ``/api/*`` (#238, #251).
    """
    from praisonaiui.auth import (
        AuthMiddleware,
        allow_signup_from_config,
        configure_sessions,
        login_handler,
        logout_handler,
        me_handler,
        register_handler,
    )

    # Load config from YAML if path provided
    if config_path and config is None:
        config = load_config_from_yaml(config_path)

    # Extract auth settings from config
    _config_requires_token = False
    if config:
        auth_config = config.get("auth", {})
        if auth_config.get("requireAuth") or auth_config.get("require_auth"):
            require_auth = True
        if auth_config.get("requireToken") or auth_config.get("require_token"):
            _config_requires_token = True
    configure_sessions(config)  # auth.sessionLifetime, auth.cookie

    from praisonaiui.http_guard import (
        BodySizeLimitMiddleware,
        HostGuardMiddleware,
        OriginGuardMiddleware,
        configured_origins,
        install_secret_redaction,
    )

    # Cross-origin access is opt-in: AIUI_ALLOWED_ORIGINS lists the origins
    # (``*`` restores the old allow-everything behaviour). By default a page
    # on another site can neither read responses (no CORS headers) nor
    # drive the server (OriginGuardMiddleware refuses cross-site WebSocket
    # handshakes and state-changing requests, text/plain CSRF included).
    _allowed_origins = configured_origins()
    middleware = [
        # Outermost: a DNS-rebound page passes the Origin check (it looks
        # same-origin), but its Host header still names the attacker's site.
        Middleware(HostGuardMiddleware),
        # Before anything reads a body: 413 over AIUI_MAX_BODY_MB, 64 KiB on
        # the paths that need no credentials.
        Middleware(BodySizeLimitMiddleware),
        Middleware(
            CORSMiddleware,
            allow_origins=_allowed_origins,
            allow_methods=["*"],
            allow_headers=["*"],
        ),
        Middleware(OriginGuardMiddleware, allowed_origins=_allowed_origins),
    ]
    # Older clients pass credentials as ?token=; keep them out of the logs.
    install_secret_redaction()

    # Add optional AUTH_ENFORCE middleware (env var driven)
    middleware.append(Middleware(AuthEnforcementMiddleware))

    # URL-token auth — opt-in. Enables query-param / cookie auth so dashboards
    # can be shared by URL (Jupyter model). The mere presence of a token env
    # var (e.g. GATEWAY_AUTH_TOKEN leaking into a developer shell after a
    # gateway run) must NOT force auth on standalone create_app() — that broke
    # ad-hoc TestClient scripts (#238, #251). Activation now requires an
    # explicit opt-in: AIUI_REQUIRE_TOKEN=1, YAML auth.requireToken, or the
    # require_auth flag.
    _tok = os.environ.get("AIUI_URL_TOKEN") or os.environ.get("GATEWAY_AUTH_TOKEN")
    _token_auth_opt_in = (
        os.environ.get("AIUI_REQUIRE_TOKEN", "").lower() in ("true", "1", "yes")
        or _config_requires_token
        or require_auth
    )
    if _tok and _token_auth_opt_in:
        from praisonaiui.auth import TokenQueryMiddleware
        middleware.append(
            Middleware(TokenQueryMiddleware, expected_token=_tok)
        )

    if require_auth:
        # Exclusions are exact paths; the rest of the public surface (the
        # HTML shell, static code) comes from http_guard.is_public_http.
        # /register is listed so AuthMiddleware can apply the signup policy
        # (first user, signed-in user, or auth.allowSignup) itself.
        middleware.append(
            Middleware(
                AuthMiddleware,
                require_auth=True,
                exclude_paths=["/health", "/login", "/register"],
                allow_signup=allow_signup_from_config(config),
            )
        )

    # Innermost: a JSON body that is an array or scalar gets 400 instead of
    # crashing the handler (which reads it as a dict) with a 500.
    from praisonaiui.http_guard import JSONObjectBodyMiddleware

    middleware.append(Middleware(JSONObjectBodyMiddleware))

    # Shell boot (style "app") inlines only {sdk, version, style} and plugin
    # browser surfaces become default-deny whenever the app requires auth.
    global _auth_required_by_app
    _auth_required_by_app = bool(require_auth or (_tok and _token_auth_opt_in))

    # Store config path globally for the config endpoint
    global _config_path, _config_cache
    _config_path = config_path
    # Default to standard config location if not explicitly provided
    if _config_path is None:
        _default_cfg = _get_data_dir() / "config.yaml"
        if _default_cfg.exists():
            _config_path = _default_cfg
    if config:
        _config_cache = config

    # ── Dynamic JSON config endpoints ──────────────────────────────
    # The React frontend ALWAYS fetches these 3 JSON files before rendering.
    # In docs mode the compiler generates static files. In dashboard/chat/agents
    # modes we serve dynamic responses so the frontend knows which style to use.
    global _effective_style
    # The React app shell is the default (owner decision, 2026-11-22);
    # "dashboard" (the legacy UI) only when asked for, or AIUI_SHELL=legacy.
    effective_style = _style or DEFAULT_STYLE
    if config and isinstance(config, dict):
        effective_style = config.get("style", effective_style)
    from praisonaiui.plugin_registry import get_plugin_registry, resolve_shell_style

    effective_style = resolve_shell_style(effective_style)  # AIUI_SHELL=app|react|legacy
    _effective_style = effective_style  # share with _plugins_config()

    async def _ui_config_json(request: Request) -> JSONResponse:
        # Branding: YAML config overrides defaults, set_branding() overrides YAML
        _title = _branding["title"]
        _logo = _branding["logo"]
        _debug = True
        try:
            from praisonaiui.config_store import get_config_store

            _cs = get_config_store()
            _site_section = _cs.get_section("site") if _cs else {}
            if _site_section:
                _title = _site_section.get("title", _title)
                _logo = _site_section.get("logo", _logo)
            # Read debug flag from config.yaml top-level key (default: True)
            if _cs:
                _dbg_val = _cs.get_section("debug")
                if _dbg_val is not None:
                    _debug = bool(_dbg_val)
        except Exception:
            pass
        # Theme: set_theme() > YAML site.theme > defaults
        _theme_cfg = _theme  # Python API takes priority
        if not _theme_cfg:
            try:
                _theme_section = _site_section.get("theme") if _site_section else None
                if _theme_section and isinstance(_theme_section, dict):
                    _theme_cfg = _theme_section
            except Exception:
                pass
        if not _theme_cfg:
            _theme_cfg = {"preset": "zinc", "darkMode": True, "radius": "md"}
        # The app's default colour mode, the one style app gets as
        # <html data-aiui-theme-default>: set_theme() > YAML > "system" when
        # the app chose nothing (the dashboard then follows the OS). The
        # filled-in darkMode above stays for older readers.
        _theme_default = _shell_default_theme()
        _theme_cfg = {**_theme_cfg, "mode": _theme_default}

        # Custom CSS: set_custom_css() > YAML site.custom_css
        _css = _custom_css
        if not _css:
            try:
                _css = (
                    _site_section.get("custom_css") or _site_section.get("customCss")
                    if _site_section
                    else None
                )
            except Exception:
                pass

        # Dashboard config: set_dashboard() > YAML dashboard section > defaults
        _dash_cfg = _dashboard_config  # Python API takes priority
        if not _dash_cfg:
            try:
                _dash_section = _cs.get_section("dashboard") if _cs else None
                if _dash_section and isinstance(_dash_section, dict):
                    _dash_cfg = {
                        "sidebar": _dash_section.get("sidebar", True),
                        "pageHeader": _dash_section.get(
                            "pageHeader", _dash_section.get("page_header", True)
                        ),
                        "modules": _dash_section.get("modules") or [],
                        "pluginDirs": _dash_section.get("pluginDirs")
                        or _dash_section.get("plugin_dirs")
                        or [],
                    }
            except Exception:
                pass

        # Chat mode config
        _chat_mode_cfg = _chat_mode or {"mode": "fullpage"}
        _chat_preview_cfg = _chat_preview or {
            "enabled": False,
            "surfaceId": "main",
            "width": "40%",
        }

        # Brand color
        _brand = _brand_color

        return JSONResponse(
            {
                "style": effective_style,
                "site": {
                    "title": _title,
                    "logo": _logo,
                    "theme": _theme_cfg,
                    "themeDefault": _theme_default,
                    "customCss": _css,
                    **(
                        {
                            "brandColor": _brand,
                        }
                        if _brand
                        else {}
                    ),
                },
                "chat": {
                    "enabled": effective_style
                    in ("chat", "agents", "playground", "dashboard", "app"),
                    "mode": _chat_mode_cfg,
                    "preview": _chat_preview_cfg,
                    **(
                        {
                            "features": _chat_features,
                        }
                        if _chat_features
                        else {}
                    ),
                },
                **(
                    {
                        "dashboard": _dash_cfg,
                    }
                    if _dash_cfg
                    else {}
                ),
                **(
                    {
                        "settings": _agent_settings,
                    }
                    if _agent_settings
                    else {}
                ),
                "jobs": dict(_jobs_api_config),
                "debug": _debug,
            }
        )

    def _built_manifest(name: str) -> Optional[Response]:
        # A docs site served from static_dir (style docs) brings its own
        # navigation and routes from `aiui build`.
        if not static_dir or _effective_style != "docs":
            return None
        built = Path(static_dir) / name
        if not built.is_file():
            return None
        from starlette.responses import FileResponse

        return FileResponse(str(built), media_type="application/json")

    async def _docs_nav_json(request: Request) -> Response:
        return _built_manifest("docs-nav.json") or JSONResponse({"items": []})

    async def _route_manifest_json(request: Request) -> Response:
        return _built_manifest("route-manifest.json") or JSONResponse({})

    routes = [
        Route("/health", health, methods=["GET"]),
        Route("/api/health", health_cached, methods=["GET"]),
        Route("/health/live", health_live, methods=["GET"]),
        Route("/health/ready", health_ready, methods=["GET"]),
        Route("/api/health/live", health_live, methods=["GET"]),
        Route("/api/health/ready", health_ready, methods=["GET"]),
        Route("/login", login_handler, methods=["POST"]),
        Route("/api/auth/ws-ticket", ws_ticket_handler, methods=["POST"]),
        Route("/register", register_handler, methods=["POST"]),
        Route("/logout", logout_handler, methods=["POST"]),
        Route("/me", me_handler, methods=["GET"]),
        Route("/agents", list_agents, methods=["GET"]),
        Route("/api/agents", list_agents, methods=["GET"]),
        Route("/starters", get_starters, methods=["GET"]),
        Route("/profiles", get_profiles, methods=["GET"]),
        Route("/profiles/select", select_profile, methods=["POST"]),
        Route("/welcome", welcome_handler, methods=["POST"]),
        Route("/sessions", list_sessions, methods=["GET"]),
        Route("/sessions", create_session, methods=["POST"]),
        Route("/sessions/{session_id}", get_session, methods=["GET"]),
        Route("/sessions/{session_id}", patch_session, methods=["PATCH"]),
        Route("/sessions/{session_id}", delete_session, methods=["DELETE"]),
        Route("/sessions/{session_id}/runs", get_session_runs, methods=["GET"]),
        Route("/run", run_agent, methods=["POST"]),
        Route("/cancel", cancel_run, methods=["POST"]),
        Route("/agents/{agent_id}/runs", run_agent_by_id, methods=["POST"]),
        Route("/api/agents/{agent_id}/runs", run_agent_by_id, methods=["POST"]),
        # Teams REST surface (Issue #48)
        Route("/teams", list_teams, methods=["GET"]),
        Route("/api/teams", list_teams, methods=["GET"]),
        Route("/teams/{team_id}/runs", run_team_by_id, methods=["POST"]),
        Route("/api/teams/{team_id}/runs", run_team_by_id, methods=["POST"]),
        Route(
            "/teams/{team_id}/sessions/{session_id}",
            delete_team_session,
            methods=["DELETE"],
        ),
        # Dashboard API. Page-owned routes (GET /api/overview, GET
        # /api/feedback, /api/logs, /api/debug, /api/mcp/*, the jobs proxy)
        # are their built-in's host_routes, mounted below while it is on.
        Route("/api/feedback", api_feedback, methods=["POST"]),  # chat thumbs
        Route("/api/status", api_overview, methods=["GET"]),  # CLI parity
        Route("/api/config", api_config_handler, methods=["GET", "PUT"]),
        # Note: /api/usage is now provided by PraisonAIUsage feature
        Route("/api/provider", api_provider, methods=["GET"]),
        Route("/api/provider/health", api_provider_health, methods=["GET"]),
        # Action callback API
        Route("/api/actions/{action_id}/click", api_action_click, methods=["POST"]),
        # Page registry protocol
        Route("/api/pages", api_pages, methods=["GET"]),
        Route("/api/pages/{page_id}/data", api_page_data, methods=["GET"]),
        Route("/api/pages/{page_id}/action", api_page_action, methods=["POST"]),
        # Feature protocol registry
        Route("/api/features", api_features, methods=["GET"]),
        # Component schema registry (built-in + user-registered)
        Route("/api/components/schemas", api_component_schemas, methods=["GET"]),
        # OAuth + thread-sharing (issue #22)
        Route("/api/auth/oauth/{provider}", oauth_authorize_handler, methods=["GET"]),
        Route(
            "/api/auth/oauth/{provider}/callback",
            oauth_callback_handler,
            methods=["GET"],
        ),
        Route(
            "/api/threads/{thread_id}/share",
            create_thread_share_handler,
            methods=["POST"],
        ),
        Route(
            "/api/threads/{thread_id}/unshare",
            revoke_thread_share_handler,
            methods=["POST"],
        ),
        Route("/shared/{token}", view_shared_thread_handler, methods=["GET"]),
        Route("/api/gateway/status", api_gateway_status, methods=["GET"]),
        # Frontend config JSON (dynamic fallback — static files override if present)
        Route("/ui-config.json", _ui_config_json, methods=["GET"]),
        Route("/docs-nav.json", _docs_nav_json, methods=["GET"]),
        Route("/route-manifest.json", _route_manifest_json, methods=["GET"]),
    ]

    from praisonaiui.dashboard_plugins import make_dashboard_plugin_routes

    def _dashboard_plugin_dirs() -> list[str]:
        cfg = _dashboard_config or {}
        return list(cfg.get("pluginDirs") or cfg.get("plugin_dirs") or [])

    routes.extend(make_dashboard_plugin_routes(_dashboard_plugin_dirs, _dashboard_plugin_allowlist))

    # ── Gap S1: Auto-initialize gateway in standalone mode ──────────
    # When running standalone (not via AIUIGateway.start()), we need to
    # initialize a gateway so that gateway-dependent features work.
    _init_gateway_standalone(config)

    # ── Initialize unified YAML config store ────────────────────────
    # All CRUD features (agents, skills, etc.) persist their state to
    # a single YAML file (AIUI_DATA_DIR/config.yaml or ~/.praisonaiui/config.yaml).
    # Features load lazily via get_config_store() on first access.
    try:
        from praisonaiui.config_store import init_config_store

        _default_data_dir = _get_data_dir()
        # Hot reload of this file is builtin.config's ConfigHotReloadFeature.
        init_config_store(_default_data_dir / "config.yaml")
    except Exception as e:
        import logging as _log

        _log.getLogger(__name__).warning("Failed to init config store: %s", e)

    # ── Entry-point plugin policy ───────────────────────────────────
    # set_extensions() > create_app(config=…)["extensions"] > data-dir
    # config.yaml ``extensions:`` > every installed plugin. Applied only now,
    # after init_config_store(), so the data-dir config.yaml is actually read.
    _plugin_registry = get_plugin_registry()
    _ext_section = config.get("extensions") if isinstance(config, dict) else None
    if _ext_section is None:
        try:
            from praisonaiui.config_store import get_config_store

            _cs_ext = get_config_store()
            _ext_section = _cs_ext.get_section("extensions") if _cs_ext else None
        except Exception:
            _ext_section = None
    # Always applied (None → load everything) so a policy from an earlier
    # create_app() in the same process does not linger.
    _plugin_registry.apply_config(_ext_section)
    # First-party pages are plugin records too. Registered here (idempotent)
    # so the same policy governs them.
    from praisonaiui.builtin import register_builtin_plugins

    register_builtin_plugins(_plugin_registry)

    # Style "app": YAML site.theme reaches the ThemeManager (dashboard: unchanged).
    if effective_style == "app":
        _sync_yaml_theme_for_shell(config)

    # Legacy: keep usage persistence via its own JSON (not yet migrated)
    try:
        from praisonaiui.features.usage import set_data_file as set_usage_data_file

        set_usage_data_file(_get_data_dir() / "usage.json")
    except ImportError:
        pass

    # ── Auto-register and mount feature protocol routes ──────────────
    # Host-owned routes of the first-party plugins (overview, feedback,
    # jobs proxy, MCP, logs, debug): mounted only while their built-in is on.
    for _brec in _plugin_registry.builtin_records():
        _host_routes = getattr(_brec.plugin, "host_routes", None)
        if _brec.status == "ok" and callable(_host_routes):
            try:
                routes.extend(_host_routes())
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).warning(
                    "%s host routes failed: %s", _brec.name, exc
                )
    # Built-in features come from the first-party plugin records too: a
    # built-in named in ``extensions.disabled`` mounts none of its routes
    # (features the host needs are kept; see praisonaiui.builtin).
    auto_register_defaults()
    # Entry-point plugins may contribute whole feature protocols (same
    # contract as built-ins); registered before routes are collected.
    # An enabled built-in's feature names win; a disabled plugin's go.
    from praisonaiui.features import sync_plugin_features

    sync_plugin_features(_plugin_registry.features())
    for feature in get_features().values():
        routes.extend(feature.routes())

    # ── App shell + entry-point plugin surface ─────────────────────
    routes.append(Route("/api/shell/manifest", api_shell_manifest, methods=["GET"]))
    routes.append(Route("/api/plugins", api_plugins_list, methods=["GET"]))
    routes.append(Route("/_aiui/externals/{name}", _serve_shell_external, methods=["GET"]))
    # /api/plugins/<name>/… (Python routes) and /_plugins/<name>/… (static,
    # default-deny per request, see _plugin_js_restricted)
    routes.extend(_plugin_registry.starlette_routes(_plugin_js_restricted))
    for _rec in _plugin_registry.active():
        _setup = getattr(_rec.plugin, "setup", None)
        if callable(_setup):
            try:
                _setup({"style": effective_style, "config": config or {}})
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).warning("plugin %s.setup failed: %s", _rec.name, exc)

    # Built-in pages are first-party plugin records (praisonaiui.builtin), read
    # through the plugin registry like any other plugin's pages. A built-in
    # named in ``extensions.disabled`` contributes none.
    _builtin_specs = _plugin_registry.pages(origin="builtin")
    _builtin_pages = [_builtin_page_entry(s) for s in _builtin_specs]
    _NATIVE_PAGES.clear()
    _NATIVE_PAGES.update(s.id for s in _builtin_specs if s.kind == "native")
    for _unknown in _plugin_registry.unknown_builtin_names():
        logging.getLogger(__name__).warning(
            "extensions.disabled names %r, but no such built-in exists", _unknown
        )
    _contributed = {p["id"] for p in _builtin_pages}

    # Page whitelist: set_pages() wins; otherwise config.yaml ``pages:``
    # (``enabled`` lists the built-ins to show, ``disabled`` hides some).
    # Re-read on every create_app() so it never outlives its config. This
    # only hides pages; the feature's API routes stay mounted.
    _page_whitelist = _enabled_pages
    if _page_whitelist is None:
        _page_whitelist = _config_page_whitelist(_builtin_pages)

    # A built-in page added by an earlier create_app() in this process must
    # not outlive the policy that now disables or hides it. App pages are kept.
    for _pid in list(_builtin_page_ids):
        if _pid in _custom_page_ids:
            continue
        if _pid not in _contributed or (
            _page_whitelist is not None and _pid not in _page_whitelist
        ):
            _pages.pop(_pid, None)

    for p in _builtin_pages:
        if p["id"] in _pages:  # user already overrode this page
            continue
        # If whitelist is set, skip pages not in the whitelist
        if _page_whitelist is not None and p["id"] not in _page_whitelist:
            continue
        _pages[p["id"]] = p
    _builtin_page_ids.clear()
    _builtin_page_ids.update(
        pid for pid in _contributed if pid in _pages and pid not in _custom_page_ids
    )
    if _enabled_pages:
        _known = (
            _contributed
            | set(_pages)
            | {s.id for s in _plugin_registry.shell_pages(None)}
            | {s.id for s in _plugin_registry.pages(restricted=False)}
            | {
                (m.get("page") or {}).get("id") or ""
                for m in _discover_all_dashboard_folders()
            }
        )
        for _pid in _unknown_set_pages_ids(_known):
            logging.getLogger(__name__).warning(
                "set_pages() names %r, but no page has that id (`aiui pages ids` lists them)",
                _pid,
            )

    # Always mount built-in frontend plugins and assets BEFORE catch-all /
    _package_frontend_dir = Path(__file__).parent / "templates" / "frontend"
    _frontend_dir = _frontend_templates_dir()
    # Hand-written plugins/ ship with the package; an AIUI_TEMPLATES_DIR build
    # copy only replaces them if it carries its own plugins/ directory.
    _plugins_dir = _frontend_dir / "plugins"
    if not _plugins_dir.is_dir():
        _plugins_dir = _package_frontend_dir / "plugins"
    # static_dir/plugins overrides per file: a stale docs build (./aiui from
    # `aiui build`) has no dashboard.js, so missing files fall back (#424).
    _base_plugins_dir = _plugins_dir
    if static_dir and (Path(static_dir) / "plugins").is_dir():
        _plugins_dir = Path(static_dir) / "plugins"
    _assets_dir = _frontend_dir / "assets"
    if not _assets_dir.is_dir() and _frontend_dir != _package_frontend_dir:
        logging.getLogger(__name__).warning(
            "AIUI_TEMPLATES_DIR=%s has no assets/ directory; /assets will not be served",
            _frontend_dir,
        )

    # Dynamic plugins.json route — MUST come before static /plugins mount
    # so the dynamic endpoint takes priority over the static file.
    routes.append(Route("/plugins/plugins.json", _plugins_config, methods=["GET"]))

    # User-provided custom JS via aiui.set_custom_js(). Always register so that
    # it returns 404 when unset (tests rely on this) and serves content otherwise.
    routes.append(Route("/custom.js", _serve_custom_js, methods=["GET"]))

    # Static code is sent gzip-compressed (the bundle budgets are gzip
    # sizes; uncompressed the chat chunk alone is ~450 KB).
    if _plugins_dir.exists():
        _plugins_app = CachedGzipStaticFiles(directory=str(_plugins_dir))
        if _plugins_dir != _base_plugins_dir and _base_plugins_dir.is_dir():
            _plugins_app.all_directories.append(str(_base_plugins_dir))
        routes.append(Mount("/plugins", app=gzip_static(_plugins_app)))
    if _assets_dir.exists():
        _assets_app = _AssetStaticFiles(directory=str(_assets_dir), frontend_dir=_frontend_dir)
        # A built docs site links its own /assets/theme.css: look there second.
        _site_assets = Path(static_dir) / "assets" if static_dir else None
        if _site_assets is not None and _site_assets.is_dir() and _site_assets != _assets_dir:
            _assets_app.all_directories.append(str(_site_assets))
        routes.append(Mount("/assets", app=gzip_static(_assets_app)))

    # Add static file serving if static_dir provided (catch-all, must be last)
    # Wrap StaticFiles so WebSocket requests don't crash with AssertionError
    # (StaticFiles only handles HTTP, not WebSocket scope types)
    if static_dir and static_dir.exists():
        # For non-docs styles, always serve _build_html for root "/" instead
        # of the static index.html.  The static index.html includes React but
        # NOT plugin-loader.js, which breaks dashboard/chat/agents/playground.
        if _effective_style != "docs":
            routes.append(Route("/", _serve_index, methods=["GET"]))

        _static_app = NoCacheStaticFiles(directory=str(static_dir), html=True)
        _static_root = Path(static_dir).resolve()

        def _inside_static_root(candidate: Path) -> Path | None:
            """Resolve ``candidate`` and return it only if it stays in static_dir.

            The request path is attacker-controlled (uvicorn decodes ``%2f``
            to ``/`` before the app sees it), so every lookup must be
            contained, as StaticFiles.lookup_path does.
            """
            try:
                resolved = candidate.resolve()
            except (OSError, RuntimeError, ValueError):
                return None
            if resolved == _static_root or resolved.is_relative_to(_static_root):
                return resolved
            return None

        async def _serve_static_file(scope, receive, send, file_path: Path, media_type: str | None = None):
            from starlette.responses import FileResponse

            if file_path.suffix.lower() == ".html" and _bearer_auth_static(require_auth):
                # Under bearer-token auth a page is the app shell only: its
                # body comes from the .md the app fetches with credentials.
                from praisonaiui.http_guard import strip_page_content

                text = strip_page_content(file_path.read_text(encoding="utf-8"))
                await HTMLResponse(text, headers={"Cache-Control": "no-store"})(scope, receive, send)
                return
            response = FileResponse(
                str(file_path),
                media_type=media_type,
                stat_result=os.stat(file_path),
                headers={"Cache-Control": "no-cache"},
            )
            response = await gzip_file_response(response, scope)
            await response(scope, receive, send)

        async def _http_only_static(scope, receive, send):
            if scope["type"] != "http":
                # Reject non-HTTP (WebSocket) gracefully instead of crashing
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                return

            request_path = scope.get("path", "")
            rel = request_path.lstrip("/")
            if not rel:
                root_index = _inside_static_root(_static_root / "index.html")
                if root_index is not None and root_index.is_file():
                    await _serve_static_file(scope, receive, send, root_index, media_type="text/html")
                    return
            if rel:
                exact = _inside_static_root(_static_root / rel)
                if exact is not None and exact.is_file():
                    await _serve_static_file(scope, receive, send, exact)
                    return
                if not request_path.endswith("/"):
                    html_path = _inside_static_root(_static_root / f"{rel}.html")
                    if html_path is not None and html_path.is_file():
                        await _serve_static_file(scope, receive, send, html_path, media_type="text/html")
                        return
                if exact is not None and exact.is_dir():
                    index = _inside_static_root(exact / "index.html")
                    if index is not None and index.is_file():
                        await _serve_static_file(scope, receive, send, index, media_type="text/html")
                        return

            # Try StaticFiles; on 404, fall back to SPA index
            # (paths like /chat, /memory don't have static files but need
            # the SPA shell so JS routing can take over).
            response_started = False
            response_status = 0
            response_headers = []
            response_body = b""

            async def _capture_send(message):
                nonlocal response_started, response_status, response_headers, response_body
                if message["type"] == "http.response.start":
                    response_status = message.get("status", 200)
                    response_headers = message.get("headers", [])
                    response_started = True
                elif message["type"] == "http.response.body":
                    response_body += message.get("body", b"")

            try:
                await _static_app(scope, receive, _capture_send)
            except Exception:
                response_status = 404

            if response_status == 404:
                request_path = scope.get("path", "")
                if request_path.startswith("/api/"):
                    # Never serve the SPA HTML shell for unmatched API paths.
                    response = JSONResponse(
                        {"error": "Not Found", "path": request_path},
                        status_code=404,
                    )
                    await response(scope, receive, send)
                    return
                # SPA fallback — serve the generated index page
                from starlette.responses import HTMLResponse

                style = _effective_style  # Single source of truth
                html_content = _build_html(style, Request(scope))
                response = HTMLResponse(html_content)
                await response(scope, receive, send)
            else:
                # Forward the captured response as-is
                await send(
                    {
                        "type": "http.response.start",
                        "status": response_status,
                        "headers": response_headers,
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": response_body,
                    }
                )

        # Compressed like `aiui serve` (the SPA fallback HTML too).
        _static_entry = gzip_static(_http_only_static)
        routes.append(Mount("/", app=_static_entry))
    else:
        # No static_dir — serve SDK-generated HTML (dashboard, chat, etc.)
        routes.append(Route("/", _serve_index, methods=["GET"]))
        # Catch-all for SPA path-based routing (e.g. /chat, /memory, /knowledge)
        routes.append(Route("/{path:path}", _serve_index, methods=["GET"]))

    # The surface a logged-out browser needs (see http_guard.is_public_http):
    # the HTML shell for page navigations and the share-link viewer.
    from praisonaiui.http_guard import NavigationRoute, mark_public, static_dir_public_predicate

    mark_public(_serve_index)
    mark_public(view_shared_thread_handler)
    _page_host: Any = _serve_index
    if static_dir and static_dir.exists():
        # Public: code, styles, fonts, images and the shell; content needs credentials.
        _static_public = static_dir_public_predicate(_static_root)
        mark_public(_http_only_static, when=_static_public)
        _page_host = mark_public(_static_entry, when=_static_public)
    # First: a browser opening /<page id> gets the page even where a JSON API
    # shares the path (GET /agents, /sessions); fetch() keeps getting JSON.
    routes.insert(
        0,
        NavigationRoute(
            _is_page_navigation,
            _page_host,
            request_response(_serve_index) if _page_host is _serve_index else _page_host,
        ),
    )

    from praisonaiui.http_guard import json_exception_handlers

    app = Starlette(
        routes=routes,
        middleware=middleware,
        lifespan=_lifespan_handler,
        exception_handlers=json_exception_handlers(),  # malformed JSON: 400
    )

    return app


def _bearer_auth_static(require_auth: bool) -> bool:
    """True when static_dir pages are served without their content.

    AUTH_ENFORCE and ``require_auth`` take credentials only as an
    ``Authorization`` header, which a page navigation cannot send, so pages
    stay public as shells and their content needs credentials (R8).
    """
    if os.environ.get("AIUI_PUBLIC_STATIC_DIR", "").strip().lower() in ("1", "true", "yes"):
        return False
    return bool(require_auth) or os.environ.get("AUTH_ENFORCE", "").lower() in ("true", "1", "yes")

