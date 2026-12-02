"""MCP servers: the ``mcp:`` config, what users may add, and the ``/api/mcp/*`` routes.

Owned by the ``builtin.mcp`` catalog record (its ``host_routes``), so turning
the built-in off unmounts the routes and skips the startup connections.

* ``mcp.servers`` are connected in the background at startup. Their
  ``headers`` and ``env`` (``${NAME}`` reads an environment variable) stay on
  the server: API responses mask them and log lines redact them.
* ``mcp.allow.urls`` / ``mcp.allow.commands`` decide what a user may add from
  the UI. Both are empty by default, so nothing can be added until an admin
  says so. A wildcard URL pattern never reaches a private or loopback address.
* ``mcp.enabled: false`` turns MCP off.

The MCP SDK is imported only when a server connects (``features/mcp.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import hashlib
import hmac
import html
import ipaddress
import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import parse_qsl, urlsplit

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from praisonaiui.http_guard import install_secret_redaction, redact_secrets, register_secret
from praisonaiui.schema.models import McpConfig

logger = logging.getLogger(__name__)

# Loggers that may print a server URL, header or error (filters do not inherit).
_LOGGERS = (__name__, "praisonaiui.features.mcp", "httpx", "httpx2") + tuple(
    f"mcp.client.{name}" for name in ("streamable_http", "sse", "stdio")
)
_INSTALL_HINT = "MCP feature not installed. Install with: pip install 'aiui[mcp]'"
_DEFAULT_PORT = {"http": 80, "https": 443}
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# Older switch: any stdio command from the UI (same as allow.commands: ["*"]).
_LEGACY_STDIO_ENV = "PRAISONAIUI_ALLOW_REMOTE_MCP_STDIO"

_settings = McpConfig()
_declared: dict[str, dict[str, Any]] = {}  # name -> connect config, ${VAR} expanded
_startup_task: Optional[asyncio.Task] = None

_OAUTH_STATE_TTL = 600.0
_OAUTH_STATE_MAX = 128


@dataclass
class _PendingOAuth:
    pending: Any
    name: str
    cfg: dict[str, Any]
    user_id: Optional[str]
    created_at: float


_pending_oauth: dict[str, _PendingOAuth] = {}


class Refused(Exception):
    """A connect request the policy turns down (HTTP *status*)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ── Config ───────────────────────────────────────────────────────────


def _expand(value: str, *, secret: bool = False) -> str:
    def sub(match: re.Match) -> str:
        found = os.environ.get(match.group(1))
        if found is None:
            logger.warning("mcp: environment variable %s is not set", match.group(1))
            return ""
        register_secret(found)
        return found

    out = _VAR.sub(sub, value)
    if secret:
        register_secret(out)
    return out


def configure(section: Any) -> McpConfig:
    """Apply an ``mcp:`` section. An invalid one turns MCP off (fail closed)."""
    global _settings
    try:
        settings = McpConfig.model_validate(section or {})
    except ValidationError as exc:
        # include_input=False: the input may hold a header token.
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_input=False)
        )
        logger.error("mcp: the config is invalid, MCP is off until it is fixed: %s", problems)
        settings = McpConfig(enabled=False)
    _settings = settings
    _declared.clear()
    _pending_oauth.clear()
    for name, server in settings.servers.items():
        cfg: dict[str, Any] = {"name": name}
        if server.transport:
            cfg["transport"] = server.transport
        if server.url:
            cfg["url"] = _expand(server.url)
        if server.command:
            cfg["command"] = server.command
            cfg["args"] = [_expand(a) for a in server.args]
        if server.env:
            cfg["env"] = {k: _expand(v, secret=True) for k, v in server.env.items()}
        if server.headers:
            cfg["headers"] = {k: _expand(v, secret=True) for k, v in server.headers.items()}
        if server.oauth:
            if isinstance(server.oauth, dict):
                oauth_cfg = dict(server.oauth)
                if isinstance(oauth_cfg.get("client_secret"), str):
                    oauth_cfg["client_secret"] = _expand(oauth_cfg["client_secret"], secret=True)
                cfg["oauth"] = oauth_cfg
            else:
                cfg["oauth"] = True
        _declared[name] = cfg
    return settings


def settings() -> McpConfig:
    return _settings


