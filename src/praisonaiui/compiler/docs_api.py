"""Built-in public read-only Docs API spec & static MCP discovery files.

When a public, indexable docs build has ``seo.siteUrl`` and no ``content.docs.auth``:

* If the site does not configure its own ``api.openapi``, writes a self-describing
  OpenAPI 3.1.0 specification at ``/openapi.json`` (``security: []``) and an
  RFC 9727 linkset at ``/.well-known/api-catalog`` describing the read-only
  documentation API (``/api/v1/search``, ``/api/v1/pages``, ``/api/v1/page``).
* Unless ``content.docs.mcp: false``, writes static MCP discovery manifests at
  ``/.well-known/mcp/server-card.json``, ``/.well-known/ai-catalog.json``, and
  ``/server.json`` matching the current MCP & AI Catalog schemas.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from praisonaiui.__version__ import __version__
from praisonaiui.compiler import access as docs_access

if TYPE_CHECKING:
    from praisonaiui.compiler.compiler import Compiler

MCP_CARD_SCHEMA = "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
MCP_SERVER_SCHEMA = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


def _slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "docs"


def build_docs_openapi(c: Compiler, site_url: str) -> dict:
    """Self-describing OpenAPI 3.1.0 spec for the public read-only Docs API."""
    title = c.config.site.title
    desc = (
        f"Public, read-only documentation search and retrieval API for {title}. "
        "No authentication, API keys, or OAuth scopes are required. "
        "Stable URL versioning (/api/v1): breaking changes introduce a new major version prefix (/api/v2); "
        "deprecated endpoints emit RFC 9745 Deprecation and RFC 8594 Sunset headers with at least 90 days notice."
    )
    problem_schema = {
        "type": "object",
        "required": ["type", "title", "status", "code", "detail", "resolution"],
        "properties": {
            "type": {"type": "string", "format": "uri", "description": "Problem type URI (RFC 9457)"},
            "title": {"type": "string", "description": "Short human-readable summary"},
            "status": {"type": "integer", "description": "HTTP status code"},
            "code": {"type": "string", "description": "Stable machine-readable error code"},
            "detail": {"type": "string", "description": "Detailed explanation of this error"},
            "resolution": {"type": "string", "description": "Actionable hint to resolve the error"},
        },
    }
    error_response = {
        "description": "Structured RFC 9457 error response",
        "content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/ProblemDetails"}}},
    }
    org = c.config.seo.organization if c.config.seo else None
    info: dict = {
        "title": f"{title} Documentation API",
        "version": "1.0.0",
        "description": desc,
    }
    if org and (org.email or org.contact_url):
        contact: dict = {"name": org.name or title}
        if org.email:
            contact["email"] = org.email
        if org.contact_url:
            contact["url"] = org.contact_url
        info["contact"] = contact

    std_headers = {
        "API-Version": {"$ref": "#/components/headers/API-Version"},
        "RateLimit-Policy": {"$ref": "#/components/headers/RateLimit-Policy"},
        "RateLimit": {"$ref": "#/components/headers/RateLimit"},
        "Link": {"$ref": "#/components/headers/Link"},
        "Deprecation": {"$ref": "#/components/headers/Deprecation"},
        "Sunset": {"$ref": "#/components/headers/Sunset"},
    }
    return {
        "openapi": "3.1.0",
        "info": info,
        "externalDocs": {"description": f"{title} documentation, API versioning, and deprecation policy", "url": f"{site_url}/llms.txt"},
        "servers": [{"url": site_url, "description": f"{title} public documentation"}],
        "security": [],
        "x-api-lifecycle": {
            "status": "stable",
            "current_major_version": "v1",
            "versioning_strategy": "url-path",
            "deprecation_policy": (
                "Breaking changes introduce a new major URL prefix (/api/v2). "
                "Deprecated operations emit RFC 9745 Deprecation and RFC 8594 Sunset headers "
                'with Link rel="successor-version" at least 90 days before removal.'
            ),
            "deprecation_policy_url": f"{site_url}/llms.txt",
        },
        "x-rate-limit-policy": {"limit": 120, "windowSeconds": 60, "scope": "ip"},
        "paths": {
            "/api/v1/search": {
                "get": {
                    "operationId": "searchDocsV1",
                    "summary": f"Search {title} documentation",
                    "description": "Full-text BM25 search across all public documentation pages and headings.",
                    "security": [],
                    "parameters": [
                        {
                            "name": "q",
                            "in": "query",
                            "required": True,
                            "description": "Search query keywords (1-200 characters)",
                            "schema": {"type": "string", "minLength": 1, "maxLength": 200},
                        },
                        {
                            "name": "limit",
                            "in": "query",
                            "required": False,
                            "description": "Maximum number of results to return (default 10, max 50)",
                            "schema": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
                        },
                    ],
                    "responses": {
                        "200": {
                            "description": "Matching documentation pages and sections",
                            "headers": std_headers,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["query", "total", "results"],
                                        "properties": {
                                            "query": {"type": "string"},
                                            "total": {"type": "integer"},
                                            "results": {
                                                "type": "array",
                                                "items": {
                                                    "type": "object",
                                                    "required": ["title", "path", "url", "markdownUrl"],
                                                    "properties": {
                                                        "title": {"type": "string"},
                                                        "heading": {"type": "string"},
                                                        "path": {"type": "string"},
                                                        "url": {"type": "string", "format": "uri"},
                                                        "markdownUrl": {"type": "string", "format": "uri"},
                                                        "snippet": {"type": "string"},
                                                    },
                                                },
                                            },
                                        },
                                    }
                                }
                            },
                        },
                        "400": error_response,
                        "405": error_response,
                    },
                }
            },
            "/api/v1/pages": {
                "get": {
                    "operationId": "listDocPagesV1",
                    "summary": f"List all public {title} documentation pages",
                    "description": "Returns the index of all public documentation pages with titles, paths, descriptions, and Markdown URLs.",
                    "security": [],
                    "responses": {
                        "200": {
                            "description": "Public documentation page list",
                            "headers": std_headers,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["site", "total", "pages"],
                                        "properties": {
                                            "site": {"type": "string"},
                                            "total": {"type": "integer"},
                                            "pages": {
                                                "type": "array",
                                                "items": {
                                                    "type": "object",
                                                    "required": ["title", "path", "url", "markdownUrl"],
                                                    "properties": {
                                                        "title": {"type": "string"},
                                                        "path": {"type": "string"},
                                                        "description": {"type": "string"},
                                                        "url": {"type": "string", "format": "uri"},
                                                        "markdownUrl": {"type": "string", "format": "uri"},
                                                    },
                                                },
                                            },
                                        },
                                    }
                                }
                            },
                        },
                        "405": error_response,
                    },
                }
            },
            "/api/v1/page": {
                "get": {
                    "operationId": "getDocPageV1",
                    "summary": f"Fetch one {title} documentation page as Markdown",
                    "description": "Returns the clean, agent-ready Markdown content and metadata for a single documentation route.",
                    "security": [],
                    "parameters": [
                        {
                            "name": "path",
                            "in": "query",
                            "required": True,
                            "description": "Page route (e.g. /docs/getting-started/quickstart or /)",
                            "schema": {"type": "string", "minLength": 1, "maxLength": 300},
                        }
                    ],
                    "responses": {
                        "200": {
                            "description": "Page metadata and clean Markdown body",
                            "headers": std_headers,
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["path", "url", "markdownUrl", "markdown"],
                                        "properties": {
                                            "path": {"type": "string"},
                                            "url": {"type": "string", "format": "uri"},
                                            "markdownUrl": {"type": "string", "format": "uri"},
                                            "markdown": {"type": "string"},
                                        },
                                    }
                                }
                            },
                        },
                        "400": error_response,
                        "404": error_response,
                        "405": error_response,
                    },
                }
            },
        },
        "components": {
            "schemas": {"ProblemDetails": problem_schema},
            "headers": {
                "API-Version": {"description": "Current major API version (e.g. v1)", "schema": {"type": "string"}},
                "RateLimit-Policy": {"description": "IETF RateLimit-Policy structured field", "schema": {"type": "string"}},
                "RateLimit": {"description": "IETF RateLimit structured field", "schema": {"type": "string"}},
                "Link": {"description": "RFC 8288 discovery links (service-desc, api-catalog, service-doc, deprecation)", "schema": {"type": "string"}},
                "Deprecation": {"description": "RFC 9745 deprecation timestamp (emitted when an operation is deprecated)", "schema": {"type": "string"}},
                "Sunset": {"description": "RFC 8594 HTTP-date when a deprecated version will be removed (at least 90 days notice)", "schema": {"type": "string"}},
            },
        },
    }


def build_docs_api_catalog(site_url: str) -> dict:
    """RFC 9727 API catalog linkset for the built-in read-only Docs API."""
    catalog_url = f"{site_url}/.well-known/api-catalog"
    anchor = f"{site_url}/api/v1"
    return {
        "linkset": [
            {
                "anchor": catalog_url,
                "item": [{"href": anchor}],
                "profile": [{"href": "https://www.rfc-editor.org/info/rfc9727"}],
            },
            {
                "anchor": anchor,
                "service-desc": [
                    {"href": f"{site_url}/openapi.json", "type": "application/vnd.oai.openapi+json"}
                ],
                "service-doc": [{"href": f"{site_url}/", "type": "text/html"}],
            },
        ]
    }


def build_static_mcp_files(c: Compiler, site_url: str) -> dict[str, dict]:
    """Static MCP server-card, AI catalog, and registry server.json payloads."""
    from praisonaiui.docs_mcp import TOOLS

    title = c.config.site.title
    slug = _slug(title)
    host = urlparse(site_url).netloc or "localhost"
    endpoint = f"{site_url}/mcp"
    card_url = f"{site_url}/.well-known/mcp/server-card.json"
    info = {"name": slug, "title": title, "version": __version__}
    desc = f"Read-only search and retrieval for {title} documentation."

    server_card = {
        "$schema": MCP_CARD_SCHEMA,
        **info,
        "description": desc,
        "websiteUrl": f"{site_url}/",
        "protocolVersion": PROTOCOL_VERSIONS[0],
        "serverInfo": info,
        "transport": {"type": "streamable-http", "url": endpoint},
        "remotes": [
            {
                "type": "streamable-http",
                "url": endpoint,
                "supportedProtocolVersions": list(PROTOCOL_VERSIONS),
            }
        ],
        "capabilities": {"tools": {"listChanged": False}},
        "authentication": {"required": False},
        "instructions": (
            f"Read-only access to the {title} documentation. search_docs finds pages and sections, "
            "read_page returns one page as Markdown, list_pages lists every page."
        ),
        "tools": TOOLS,
    }
    ai_catalog = {
        "specVersion": "1.0",
        "entries": [
            {
                "identifier": f"urn:air:{host}:mcp:{slug}",
                "type": "application/mcp-server-card+json",
                "url": card_url,
            }
        ],
    }
    registry_server = {
        "$schema": MCP_SERVER_SCHEMA,
        "name": f"{host}/{slug}",
        "title": f"{title} Docs MCP",
        "description": desc,
        "version": __version__,
        "websiteUrl": f"{site_url}/",
        "remotes": [{"type": "streamable-http", "url": endpoint}],
    }
    return {
        ".well-known/mcp/server-card.json": server_card,
        ".well-known/ai-catalog.json": ai_catalog,
        "server.json": registry_server,
    }


def write_docs_api_files(
    c: Compiler, output_dir: Path, indent: int | None, nav: dict | None = None
) -> list[str]:
    """Emit built-in Docs API OpenAPI/catalog and static MCP discovery files when applicable."""
    site_url = c._site_url()
    has_auth = docs_access.page_rules(c) is not None
    has_pages = nav is None or any(not p.get("noindex") for p in c._collect_nav_pages(nav))
    if c._site_noindex() or not site_url or has_auth or not has_pages:
        return []

    written: list[str] = []
    # Only emit the built-in Docs API OpenAPI/catalog when no user api.openapi specs exist.
    if not c._spec_files and not c._custom_root_file("openapi.json"):
        spec = build_docs_openapi(c, site_url)
        (output_dir / "openapi.json").write_text(
            json.dumps(spec, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        written.append("openapi.json")
        catalog = build_docs_api_catalog(site_url)
        (output_dir / ".well-known").mkdir(exist_ok=True)
        (output_dir / ".well-known" / "api-catalog").write_text(
            json.dumps(catalog, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        written.append(".well-known/api-catalog")
        c._has_docs_api = True

    docs_cfg = c.config.content.docs if c.config.content else None
    if docs_cfg and docs_cfg.mcp is not False:
        for rel, payload in build_static_mcp_files(c, site_url).items():
            target = output_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(payload, indent=indent, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            written.append(rel)
    return written
