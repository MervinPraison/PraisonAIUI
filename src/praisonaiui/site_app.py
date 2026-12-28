"""Compiled-site ASGI factory (shared by ``aiui serve`` and embedding hosts).

Use :func:`create_site_app` to serve a compiled PraisonAIUI output directory
(produced by ``aiui build``) with the same canonical URLs, base paths,
redirects, ``Accept: text/markdown`` twin responses, cache headers, and
password-protected docs enforcement as ``aiui serve``.

Pass ``mode="static"`` to disable optional live site services (feedback votes,
telemetry, MCP server, Ask AI assistant) while keeping all static delivery
semantics and ``content.docs.auth`` enforcement intact. Pass an explicit
``allow_frame_origin`` (e.g. ``"http://127.0.0.1:8000"``) to allow a CMS or
staging shell on that origin to frame delivered pages safely.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import urlsplit

SiteMode = Literal["full", "static"]

_BASE_META_RE = re.compile(r'<meta name="aiui-base" content="(/[^"]*)"')


def _is_safe_path(requested: Path, root: Path) -> bool:
    """Guard against path traversal: is *requested* inside *root*?"""
    try:
        requested.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def _built_base_path(output: Path) -> str:
    """The base path a build was made for (its ``<meta name="aiui-base">``), or ``""``."""
    try:
        match = _BASE_META_RE.search((output / "index.html").read_text(encoding="utf-8"))
    except OSError:
        return ""
    return match.group(1).rstrip("/") if match else ""


def _under_base(app: Any, base: str):
    """Serve ``app`` under ``base``: ``/`` redirects to ``<base>/``, anything outside is 404."""
    from starlette.responses import PlainTextResponse, RedirectResponse

    async def mounted(scope, receive, send):
        path = scope.get("path", "/")
        if scope["type"] != "http" or path == base or path.startswith(base + "/"):
            if scope["type"] == "http":
                scope = dict(scope, path=path[len(base) :] or "/")
                scope.pop("raw_path", None)
            await app(scope, receive, send)
            return
        response = (
            RedirectResponse(base + "/") if path == "/" else PlainTextResponse("Not Found", 404)
        )
        await response(scope, receive, send)

    return mounted


def _built_redirects(root: Path) -> list[dict[str, Any]]:
    """The ``redirects`` a build wrote to its ``ui-config.json``."""
    try:
        rules = json.loads((root / "ui-config.json").read_text(encoding="utf-8")).get("redirects")
    except (OSError, ValueError, AttributeError):
        return []
    return [r for r in rules or [] if isinstance(r, dict) and "source" in r and "destination" in r]


def _validate_frame_origin(raw: str) -> str:
    """Validate an explicit ``http(s)://host[:port]`` framing origin (rejects ``*`` / injection)."""
    cleaned = raw.strip()
    if not cleaned or cleaned == "*" or any(ch in cleaned for ch in " \t\r\n;,"):
        raise ValueError(
            f"Invalid allow_frame_origin {raw!r}: expected an explicit http(s)://host[:port] origin"
        )
    parts = urlsplit(cleaned)
    if (
        parts.scheme not in ("http", "https")
        or not parts.netloc
        or parts.username
        or parts.password
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError(
            f"Invalid allow_frame_origin {raw!r}: expected an explicit http(s)://host[:port] origin"
        )
    return f"{parts.scheme}://{parts.netloc}"


def _patch_frame_csp(csp_value: str, origin: str) -> str:
    """Replace or append ``frame-ancestors 'self' <origin>`` inside a CSP header."""
    directives = [d.strip() for d in csp_value.split(";") if d.strip()]
    updated: list[str] = []
    replaced = False
    for directive in directives:
        if directive.lower().startswith("frame-ancestors"):
            updated.append(f"frame-ancestors 'self' {origin}")
            replaced = True
        else:
            updated.append(directive)
    if not replaced:
        updated.append(f"frame-ancestors 'self' {origin}")
    return "; ".join(updated)


def _apply_frame_origin(
    headers: list[tuple[bytes, bytes]], origin: str
) -> list[tuple[bytes, bytes]]:
    """Adjust build ``_headers`` so ``origin`` may frame delivered pages without weakening other rules."""
    out: list[tuple[bytes, bytes]] = []
    saw_csp = False
    for name, value in headers:
        low = name.lower()
        if low == b"x-frame-options":
            # X-Frame-Options cannot authorize a cross-origin ancestor; CSP frame-ancestors governs.
            continue
        if low == b"content-security-policy":
            saw_csp = True
            patched = _patch_frame_csp(value.decode("latin-1"), origin).encode("latin-1")
            out.append((name, patched))
            continue
        out.append((name, value))
    if not saw_csp:
        out.append((b"content-security-policy", f"frame-ancestors 'self' {origin}".encode("latin-1")))
    return out


def create_site_app(
    output: Path | str,
    *,
    mode: SiteMode = "full",
    cors_origins: Optional[Sequence[str]] = None,
    allow_frame_origin: Optional[str] = None,
):
    """Build an ASGI app serving a compiled PraisonAIUI site directory.

    Args:
        output: Path to the compiled site directory produced by ``aiui build``.
        mode: ``"full"`` (default, used by ``aiui serve``) enables optional live
            site services (feedback votes, telemetry, MCP server, Ask AI) when
            configured by the build. ``"static"`` disables all optional live
            services while preserving canonical URLs, base paths, redirects,
            ``Accept: text/markdown``, build CSP headers, and ``content.docs.auth``
            password enforcement.
        cors_origins: Optional CORS ``allow_origins`` list for ``GET`` requests.
        allow_frame_origin: Optional explicit ``http(s)://host[:port]`` origin
            allowed to frame delivered pages (updates ``frame-ancestors`` and
            drops ``X-Frame-Options``). Wildcards (``"*"``) are rejected.
    """
    if mode not in ("full", "static"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'full' or 'static'")

    frame_origin = _validate_frame_origin(allow_frame_origin) if allow_frame_origin is not None else None
    cors_list = list(cors_origins) if cors_origins else None

    from starlette.applications import Starlette
    from starlette.exceptions import HTTPException
    from starlette.middleware import Middleware
    from starlette.middleware.cors import CORSMiddleware
    from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse
    from starlette.routing import Mount

    from praisonaiui.compiler import redirects as rd
    from praisonaiui.server import _AssetStaticFiles, gzip_static
    from praisonaiui.static_gzip import NoCacheStaticFiles, gzip_file_response

    root = Path(output).resolve()
    base = _built_base_path(root)

    # Fixed names (index.html, ui-config.json …) change on every build.
    site = NoCacheStaticFiles(directory=str(root), html=True)

    def _link_header(candidate: Path) -> str:
        from praisonaiui.compiler.agent_markdown import markdown_twin

        parts: list[str] = []
        if (root / "llms.txt").is_file():
            parts.append(f'<{base}/llms.txt>; rel="describedby"; type="text/plain"')
        if (root / ".well-known" / "agent-skills" / "index.json").is_file():
            parts.append(f'<{base}/.well-known/agent-skills/index.json>; rel="describedby"; type="application/json"')
        if (root / ".well-known" / "api-catalog").is_file():
            parts.append(f'<{base}/.well-known/api-catalog>; rel="api-catalog"; type="application/linkset+json"')
        try:
            twin = markdown_twin(candidate.read_text(encoding="utf-8"), base)
        except OSError:
            twin = None
        if twin:
            parts.append(f'<{base}{twin}>; rel="alternate"; type="text/markdown"')
        return ", ".join(parts)

    async def _html_file(scope, candidate: Path, *, status_code: int = 200):
        headers = {"Cache-Control": "no-cache", "Vary": "Accept"}
        if status_code == 200:
            link = _link_header(candidate)
            if link:
                headers["Link"] = link
        response = FileResponse(
            str(candidate),
            status_code=status_code,
            media_type="text/html; charset=utf-8",
            stat_result=candidate.stat(),
            headers=headers,
        )
        return await gzip_file_response(response, scope) if status_code == 200 else response

    def markdown_file(scope, rel: str) -> Optional[Path]:
        """A page's agent-ready Markdown when the request's ``Accept`` prefers it."""
        from starlette.datastructures import Headers

        from praisonaiui.compiler.agent_markdown import markdown_twin, prefers_markdown

        if "." in rel.rsplit("/", 1)[-1] or not prefers_markdown(Headers(scope=scope).get("accept", "")):
            return None
        page = root / (f"{rel}.html" if rel else "index.html")
        if not (_is_safe_path(page, root) and page.is_file()):
            return None
        twin = markdown_twin(page.read_text(encoding="utf-8"), base)
        md = root / twin.lstrip("/") if twin else None
        return md if md and _is_safe_path(md, root) and md.is_file() else None

    redirects = _built_redirects(root)
    feedback = mcp = assistant = telemetry = None
    if mode == "full":
        from praisonaiui.docs_assistant import DocsAssistant
        from praisonaiui.docs_feedback import DocsFeedback
        from praisonaiui.docs_mcp import DocsMcp
        from praisonaiui.docs_telemetry import DocsTelemetry

        feedback = DocsFeedback.for_site(root, cors_list)
        mcp = DocsMcp.for_site(root, base, cors_list, feedback)
        assistant = DocsAssistant.for_site(root, base, cors_list)
        # One handler serves ui-config.json with what only a live server adds:
        # the MCP server, Ask AI and where votes go (a static host has none).
        telemetry = DocsTelemetry.for_site(root, cors_list)  # only with content.docs.telemetry: true
        votes = {"docsFeedback": feedback.config_entry(base)} if feedback and feedback.local else {}
        if telemetry:
            votes["docsTelemetry"] = telemetry.config_entry(base)
        if mcp:
            mcp.extra_config.update(votes)
            if assistant:
                mcp.extra_config["assistant"] = assistant.config_entry()
                assistant.patch_config = False
        elif assistant:
            assistant.extra_config.update(votes)
        elif telemetry:
            telemetry.base, telemetry.patch_config, telemetry.extra_config = base, True, votes
        elif votes:
            feedback.base, feedback.patch_config = base, True

    def has_file(rel: str) -> bool:
        names = [rel, f"{rel}.html", f"{rel}/index.html"] if rel else ["index.html"]
        return any(_is_safe_path(root / n, root) and (root / n).is_file() for n in names)

    async def site_app(scope, receive, send):
        if scope["type"] != "http" or (feedback and await feedback.serve(scope, receive, send)):
            return
        if telemetry and await telemetry.serve(scope, receive, send):
            return
        if mcp and await mcp.serve(scope, receive, send):
            return
        path = scope.get("path", "/")
        rel = path.strip("/")
        # redirects: (compiler/redirects.py). An exact rule's file is its stub;
        # a wildcard rule gives way to a file at the path.
        hit = rd.match(redirects, path) if redirects else None
        if hit and (rd.is_exact(hit[0]["source"]) or not has_file(rel)):
            dest = base + hit[1] if rd.is_internal(hit[1]) else hit[1]
            query = scope.get("query_string", b"").decode("latin-1")
            if query and "?" not in dest:
                dest += "?" + query
            code = 301 if hit[0].get("permanent", True) else 302
            await RedirectResponse(dest, status_code=code)(scope, receive, send)
            return
        # RFC 9727 API catalog must be served as application/linkset+json.
        if path == "/.well-known/api-catalog":
            catalog_file = root / ".well-known" / "api-catalog"
            if _is_safe_path(catalog_file, root) and catalog_file.is_file():
                response = FileResponse(
                    str(catalog_file),
                    media_type='application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"; charset=utf-8',
                    stat_result=catalog_file.stat(),
                    headers={"Cache-Control": "no-cache"},
                )
                await (await gzip_file_response(response, scope))(scope, receive, send)
                return
        # `Accept: text/markdown` on a page URL: the page as Markdown (agents).
        md = markdown_file(scope, rel)
        if md:
            try:
                approx_tokens = max(1, len(md.read_text(encoding="utf-8")) // 4)
            except OSError:
                approx_tokens = 1
            headers = {
                "Cache-Control": "no-cache",
                "Vary": "Accept",
                "x-markdown-tokens": str(approx_tokens),
            }
            response = FileResponse(
                str(md), media_type="text/markdown; charset=utf-8", headers=headers
            )
            await (await gzip_file_response(response, scope))(scope, receive, send)
            return
        # Root `/` HTML response gets Vary: Accept and RFC 8288 Link discovery headers.
        if not rel:
            index_page = root / "index.html"
            if _is_safe_path(index_page, root) and index_page.is_file():
                await (await _html_file(scope, index_page))(scope, receive, send)
                return
        # /docs/x is the canonical URL and the build writes docs/x.html beside
        # docs/x/index.html: answer it directly instead of StaticFiles' 307.
        if rel and not path.endswith("/") and "." not in rel.rsplit("/", 1)[-1]:
            page = root / f"{rel}.html"
            if _is_safe_path(page, root) and page.is_file():
                await (await _html_file(scope, page))(scope, receive, send)
                return
        # Agent-friendly HTTP 404 before StaticFiles(html=True) intercepts with 404.html.
        if rel and not has_file(rel):
            from starlette.datastructures import Headers

            from praisonaiui.compiler.agent_markdown import prefers_markdown

            if prefers_markdown(Headers(scope=scope).get("accept", "")):
                md_404 = root / "404.md"
                if _is_safe_path(md_404, root) and md_404.is_file():
                    body = md_404.read_text(encoding="utf-8")
                else:
                    body = (
                        "# 404 — Page Not Found\n\n"
                        f"The requested path `{path}` was not found.\n\n"
                        f"- [Home]({base}/)\n"
                        f"- [LLM index]({base}/llms.txt)\n"
                        f"- [Sitemap]({base}/sitemap.xml)\n"
                    )
                response = PlainTextResponse(
                    body,
                    status_code=404,
                    media_type="text/markdown; charset=utf-8",
                    headers={"Vary": "Accept", "Cache-Control": "no-cache"},
                )
                await response(scope, receive, send)
                return
            html_404 = root / "404.html"
            if "." not in rel.rsplit("/", 1)[-1] and _is_safe_path(html_404, root) and html_404.is_file():
                await (await _html_file(scope, html_404, status_code=404))(scope, receive, send)
                return
        try:
            await site(scope, receive, send)
            return
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        last = path.rstrip("/").rsplit("/", 1)[-1]
        response = PlainTextResponse("Not Found", status_code=404)
        # Bare SPA directories without 404.html keep extensionless fallback to index.html.
        if "." not in last:
            index_page = root / "index.html"
            if _is_safe_path(index_page, root) and index_page.is_file():
                response = await _html_file(scope, index_page)
        await response(scope, receive, send)

    routes = []
    if (root / "assets").is_dir():
        routes.append(
            Mount(
                "/assets",
                app=gzip_static(_AssetStaticFiles(directory=str(root / "assets"), frontend_dir=root)),
            )
        )
    site_gz = gzip_static(site_app)

    async def root_app(scope, receive, send):
        # Ask AI streams events, so it answers before the gzip wrapper.
        if not (assistant and scope["type"] == "http" and await assistant.serve(scope, receive, send)):
            await site_gz(scope, receive, send)

    routes.append(Mount("/", app=root_app))

    middleware = []
    if cors_list:
        middleware.append(
            Middleware(CORSMiddleware, allow_origins=cors_list, allow_methods=["GET"])
        )
    app: Any = Starlette(routes=routes, middleware=middleware)

    # Always enforce password-protected docs, including in mode="static" previews.
    from praisonaiui.docs_auth import DocsAuth

    auth = DocsAuth.for_site(root, base)
    app = auth.wrap(app) if auth else app
    app = _under_base(app, base) if base else app

    from praisonaiui.compiler.csp import site_headers

    extra = list(site_headers(root))
    if frame_origin is not None:
        extra = _apply_frame_origin(extra, frame_origin)
    if not extra:
        return app

    async def with_headers(scope, receive, send):
        async def send_with(message):
            if message["type"] == "http.response.start":
                incoming = list(message.get("headers", []))
                if frame_origin is not None:
                    incoming = [h for h in incoming if h[0].lower() != b"x-frame-options"]
                have = {k.lower() for k, _ in incoming}
                merged = [*incoming, *(h for h in extra if h[0].lower() not in have)]
                message = dict(message, headers=merged)
            await send(message)

        await app(scope, receive, send_with if scope["type"] == "http" else send)

    return with_headers


__all__ = ["SiteMode", "create_site_app"]