def _config_section() -> Any:
    """``mcp:`` of the config ``create_app`` got, else of the data-dir config.yaml."""
    app_config = getattr(sys.modules.get("praisonaiui.server"), "_config_cache", None)
    if isinstance(app_config, dict) and "mcp" in app_config:
        return app_config["mcp"]
    try:
        from praisonaiui.config_store import get_config_store

        return get_config_store().get_section("mcp")
    except Exception:  # noqa: BLE001 - no data-dir config: defaults
        return None


# ── What users may add ───────────────────────────────────────────────


def _pattern(raw: str) -> tuple[Optional[str], str, Optional[int], str]:
    """``(scheme, host glob, port, path)`` of an allow.urls entry."""
    scheme, _, rest = raw.strip().rpartition("://")
    hostport, slash, path = rest.partition("/")
    host, _, port = hostport.partition(":")
    return (scheme.lower() or None), host.lower(), (int(port) if port else None), slash + path


def _path_ok(path: str, allowed: str) -> bool:
    if allowed in ("", "/", "/*"):
        return True
    if allowed.endswith("*"):
        return path.startswith(allowed[:-1])
    base = allowed.rstrip("/")
    return path == base or path.startswith(base + "/")


def match_url(url: str, patterns: list[str]) -> Optional[str]:
    """The ``allow.urls`` entry that admits *url*, or None.

    An entry is ``*`` (any host), a host (``mcp.example.com``, ``*.example.com``)
    or a URL whose path is a prefix (``https://example.com/mcp/``). The host is
    matched on its own, so ``*`` in it can never swallow a path or a query.
    Without a port the scheme's default port is required.
    """
    parts = urlsplit(url)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if scheme not in _DEFAULT_PORT or not host:
        return None
    try:
        port = parts.port or _DEFAULT_PORT[scheme]
    except ValueError:
        return None
    for raw in patterns:
        if raw.strip() == "*":
            return raw
        try:
            p_scheme, p_host, p_port, p_path = _pattern(raw)
        except ValueError:
            continue
        if p_scheme is not None and p_scheme != scheme:
            continue
        if p_port is None:
            p_port = _DEFAULT_PORT.get(p_scheme or scheme)
        if p_port == port and fnmatch.fnmatchcase(host, p_host) and _path_ok(parts.path, p_path):
            return raw
    return None


async def _public_host(host: str) -> bool:
    """True when every address *host* resolves to is a public one."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        return False
    addresses = {info[4][0].split("%", 1)[0] for info in infos}
    return bool(addresses) and all(ipaddress.ip_address(a).is_global for a in addresses)


def command_allowed(command: str) -> bool:
    """A stdio executable a user may start: listed exactly in allow.commands."""
    allowed = _settings.allow.commands
    if "*" in allowed:
        return True
    if os.environ.get(_LEGACY_STDIO_ENV, "").lower() in ("true", "1", "yes"):
        logger.warning("%s is set: any stdio command may be started from the UI", _LEGACY_STDIO_ENV)
        return True
    return command in allowed


def _strings(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise Refused(400, f"'{field}' must be a list of strings")
    return value


def _catalog_entries() -> list[Any]:
    """Official remote MCP connector catalog from ``praisonai-mcp``, if installed."""
    try:
        from praisonai_mcp.connect.connectors_catalog import list_connectors

        return list(list_connectors())
    except ImportError:
        return []


def _catalog_entry(name: str) -> Any:
    key = (name or "").strip().lower()
    for entry in _catalog_entries():
        if entry.id == key:
            return entry
    return None


def _catalog_entry_by_url(url: str) -> Any:
    target = (url or "").strip()
    for entry in _catalog_entries():
        if entry.url == target:
            return entry
    return None


def _url_allowed_by_catalog(url: str) -> bool:
    return bool(_settings.allow.catalog and _catalog_entry_by_url(url) is not None)


def _request_user(request: Request) -> Optional[str]:
    try:
        from praisonaiui.auth import request_user

        return request_user(request.scope)
    except Exception:  # noqa: BLE001 - auth module optional in tests
        return None


def _auth_storage_for(user_id: Optional[str]) -> Any:
    """Return per-user MCPAuthStorage when authenticated, else shared local storage."""
    from praisonaiagents.mcp.mcp_auth_storage import MCPAuthStorage

    if user_id:
        from praisonaiui.config_store import _get_default_config_dir

        digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:24]
        auth_dir = _get_default_config_dir() / "mcp-auth"
        auth_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(auth_dir, 0o700)
        return MCPAuthStorage(filepath=str(auth_dir / f"{digest}.json"))
    return MCPAuthStorage()


def _has_valid_oauth_token(name: str, url: str, user_id: Optional[str]) -> bool:
    if not url:
        return False
    try:
        storage = _auth_storage_for(user_id)
        entry = storage.get_for_url(name, url)
        if not entry or not entry.get("tokens"):
            return False
        return not storage.is_token_expired(name)
    except Exception:  # noqa: BLE001
        return False


def _prune_pending_oauth(now: Optional[float] = None) -> None:
    now = time.monotonic() if now is None else now
    expired = [k for k, v in _pending_oauth.items() if now - v.created_at > _OAUTH_STATE_TTL]
    for k in expired:
        _pending_oauth.pop(k, None)
    while len(_pending_oauth) >= _OAUTH_STATE_MAX:
        oldest = min(_pending_oauth, key=lambda k: _pending_oauth[k].created_at)
        _pending_oauth.pop(oldest, None)


def _parse_manual_code(raw: str, expected_state: str) -> str:
    """Delegate to ``praisonaiagents`` manual callback parser, with a stdlib fallback."""
    try:
        from praisonaiagents.mcp.mcp_oauth_callback import parse_manual_callback

        return parse_manual_callback(raw, expected_state=expected_state)
    except ImportError:
        pass
    value = (raw or "").strip().strip("'\"")
    if not value:
        raise ValueError("Empty authorization code or callback URL.")
    if value.startswith(("http://", "https://")) or ("?" in value and ("code=" in value or "error=" in value)):
        query = urlsplit(value).query if "://" in value else value.split("?", 1)[-1]
        params = dict(parse_qsl(query, keep_blank_values=True))
        if params.get("error"):
            desc = params.get("error_description") or ""
            raise RuntimeError(f"OAuth authorization failed: {params['error']}{f': {desc}' if desc else ''}")
        if params.get("state") and not hmac.compare_digest(params["state"], expected_state):
            raise ValueError("OAuth state mismatch.")
        code = (params.get("code") or "").strip()
        if not code:
            raise ValueError("Callback URL does not contain an authorization code.")
        return code
    return value


def _oauth_popup_html(ok: bool, name: str, detail: str = "") -> str:
    from praisonaiui.utils import json_for_html

    payload = json_for_html({"type": "aiui:mcp-oauth", "ok": ok, "name": name, "error": detail})
    title = "Connected" if ok else "Authentication failed"
    message = detail or (f"{name} is connected. You can close this window." if ok else "Please try again.")
    accent = "#16a34a" if ok else "#dc2626"
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>PraisonAIUI — {html.escape(title)}</title>"
        "<style>body{font-family:system-ui,-apple-system,sans-serif;display:flex;"
        "align-items:center;justify-content:center;min-height:100vh;margin:0;"
        "background:#0a0a0a;color:#f5f5f5}.card{max-width:420px;padding:28px;"
        "border-radius:12px;border:1px solid #262626;background:#141414;"
        f"text-align:center}}h1{{margin:0 0 10px;font-size:18px;color:{accent}}}"
        "p{margin:0;font-size:14px;color:#a3a3a3;line-height:1.5}</style></head>"
        f"<body><div class='card'><h1>{html.escape(title)}</h1>"
        f"<p>{html.escape(message)}</p></div>"
        "<script>(function(){try{if(window.opener){"
        f"window.opener.postMessage({payload},window.location.origin);"
        "}}catch(e){}setTimeout(function(){try{window.close();}catch(e){}},600);})();</script>"
        "</body></html>"
    )


async def user_server(name: str, body: dict) -> dict[str, Any]:
    """The connect config for a server a user adds, or :class:`Refused`."""
    cfg: dict[str, Any] = {"name": name}
    transport = body.get("transport") or body.get("type")
    if transport:
        cfg["transport"] = str(transport)
    if body.get("command") and body.get("url"):
        raise Refused(400, "Give either 'command' or 'url', not both")
    if "command" in body:
        command = body.get("command")
        if not isinstance(command, str) or not command.strip():
            raise Refused(400, "'command' must be a non-empty string")
        if body.get("env"):
            raise Refused(403, "'env' can only be set for servers declared in the mcp config")
        if not command_allowed(command):
            raise Refused(
                403,
                f"Starting '{command}' from the UI is not allowed. "
                f"Declare the server under mcp.servers, or add it to mcp.allow.commands.",
            )
        cfg.update(command=command, args=_strings(body.get("args") or [], "args"))
    else:
        url = body.get("url")
        if not isinstance(url, str) or not url.strip():
            raise Refused(400, "'url' must be a non-empty string")
        headers = body.get("headers") or {}
        if not isinstance(headers, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
        ):
            raise Refused(400, "'headers' must map names to strings")
        from praisonaiui.features.mcp import url_label

        catalog_ok = _url_allowed_by_catalog(url)
        matched = None if catalog_ok else match_url(url, _settings.allow.urls)
        if not catalog_ok and matched is None:
            raise Refused(403, f"{url_label(url)} is not in mcp.allow.urls")
        if matched is not None:
            host = (urlsplit(url).hostname or "").lower()
            if (matched.strip() == "*" or "*" in _pattern(matched)[1]) and not await _public_host(host):
                raise Refused(
                    403,
                    f"{host} is not a public address. Name the host in mcp.allow.urls to allow it.",
                )
        for value in headers.values():
            register_secret(value)
        cfg.update(url=url, headers=headers)
        if body.get("oauth") is True:
            cfg["oauth"] = True
    try:
        from praisonaiui.features.mcp import select_transport

        select_transport(cfg)
    except ValueError as exc:
        raise Refused(400, str(exc)) from None
    return cfg


# ── Responses: secrets never leave the server ────────────────────────


def _masked_url(url: str) -> str:
    parts = urlsplit(url)
    netloc = parts.hostname or ""
    if parts.port:
        netloc += f":{parts.port}"
    query = "&".join(f"{k}=***" for k, _ in parse_qsl(parts.query, keep_blank_values=True))
    return redact_secrets(f"{parts.scheme}://{netloc}{parts.path}") + (f"?{query}" if query else "")


def public_view(server: Any) -> dict[str, Any]:
    """A server as browsers see it: header and env values masked, URL credentials dropped."""
    data = server.connection_data or {}
    conn: dict[str, Any] = {}
    if data.get("transport") or data.get("type"):
        conn["transport"] = data.get("transport") or data.get("type")
    if data.get("url"):
        conn["url"] = _masked_url(str(data["url"]))
    if data.get("command"):
        conn["command"] = data["command"]
        conn["args"] = [redact_secrets(str(a)) for a in data.get("args") or []]
    for key in ("headers", "env"):
        if isinstance(data.get(key), dict) and data[key]:
            conn[key] = {k: "***" for k in data[key]}
    return {
        "name": server.name,
        "transport": server.transport.value,
        "status": server.status.value,
        "source": "config" if server.name in _declared else "user",
        "oauth": bool(data.get("oauth")),
        "tools": [
            {"name": t.name, "description": t.description, "input_schema": t.input_schema}
            for t in server.tools
        ],
        "last_error": redact_secrets(server.last_error) if server.last_error else None,
        "connection_data": conn,
    }


# ── Routes ───────────────────────────────────────────────────────────


async def api_mcp_servers(request: Request) -> JSONResponse:
    """GET /api/mcp/servers — List all MCP servers with their status."""
    from praisonaiui.features.mcp import list_mcp_servers

    servers = await list_mcp_servers()
    return JSONResponse(
        {
            "servers": [public_view(s) for s in servers],
            "enabled": _settings.enabled,
            "allow": {
                "urls": list(_settings.allow.urls),
                "commands": list(_settings.allow.commands),
                "catalog": bool(_settings.allow.catalog),
            },
        }
    )


async def api_mcp_catalog(request: Request) -> JSONResponse:
    """GET /api/mcp/catalog — Official remote MCP connectors and their auth/connect status."""
    from praisonaiui.features.mcp import list_mcp_servers

    user_id = _request_user(request)
    servers = {s.name: s for s in await list_mcp_servers()}
    connectors = []
    for entry in _catalog_entries():
        declared = entry.id in _declared
        allowed = (
            declared
            or bool(_settings.allow.catalog)
            or match_url(entry.url, _settings.allow.urls) is not None
        )
        srv = servers.get(entry.id)
        connectors.append(
            {
                "id": entry.id,
                "label": entry.label,
                "url": entry.url,
                "oauth": bool(entry.oauth),
                "docs_url": entry.docs_url,
                "allowed": allowed,
                "connected": bool(srv and srv.status.value == "connected"),
                "authenticated": _has_valid_oauth_token(entry.id, entry.url, user_id)
                if entry.oauth
                else False,
            }
        )
    return JSONResponse(
        {
            "enabled": _settings.enabled,
            "allow_catalog": bool(_settings.allow.catalog),
            "connectors": connectors,
        }
    )


async def _resolve_oauth_target(body: dict) -> tuple[str, dict[str, Any]]:
    """Resolve and policy-check the target server config for OAuth."""
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise Refused(400, "Missing required field: name")
    name = name.strip()
    has_url = bool(body.get("url"))

    if name in _declared:
        cfg = dict(_declared[name])
        if not cfg.get("url"):
            raise Refused(400, f"'{name}' is a stdio server; OAuth is only for remote HTTP servers")
        cfg.setdefault("oauth", True)
        return name, cfg

    if not has_url:
        entry = _catalog_entry(name)
        if entry is None:
            raise Refused(400, f"Unknown connector '{name}'; pass 'url' to connect a custom server")
        body = {**body, "url": entry.url, "oauth": True}

    cfg = await user_server(name, {**body, "oauth": True})
    return name, cfg


async def api_mcp_oauth_start(request: Request) -> JSONResponse:
    """POST /api/mcp/oauth/start — Begin two-phase OAuth 2.1 PKCE for an MCP server."""
    if not _settings.enabled:
        return JSONResponse({"error": "MCP is turned off (mcp.enabled: false)"}, status_code=403)
    body = await request.json()
    mode = str(body.get("mode") or "web").strip().lower()
    if mode not in ("web", "manual"):
        return JSONResponse({"error": "mode must be 'web' or 'manual'"}, status_code=400)
    try:
        name, cfg = await _resolve_oauth_target(body)
    except Refused as refused:
        return JSONResponse({"error": refused.message}, status_code=refused.status)

    user_id = _request_user(request)
    try:
        from praisonaiagents.mcp.mcp_oauth_callback import get_redirect_url
        from praisonaiagents.mcp.oauth_provider import MCPOAuthProvider
    except ImportError:
        return JSONResponse(
            {"error": "OAuth requires praisonaiagents. Install with: pip install praisonaiagents"},
            status_code=400,
        )

    # Never accept an arbitrary client-supplied redirect_uri (open-redirect/code-theft risk).
    if mode == "manual":
        redirect_uri = (
            (os.environ.get("PRAISONAI_MCP_OAUTH_REDIRECT_URI") or "").strip()
            or get_redirect_url()
        )
    else:
        redirect_uri = f"{str(request.base_url).rstrip('/')}/api/mcp/oauth/callback"

    cimd = (os.environ.get("PRAISONAI_MCP_OAUTH_CLIENT_METADATA_URL") or "").strip() or None
    storage = _auth_storage_for(user_id)
    oauth_cfg = cfg.get("oauth")
    if isinstance(oauth_cfg, dict) and oauth_cfg.get("client_id"):
        existing = storage.get_for_url(name, cfg["url"]) or {}
        if not (existing.get("client_info") or {}).get("client_id"):
            cinfo = {"client_id": oauth_cfg["client_id"]}
            if oauth_cfg.get("client_secret"):
                cinfo["client_secret"] = oauth_cfg["client_secret"]
            storage.set_client_info(name, cinfo, server_url=cfg["url"])

    provider = MCPOAuthProvider(
        mcp_name=name,
        server_url=cfg["url"],
        storage=storage,
        open_browser=False,
        redirect_uri=redirect_uri,
        client_metadata_url=cimd,
    )
    if not hasattr(provider, "begin_auth"):
        return JSONResponse(
            {"error": "Installed praisonaiagents does not support two-phase web OAuth; upgrade praisonaiagents"},
            status_code=400,
        )
    try:
        pending = await asyncio.to_thread(provider.begin_auth, redirect_uri=redirect_uri)
    except Exception as exc:  # noqa: BLE001
        logger.exception("MCP OAuth start failed for %s", name)
        return JSONResponse({"error": redact_secrets(str(exc))}, status_code=400)

    _prune_pending_oauth()
    _pending_oauth[pending.state] = _PendingOAuth(
        pending=pending,
        name=name,
        cfg=cfg,
        user_id=user_id,
        created_at=time.monotonic(),
    )
    return JSONResponse(
        {
            "name": name,
            "auth_url": pending.auth_url,
            "state": pending.state,
            "mode": mode,
            "redirect_uri": pending.redirect_uri,
        }
    )


async def _complete_oauth(entry: _PendingOAuth, code: str, state: str, user_id: Optional[str]):
    from praisonaiagents.mcp.oauth_provider import MCPOAuthProvider

    from praisonaiui.features.mcp import connect_mcp_server

    storage = _auth_storage_for(user_id)
    provider = MCPOAuthProvider(
        mcp_name=entry.name,
        server_url=entry.cfg["url"],
        storage=storage,
        open_browser=False,
        redirect_uri=entry.pending.redirect_uri,
    )
    await asyncio.to_thread(provider.finish_auth, entry.pending, code, state)
    cfg = {**entry.cfg, "_auth_storage": storage}
    return await connect_mcp_server(cfg)


async def api_mcp_oauth_callback(request: Request) -> HTMLResponse:
    """GET /api/mcp/oauth/callback — Complete browser-redirect OAuth and notify opener."""
    state = (request.query_params.get("state") or "").strip()
    code = (request.query_params.get("code") or "").strip()
    error = (request.query_params.get("error") or "").strip()
    error_desc = (request.query_params.get("error_description") or "").strip()

    _prune_pending_oauth()
    entry = _pending_oauth.get(state)
    if entry is None:
        return HTMLResponse(_oauth_popup_html(False, "", "Invalid or expired OAuth state."), status_code=400)

    user_id = _request_user(request)
    if entry.user_id != user_id:
        return HTMLResponse(
            _oauth_popup_html(False, entry.name, "Session mismatch; please restart sign-in."),
            status_code=403,
        )

    _pending_oauth.pop(state, None)
    if error:
        detail = f"{error}: {error_desc}" if error_desc else error
        return HTMLResponse(_oauth_popup_html(False, entry.name, detail), status_code=400)
    if not code:
        return HTMLResponse(_oauth_popup_html(False, entry.name, "Missing authorization code."), status_code=400)

    try:
        server = await _complete_oauth(entry, code, state, user_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("MCP OAuth callback failed for %s", entry.name)
        return HTMLResponse(
            _oauth_popup_html(False, entry.name, redact_secrets(str(exc))),
            status_code=400,
        )
    if server.status.value != "connected":
        return HTMLResponse(
            _oauth_popup_html(
                False,
                entry.name,
                redact_secrets(server.last_error or "Connected token saved, but MCP handshake failed."),
            ),
            status_code=502,
        )
    return HTMLResponse(_oauth_popup_html(True, entry.name), status_code=200)


async def api_mcp_oauth_exchange(request: Request) -> JSONResponse:
    """POST /api/mcp/oauth/exchange — Complete OAuth with a pasted code or callback URL."""
    if not _settings.enabled:
        return JSONResponse({"error": "MCP is turned off (mcp.enabled: false)"}, status_code=403)
    body = await request.json()
    state = str(body.get("state") or "").strip()
    raw_code = str(body.get("code") or "").strip()
    if not state or not raw_code:
        return JSONResponse({"error": "Both 'state' and 'code' are required"}, status_code=400)

    _prune_pending_oauth()
    entry = _pending_oauth.get(state)
    if entry is None:
        return JSONResponse({"error": "Invalid or expired OAuth state"}, status_code=400)

    user_id = _request_user(request)
    if entry.user_id != user_id:
        return JSONResponse({"error": "Session mismatch; please restart sign-in"}, status_code=403)

    _pending_oauth.pop(state, None)
    try:
        code = _parse_manual_code(raw_code, expected_state=state)
        server = await _complete_oauth(entry, code, state, user_id)
    except (ValueError, RuntimeError) as exc:
        return JSONResponse({"error": redact_secrets(str(exc))}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        logger.exception("MCP OAuth exchange failed for %s", entry.name)
        return JSONResponse({"error": redact_secrets(str(exc))}, status_code=500)
    return JSONResponse({"server": public_view(server)})


async def api_mcp_connect(request: Request) -> JSONResponse:
    """POST /api/mcp/connect — Connect a declared server by name, or add an allowed one."""
    if not _settings.enabled:
        return JSONResponse({"error": "MCP is turned off (mcp.enabled: false)"}, status_code=403)
    body = await request.json()
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        return JSONResponse({"error": "Missing required field: name"}, status_code=400)
    name = name.strip()
    has_target = "url" in body or "command" in body
    try:
        if name in _declared:
            if has_target:
                raise Refused(
                    409, f"'{name}' is declared in the mcp config; send only its name to reconnect it"
                )
            cfg = dict(_declared[name])
        elif not has_target:
            entry = _catalog_entry(name)
            if entry is not None:
                cfg = await user_server(name, {"url": entry.url, "oauth": bool(entry.oauth)})
            else:
                raise Refused(
                    400, "Either 'command' (for stdio) or 'url' (for Streamable HTTP or SSE) is required"
                )
        else:
            cfg = await user_server(name, body)
    except Refused as refused:
        return JSONResponse({"error": refused.message}, status_code=refused.status)

    user_id = _request_user(request)
    if cfg.get("url"):
        with contextlib.suppress(ImportError):
            cfg["_auth_storage"] = _auth_storage_for(user_id)

    session_id = body.get("session_id") or request.query_params.get("session_id")
    try:
        from praisonaiui.features.mcp import connect_mcp_server

        server = await connect_mcp_server(cfg, session_context={"session_id": session_id})
    except ImportError:
        return JSONResponse({"error": _INSTALL_HINT}, status_code=400)
    except ValueError as exc:
        return JSONResponse({"error": redact_secrets(str(exc))}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        logger.exception("MCP connect failed for %s", name)
        return JSONResponse({"error": redact_secrets(str(exc))}, status_code=500)
    return JSONResponse({"server": public_view(server)})


async def api_mcp_disconnect(request: Request) -> JSONResponse:
    """POST /api/mcp/disconnect/{server_id} — Disconnect an MCP server."""
    from praisonaiui.features.mcp import disconnect_mcp_server

    server_id = request.path_params["server_id"]
    session_id = request.query_params.get("session_id")
    if await disconnect_mcp_server(server_id, session_context={"session_id": session_id}):
        return JSONResponse({"success": True, "message": f"Disconnected from {server_id}"})
    return JSONResponse({"error": f"Server '{server_id}' not found"}, status_code=404)


# ── Startup and shutdown ─────────────────────────────────────────────


async def connect_declared() -> None:
    """Connect every server in ``mcp.servers`` at once; one failure never stops the rest."""
    if not _settings.enabled or not _declared:
        return
    from praisonaiui.features.mcp import connect_mcp_server

    async def one(cfg: dict[str, Any]) -> None:
        try:
            await connect_mcp_server(dict(cfg))
        except Exception:  # noqa: BLE001
            logger.exception("mcp: server %s from the config did not start", cfg["name"])

    await asyncio.gather(*(one(cfg) for cfg in _declared.values()))


def _on_startup() -> None:
    """In the background: a slow server never holds up the app."""
    global _startup_task
    if _settings.enabled and _declared:
        _startup_task = asyncio.get_running_loop().create_task(connect_declared())


async def _on_shutdown() -> None:
    global _startup_task
    task, _startup_task = _startup_task, None
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
    mcp = sys.modules.get("praisonaiui.features.mcp")
    if mcp is not None:
        await mcp.disconnect_all_mcp_servers()


def routes() -> list[Route]:
    """``builtin.mcp``'s routes; also reads the config and registers the lifecycle hooks."""
    configure(_config_section())
    install_secret_redaction(*_LOGGERS)
    from praisonaiui.features.lifecycle import register_shutdown_hook, register_startup_hook

    register_startup_hook(_on_startup)
    register_shutdown_hook(_on_shutdown)
    return [
        Route("/api/mcp/servers", api_mcp_servers, methods=["GET"]),
        Route("/api/mcp/catalog", api_mcp_catalog, methods=["GET"]),
        Route("/api/mcp/connect", api_mcp_connect, methods=["POST"]),
        Route("/api/mcp/disconnect/{server_id}", api_mcp_disconnect, methods=["POST"]),
        Route("/api/mcp/oauth/start", api_mcp_oauth_start, methods=["POST"]),
        Route("/api/mcp/oauth/callback", api_mcp_oauth_callback, methods=["GET"]),
        Route("/api/mcp/oauth/exchange", api_mcp_oauth_exchange, methods=["POST"]),
    ]
