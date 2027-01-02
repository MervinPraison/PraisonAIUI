"""Tests for PraisonAIUI technical SEO and Is Agentic (100/100) readiness fixes."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import yaml
from starlette.testclient import TestClient

from praisonaiui.compiler import Compiler, prerender
from praisonaiui.compiler.agent_markdown import negotiate_representation
from praisonaiui.compiler.docs_scanner import DocsScanner
from praisonaiui.http_guard import strip_page_content
from praisonaiui.schema.models import Config
from praisonaiui.site_app import create_site_app


def _tag(html: str, key: str) -> list[str]:
    return re.findall(rf'<meta (?:name|property)="{re.escape(key)}" content="([^"]*)"', html)


def _graph(html: str) -> dict:
    scripts = re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', html)
    assert len(scripts) == 1
    return {node["@type"]: node for node in json.loads(scripts[0])["@graph"]}


def _build_rich_site(
    tmp_path: Path,
    *,
    with_openapi: bool = False,
    with_auth: bool = False,
    trailing_slash: bool = False,
    docs_base: str = "/docs",
) -> tuple[Path, object]:
    docs = tmp_path / "docs"
    (docs / "tutorials").mkdir(parents=True)
    (docs / "guide").mkdir(parents=True)

    (docs / "index.md").write_text(
        """---
title: Acme Docs
description: Fast Python docs and agent UI framework.
layout: home
hero:
  name: Acme Docs
  text: Agent-ready web interfaces in Python
  tagline: Ship streaming chat, canvases, and fast documentation sites with one pip package.
  actions:
    - text: First tutorial
      link: tutorials/01-first-chat.md
features:
  - title: Semantic HTML
    details: Every page renders real headings and prose without JavaScript.
    link: guide/setup.md
    linkText: Setup guide
---

## Quick start

<Steps>
<Step title="Install">
Run `pip install acme` to get started.
</Step>
<Step title="Run">
Start with `acme run`.
</Step>
</Steps>

See the [setup guide](guide/setup.md) and [upstream ADR](https://github.com/acme/repo/blob/main/docs/adr/0001.md).
""",
        encoding="utf-8",
    )
    (docs / "tutorials" / "01-first-chat.md").write_text(
        "---\ntitle: First Chat\ndescription: Build your first agent chat.\n---\n\n"
        "# Different Body H1 Should Demote\n\n"
        "A detailed tutorial with enough body copy for crawlers.\n\n"
        "| Flag | Default |\n|---|---|\n| `--port` | `8000` |\n| `a \\| b` | `c | d` |\n\n"
        "````markdown\n```python\nprint('<script>alert(1)</script>')\n```\n````\n\n"
        "Use `` `inline` `` backticks and [Wiki](https://en.wikipedia.org/wiki/Python_(lang)).\n\n"
        "<ComponentPreview title=\"Demo\">\n[{\"type\": \"metric\", \"label\": \"OK\"}]\n</ComponentPreview>\n\n"
        "<CodeBlock language=\"bash\">pip install acme</CodeBlock>\n\n"
        "- Item one\n- Item two\n\n"
        "1. Step one\n2. Step two\n",
        encoding="utf-8",
    )
    (docs / "guide" / "setup.md").write_text(
        "# Setup <img src=x onerror=alert(1)>\n\n"
        "Safe [**bold link**](https://example.com) and unsafe [xss](javascript:alert(1)).\n\n"
        + ("Detailed documentation paragraph for compression testing. " * 40)
        + "\n",
        encoding="utf-8",
    )
    (docs / "public.md").write_text(
        "---\ntitle: Public Guide\npublic: true\n---\n# Public Guide\n\nOpen to everyone.\n",
        encoding="utf-8",
    )
    (docs / "unlisted.md").write_text("# Unlisted\n\nNot in manual navigation.\n", encoding="utf-8")

    docs_cfg: dict = {"dir": "docs", "nav": {"mode": "manual"}}
    if with_auth:
        docs_cfg["auth"] = {"password": "env:DOCS_PASSWORD"}

    raw_cfg: dict = {
        "site": {
            "title": 'Acme "Docs"',
            "description": "Fast Python docs and agent UI framework.",
            "routeBaseDocs": docs_base,
        },
        "navbar": {
            "primary": {"type": "button", "label": "Quickstart", "href": f"{docs_base}/guide/setup"},
            "links": [{"label": "GitHub", "href": "https://github.com/acme/docs"}],
        },
        "footer": {
            "links": [
                {
                    "header": "Resources",
                    "items": [{"label": "PyPI", "href": "https://pypi.org/project/acme-docs/"}],
                }
            ]
        },
        "seo": {
            "siteUrl": "https://docs.acme.test",
            "siteType": "content",
            "defaultImage": "/icon.svg#dark",
            "ogImages": False,
            "trailingSlash": trailing_slash,
            "contentSignals": {"search": True, "aiInput": True, "aiTrain": True},
            "organization": {
                "name": "Acme Inc",
                "url": "https://acme.test",
                "description": "Acme builds agentic Python tooling.",
                "logo": "/icon.svg",
                "email": "support@acme.test",
                "contactUrl": "/docs/public",
                "address": {"addressCountry": "GB"},
                "sameAs": ["https://github.com/acme/docs", "https://pypi.org/project/acme-docs/"],
            },
        },
        "navigation": {
            "tabs": [
                {
                    "tab": "Docs",
                    "groups": [
                        {
                            "group": "Start",
                            "pages": ["index", "tutorials/01-first-chat", "guide/setup", "public"],
                        }
                    ],
                }
            ]
        },
        "content": {"docs": docs_cfg},
        "templates": {"docs": {"layout": "ThreeColumnLayout", "slots": {}}},
        "routes": [{"match": f"{docs_base}/**", "template": "docs"}],
    }
    if with_openapi:
        spec = {
            "openapi": "3.1.0",
            "info": {"title": "Acme API", "version": "1.0.0"},
            "servers": [{"url": "https://api.acme.test"}],
            "paths": {
                "/health": {
                    "get": {
                        "operationId": "getHealth",
                        "summary": "Health check",
                        "responses": {"200": {"description": "OK"}},
                    }
                }
            },
        }
        (tmp_path / "api.json").write_text(json.dumps(spec), encoding="utf-8")
        raw_cfg["api"] = {"openapi": "api.json"}

    config = Config.model_validate(raw_cfg)
    out = tmp_path / "site"
    result = Compiler(config, base_path=tmp_path).compile(output_dir=out)
    assert result.success, result.error
    return out, result


def test_no_js_semantic_ssr_escaping_and_auth_stripping(tmp_path: Path) -> None:
    out, result = _build_rich_site(tmp_path)

    # Unlisted page under manual nav emits a clear compiler warning.
    assert any("unlisted.md" in w and "manual navigation" in w for w in result.warnings)

    # Homepage has visible <h1>, hero, features, header, footer, and zero <noscript> trap.
    home = (out / "index.html").read_text(encoding="utf-8")
    assert "<noscript>" not in home
    assert 'data-aiui-ssr="true"' in home
    assert "classList.add('aiui-js')" in home
    assert "html.aiui-js [data-aiui-ssr]{display:none}" in (out / "assets" / "theme.css").read_text(encoding="utf-8")
    assert home.count("<h1>") == 1
    assert "<h1>Acme Docs — Agent-ready web interfaces in Python</h1>" in home
    assert "<header><nav aria-label=\"Site\">" in home
    assert "<footer>" in home and "https://pypi.org/project/acme-docs/" in home
    # External GitHub /docs/*.md link is NOT stripped of .md!
    assert 'href="https://github.com/acme/repo/blob/main/docs/adr/0001.md"' in home
    # Same-site internal doc link IS rewritten to HTML URL!
    assert 'href="https://docs.acme.test/docs/guide/setup"' in home
    assert _tag(home, "og:type") == ["website"]
    assert _tag(home, "twitter:card") == ["summary"]  # .svg#dark never gets summary_large_image
    assert _tag(home, "is-agentic-site-type") == ["content"]

    home_graph = _graph(home)
    assert "WebPage" in home_graph and "TechArticle" not in home_graph
    org = home_graph["Organization"]
    assert org["description"] == "Acme builds agentic Python tooling."
    assert org["email"] == "support@acme.test"
    assert org["contactPoint"]["url"] == "https://docs.acme.test/docs/public"  # relative made absolute!
    assert org["address"] == {"@type": "PostalAddress", "addressCountry": "GB"}

    # Number-prefixed file: single <h1>, 4-backtick fence, escaped pipe in table, ComponentPreview & CodeBlock as <pre><code>.
    tutorial = (out / "docs" / "tutorials" / "first-chat.html").read_text(encoding="utf-8")
    assert tutorial.count("<h1>") == 1
    assert "<h2>Different Body H1 Should Demote</h2>" in tutorial
    assert "<td><code>c | d</code></td>" in tutorial
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in tutorial
    assert "<code>`inline`</code>" in tutorial
    assert 'href="https://en.wikipedia.org/wiki/Python_(lang)"' in tutorial
    assert '<pre><code class="language-json">' in tutorial
    assert '<pre><code class="language-bash">pip install acme</code></pre>' in tutorial
    assert "https://docs.acme.test/docs/tutorials/first-chat" in (out / "sitemap.xml").read_text()
    assert "# First Chat" in (out / "llms-full.txt").read_text()
    # Manual nav inner page gets a valid BreadcrumbList JSON-LD starting at Home.
    tut_graph = _graph(tutorial)
    assert "BreadcrumbList" in tut_graph
    crumbs = tut_graph["BreadcrumbList"]["itemListElement"]
    assert crumbs[0]["item"] == "https://docs.acme.test/"
    assert crumbs[-1]["item"] == "https://docs.acme.test/docs/tutorials/first-chat"

    # R9 escaping: unescaped HTML in heading and javascript: URL are neutralized in SSR HTML.
    setup = (out / "docs" / "guide" / "setup.html").read_text(encoding="utf-8")
    ssr_chunk = setup.split("<!--aiui-ssr-start-->", 1)[1].split("<!--aiui-ssr-end-->", 1)[0]
    assert "<h1>Setup &lt;img src=x onerror=alert(1)&gt;</h1>" in ssr_chunk
    assert "javascript:alert" not in ssr_chunk
    assert 'href="javascript:' not in setup
    assert '<a href="https://example.com"><strong>bold link</strong></a>' in ssr_chunk

    # R8 auth safety: strip_page_content removes the SSR block cleanly leaving empty #root.
    stripped = strip_page_content(setup)
    assert '<div id="root"></div>' in stripped
    assert "Detailed documentation paragraph" not in stripped


def test_agent_skills_docs_api_mcp_and_cloudflare_worker(tmp_path: Path) -> None:
    out, _ = _build_rich_site(tmp_path, with_openapi=False)

    # Agent Skills Discovery v0.2.0 manifest with valid YAML frontmatter (even with quoted site title) and verified sha256.
    idx = json.loads((out / ".well-known" / "agent-skills" / "index.json").read_text(encoding="utf-8"))
    skill = idx["skills"][0]
    skill_file = out / ".well-known" / "agent-skills" / skill["name"] / "SKILL.md"
    raw_skill = skill_file.read_text(encoding="utf-8")
    fm_block = raw_skill.split("---", 2)[1]
    parsed_fm = yaml.safe_load(fm_block)
    assert parsed_fm["name"] == skill["name"] and "Acme" in parsed_fm["description"]
    assert skill["digest"] == "sha256:" + hashlib.sha256(skill_file.read_bytes()).hexdigest()

    # Built-in read-only Docs API OpenAPI 3.1.0 + RFC 9727 catalog + static MCP discovery + _worker.js.
    spec = json.loads((out / "openapi.json").read_text(encoding="utf-8"))
    assert spec["openapi"] == "3.1.0" and spec["security"] == []
    assert set(spec["paths"]) == {"/api/v1/search", "/api/v1/pages", "/api/v1/page"}
    assert (out / ".well-known" / "api-catalog").is_file()
    assert (out / ".well-known" / "mcp" / "server-card.json").is_file()
    ai_cat = json.loads((out / ".well-known" / "ai-catalog.json").read_text(encoding="utf-8"))
    assert ai_cat["specVersion"] == "1.0" and ai_cat["entries"][0]["type"] == "application/mcp-server-card+json"
    assert (out / "server.json").is_file()
    assert (out / "_worker.js").is_file()

    # Root index.md, 404.md, patched 404.html, and enriched llms.txt (When to use + PyPI + API).
    assert (out / "index.md").is_file()
    assert "# 404" in (out / "404.md").read_text(encoding="utf-8")
    html_404 = (out / "404.html").read_text(encoding="utf-8")
    assert "<h1>Page not found</h1>" in html_404
    llms = (out / "llms.txt").read_text(encoding="utf-8")
    assert "## When to use" in llms
    assert "https://pypi.org/project/acme-docs/" in llms
    assert ".well-known/agent-skills/index.json" in llms
    assert ".well-known/api-catalog" in llms


def test_site_app_vary_merge_406_docs_api_methods_and_true_404(tmp_path: Path) -> None:
    out, _ = _build_rich_site(tmp_path, with_openapi=False, trailing_slash=True)
    client = TestClient(create_site_app(out, mode="full"))

    # Homepage and trailing-slash HTML both carry Vary: Accept + Accept-Encoding + Link headers.
    for url in ("/", "/docs/guide/setup", "/docs/guide/setup/"):
        r = client.get(url, headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200
        vary = {v.strip().lower() for v in r.headers.get("vary", "").split(",")}
        assert "accept" in vary
        assert 'rel="describedby"' in r.headers.get("link", "")

    # 406 Not Acceptable when Accept explicitly rejects HTML and Markdown.
    r_406 = client.get("/", headers={"Accept": "application/xml"})
    assert r_406.status_code == 406 and "accept" in r_406.headers.get("vary", "").lower()

    # POST / returns 405 Method Not Allowed (never 200).
    assert client.post("/").status_code == 405

    # Large page with Accept: text/markdown + Accept-Encoding: gzip preserves BOTH Vary tokens + x-markdown-tokens.
    r_md = client.get("/docs/guide/setup", headers={"Accept": "text/markdown", "Accept-Encoding": "gzip"})
    assert r_md.status_code == 200
    assert r_md.headers["content-type"].startswith("text/markdown")
    assert int(r_md.headers["x-markdown-tokens"]) > 10
    vary_md = {v.strip().lower() for v in r_md.headers.get("vary", "").split(",")}
    assert {"accept", "accept-encoding"} <= vary_md

    # RFC 9727 api-catalog + OpenAPI MIME + MCP server-card MIME.
    r_cat = client.get("/.well-known/api-catalog")
    assert r_cat.status_code == 200 and "application/linkset+json" in r_cat.headers["content-type"]
    r_spec = client.get("/openapi.json")
    assert r_spec.status_code == 200 and "application/vnd.oai.openapi+json" in r_spec.headers["content-type"]

    # Built-in read-only Docs API (/api/v1/*) + RFC 9457 application/problem+json errors.
    r_search = client.get("/api/v1/search?q=crawler")
    assert r_search.status_code == 200 and r_search.headers["api-version"] == "v1"
    assert "ratelimit-policy" in r_search.headers and r_search.json()["total"] >= 1
    r_bad = client.get("/api/v1/search")
    assert r_bad.status_code == 400 and "application/problem+json" in r_bad.headers["content-type"]
    assert r_bad.json()["code"] == "missing_query" and r_bad.json()["resolution"]
    r_pages = client.get("/api/v1/pages")
    assert r_pages.status_code == 200 and r_pages.json()["total"] >= 3
    r_page = client.get("/api/v1/page?path=/docs/tutorials/first-chat")
    assert r_page.status_code == 200 and "# First Chat" in r_page.json()["markdown"]
    r_miss = client.get("/api/v1/page?path=/docs/nope")
    assert r_miss.status_code == 404 and "application/problem+json" in r_miss.headers["content-type"]
    assert client.post("/api/v1/search").status_code == 405

    # Missing route returns true HTTP 404 (HTML and Markdown).
    assert client.get("/docs/does-not-exist-xyz").status_code == 404
    r_404_md = client.get("/docs/does-not-exist-xyz", headers={"Accept": "text/markdown"})
    assert r_404_md.status_code == 404 and r_404_md.headers["content-type"].startswith("text/markdown")

    # Upgraded MCP server card, specVersion 1.0 ai-catalog.json, and /server.json.
    r_card = client.get("/.well-known/mcp/server-card.json")
    assert "application/mcp-server-card+json" in r_card.headers["content-type"]
    card = r_card.json()
    assert card["$schema"].endswith("/v1/server-card.schema.json")
    assert card["remotes"][0]["supportedProtocolVersions"]
    ai_cat = client.get("/.well-known/ai-catalog.json").json()
    assert ai_cat["specVersion"] == "1.0" and ai_cat["entries"][0]["type"] == "application/mcp-server-card+json"
    assert client.get("/server.json").status_code == 200


def test_docs_auth_blocks_private_leaks_across_ssr_index_md_skills_and_openapi(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("DOCS_PASSWORD", "s3cr3t-pass")
    out, _ = _build_rich_site(tmp_path, with_openapi=True, with_auth=True)
    client = TestClient(create_site_app(out, mode="full"))

    # 1. Private homepage /index.md is gated (401), never leaked!
    assert client.get("/index.md").status_code == 401
    # 2. Private OpenAPI spec & api-catalog are gated (401), never leaked!
    assert client.get("/openapi.json").status_code == 401
    assert client.get("/.well-known/api-catalog").status_code == 401
    # 3. Public page SSR <nav> must NOT contain private page titles or URLs!
    pub = client.get("/docs/public")
    assert pub.status_code == 200
    assert "First Chat" not in pub.text and "/docs/tutorials/first-chat" not in pub.text
    # 4. Agent skills only lists public pages (never private ones)!
    idx = client.get("/.well-known/agent-skills/index.json").json()
    slug = idx["skills"][0]["name"]
    skill_md = client.get(f"/.well-known/agent-skills/{slug}/SKILL.md").text
    assert "Public Guide" in skill_md and "First Chat" not in skill_md
    # 5. /api/v1/pages and /api/v1/page enforce DocsAuth view filtering!
    api_pages = client.get("/api/v1/pages").json()["pages"]
    assert [p["path"] for p in api_pages] == ["/docs/public"]
    assert client.get("/api/v1/page?path=/docs/tutorials/first-chat").status_code == 404


def test_description_accumulates_paragraph_handles_bold_and_sentence_boundary(tmp_path: Path) -> None:
    wrapped = (
        "# Title\n\n"
        "**Bold lead** starts the first line of a hard-wrapped paragraph\n"
        "that continues cleanly onto the second line without breaking.\n"
    )
    assert (
        DocsScanner(tmp_path)._extract_description(wrapped)
        == "Bold lead starts the first line of a hard-wrapped paragraph that continues cleanly onto the second line without breaking."
    )
    multi_sentence = (
        "First sentence gives a clear summary of how this feature works in production environments. "
        "Second sentence adds much more detail that would push the description well past one hundred sixty characters."
    )
    desc = DocsScanner(tmp_path)._extract_description(multi_sentence)
    assert desc == "First sentence gives a clear summary of how this feature works in production environments."
    assert len(desc) <= 160


def test_prerender_and_negotiate_edge_cases() -> None:
    html = prerender.markdown_to_semantic_html(
        "Read [Quickstart](https://ui.praison.ai/guide/start.md?v=1#top) and "
        "[GH](https://github.com/MervinPraison/PraisonAIUI/blob/main/docs/adr/0001.md).",
        site_url="https://ui.praison.ai",
        docs_base="/guide",
        trailing_slash=True,
    )
    assert 'href="https://ui.praison.ai/guide/start/?v=1#top"' in html
    assert 'href="https://github.com/MervinPraison/PraisonAIUI/blob/main/docs/adr/0001.md"' in html
    assert negotiate_representation("text/markdown") == "markdown"
    assert negotiate_representation("text/html,application/xhtml+xml,*/*;q=0.8") == "html"
    assert negotiate_representation("application/xml") == "not_acceptable"
    assert negotiate_representation("text/plain") == "not_acceptable"
    # Linear-time link regex: unclosed/long parenthesized URLs must not catastrophically backtrack.
    adversarial = "[label](" + "a" * 2000 + " " + "b" * 2000
    assert prerender.inline_md_to_html(adversarial).startswith("[label](")


def test_plain_index_no_duplicate_h1_lifecycle_headers_and_multihost_worker(
    tmp_path: Path, monkeypatch
) -> None:
    from praisonaiui.compiler import og_image as og

    monkeypatch.setattr(og, "available", lambda: True)
    monkeypatch.setattr(og, "write", lambda cards, output_dir, cache, fonts: [og.card_path(r) for r in cards])
    monkeypatch.setattr(og, "style", lambda theme, dark: {"accent": "#2563eb"})
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text(
        "# Plain Subdomain\n\nA clear standalone documentation homepage without layout home frontmatter.\n",
        encoding="utf-8",
    )
    cfg = Config.model_validate({
        "site": {"title": "Plain Subdomain", "description": "Plain docs."},
        "seo": {"siteUrl": "https://plain.praison.ai", "ogImages": True},
        "content": {"docs": {"dir": "docs"}},
        "templates": {"docs": {"layout": "ThreeColumnLayout", "slots": {}}},
        "routes": [{"match": "/docs/**", "template": "docs"}],
    })
    out = tmp_path / "site"
    res = Compiler(cfg, base_path=tmp_path).compile(out)
    assert res.success, res.error

    # Plain docs/index.md (no layout: home) keeps single <h1> with no duplicate <h2> title.
    home = (out / "index.html").read_text(encoding="utf-8")
    assert home.count("<h1>") == 1
    assert "<h2>Plain Subdomain</h2>" not in home
    # Auto raster PNG Organization.logo fallback when logo is unset.
    graph = _graph(home)
    assert graph["Organization"]["logo"]["url"] == "https://plain.praison.ai/og/docs/index.png"

    # OpenAPI 3.1 x-api-lifecycle + RFC 9745/8594 Deprecation/Sunset headers + llms.txt policy.
    spec = json.loads((out / "openapi.json").read_text(encoding="utf-8"))
    assert isinstance(spec["x-api-lifecycle"], dict)
    assert spec["x-api-lifecycle"]["versioning_strategy"] == "url-path"
    assert {"Deprecation", "Sunset", "API-Version", "Link"} <= set(spec["components"]["headers"])
    assert "Deprecation" in spec["paths"]["/api/v1/search"]["get"]["responses"]["200"]["headers"]
    assert "Deprecation" in (out / "llms.txt").read_text(encoding="utf-8")

    # Multi-host Cloudflare _worker.js: per-host redirectsCache, capability-gated Link headers, clean pathOverride.
    worker = (out / "_worker.js").read_text(encoding="utf-8")
    assert "const redirectsCache = new Map()" in worker
    assert "getHostCapabilities" in worker
    assert 'rel="deprecation"' in worker

    client = TestClient(create_site_app(out, mode="full"))
    r = client.get("/api/v1/pages")
    assert r.status_code == 200 and 'rel="deprecation"' in r.headers.get("link", "")


def test_worker_canonical_headers_diagram_ssr_lede_dedup_and_git_lastmod(
    tmp_path: Path, monkeypatch
) -> None:
    from praisonaiui.compiler import page_meta

    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text("# Home\n\nWelcome to the docs.\n", encoding="utf-8")
    (docs / "guide.md").write_text(
        "# Install Guide\n\n"
        "Install the package in under a minute using pip or uv on macOS and Linux.\n\n"
        "```diagram\n"
        "title: Install Flow\n"
        "nodes:\n"
        "  - title: Install\n"
        "    description: Run pip install\n"
        "    href: https://example.com/install\n"
        "  - title: Bad Link\n"
        "    href: javascript:alert(1)\n"
        "```\n",
        encoding="utf-8",
    )
    (docs / "custom.md").write_text(
        "---\ntitle: Custom\ndescription: Distinct summary for search snippets.\n---\n\n"
        "# Custom\n\nCompletely different opening paragraph.\n",
        encoding="utf-8",
    )

    # Simulate a git repo where guide.md has a real commit date and custom.md hits a shallow boundary.
    monkeypatch.setattr(page_meta, "git_root", lambda _start: str(tmp_path))
    monkeypatch.setattr(
        page_meta,
        "git_last_updated",
        lambda p: "2026-04-15" if p.name == "guide.md" else None,
    )

    cfg = Config.model_validate({
        "site": {"title": "Subdomain Docs"},
        "seo": {"siteUrl": "https://sub.praison.ai"},
        "content": {"docs": {"dir": "docs"}},
        "templates": {"docs": {"layout": "Default", "slots": {}}},
        "routes": [{"match": "/docs/**", "template": "docs"}],
    })
    out = tmp_path / "site"
    res = Compiler(cfg, base_path=tmp_path).compile(out)
    assert res.success, res.error

    # 1. Worker emits HTTPS/HSTS, canonical redirects, noindex+canonical on .md, and noindex on internal JSONs.
    worker = (out / "_worker.js").read_text(encoding="utf-8")
    assert "const STRIP_TRAILING_SLASH = true;" in worker
    assert "Strict-Transport-Security" in worker
    assert "ROOT_ALIASES" in worker
    assert "NOINDEX_STATIC_PATHS" in worker
    assert 'headers.set("X-Robots-Tag", "noindex, follow")' in worker
    assert 'rel="canonical"' in worker

    # Trailing-slash sites preserve trailing slashes in _worker.js.
    cfg_ts = Config.model_validate({
        "site": {"title": "Subdomain Docs"},
        "seo": {"siteUrl": "https://sub.praison.ai", "trailingSlash": True},
        "content": {"docs": {"dir": "docs"}},
        "templates": {"docs": {"layout": "Default", "slots": {}}},
        "routes": [{"match": "/docs/**", "template": "docs"}],
    })
    out_ts = tmp_path / "site_ts"
    assert Compiler(cfg_ts, base_path=tmp_path).compile(out_ts).success
    assert "const STRIP_TRAILING_SLASH = false;" in (out_ts / "_worker.js").read_text(encoding="utf-8")

    # 2. Auto-extracted description duplicating opening paragraph is NOT repeated as blockquote;
    #    distinct frontmatter description IS preserved.
    guide_md = (out / "docs" / "guide.md").read_text(encoding="utf-8")
    assert "> Install the package" not in guide_md
    custom_md = (out / "docs" / "custom.md").read_text(encoding="utf-8")
    assert "> Distinct summary for search snippets." in custom_md

    guide_html = (out / "docs" / "guide.html").read_text(encoding="utf-8")
    ssr = guide_html.split("<!--aiui-ssr-start-->", 1)[1].split("<!--aiui-ssr-end-->", 1)[0]
    assert "<blockquote>" not in ssr
    # 3. Diagram YAML renders as semantic <figure> in SSR with safe links, while .source.md keeps YAML.
    assert '<figure class="aiui-ssr-diagram">' in ssr
    assert "<figcaption>Install Flow</figcaption>" in ssr
    assert 'href="https://example.com/install"' in ssr
    assert "javascript:alert" not in ssr
    assert "language-diagram" not in ssr
    assert "```diagram" in (out / "docs" / "guide.source.md").read_text(encoding="utf-8")

    # 4. Sitemap uses real git date even with lastUpdated=False, omits shallow-boundary pages, and sets dateModified.
    sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
    assert "<loc>https://sub.praison.ai/docs/guide</loc><lastmod>2026-04-15</lastmod>" in sitemap
    assert "<loc>https://sub.praison.ai/docs/custom</loc></url>" in sitemap
    guide_graph = _graph(guide_html)
    assert guide_graph["TechArticle"]["dateModified"] == "2026-04-15"


def test_mkdocs_blocks_yaml_question_worker_search_key_and_site_app_noindex(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text("# Home\n\nWelcome to docs.\n", encoding="utf-8")
    (docs / "guide.md").write_text(
        "---\ntitle: Install\n---\n\n# Install\n\n## Steps {#steps-top}\n\n"
        '!!! note "Important"\n    Remember to install first.\n\n'
        '=== "pip"\n    ```bash\n    pip install pkg\n    ```\n\n'
        "```diagram\n"
        "title: Identity\n"
        "nodes:\n"
        "  - {id: role, title: Who publishes this site?, description: Owner}\n"
        "```\n",
        encoding="utf-8",
    )
    (docs / "secret.md").write_text("---\ntitle: Secret\nnoindex: true\n---\n# Secret\n\nHidden.\n", encoding="utf-8")
    (docs / "alias.md").write_text(
        "---\ntitle: Alias\ncanonical: /docs/guide\n---\n# Alias\n\nPoints elsewhere.\n",
        encoding="utf-8",
    )
    cfg = Config.model_validate({
        "site": {"title": "Acme", "routeBaseDocs": "/guide"},
        "seo": {"siteUrl": "https://sub.praison.ai", "titleTemplate": "%s — Acme Docs"},
        "content": {"docs": {"dir": "docs"}},
        "templates": {"docs": {"layout": "Default", "slots": {}}},
        "routes": [{"match": "/guide/**", "template": "docs"}],
    })
    out = tmp_path / "site"
    res = Compiler(cfg, base_path=tmp_path).compile(out)
    assert res.success, res.error

    # Worker searches section body under `s.x`, blocks internal control files, and uses custom routeBaseDocs.
    worker = (out / "_worker.js").read_text(encoding="utf-8")
    assert "s.x || s.b" in worker
    assert 'const ROUTE_BASE_DOCS = "/guide";' in worker
    assert "BLOCKED_INTERNAL_PATHS" in worker

    # MkDocs admonitions/tabs, {#id}, and unquoted '?' YAML flow mappings render cleanly in SSR.
    guide_html = (out / "guide" / "guide.html").read_text(encoding="utf-8")
    ssr = guide_html.split("<!--aiui-ssr-start-->", 1)[1].split("<!--aiui-ssr-end-->", 1)[0]
    assert "<title>Install — Acme Docs</title>" in guide_html
    assert 'id="steps-top"' in ssr and "{#steps-top}" not in ssr
    assert "!!! note" not in ssr and '=== "pip"' not in ssr
    assert "Who publishes this site?" in ssr and "language-diagram" not in ssr
    # noindex pages are omitted from crawl nav; non-canonical alias pages are omitted from sitemap.xml.
    assert "/guide/secret" not in ssr
    sitemap = (out / "sitemap.xml").read_text(encoding="utf-8")
    assert "/guide/alias" not in sitemap

    # site_app parity: blocks /_worker.js and /_headers (404), adds X-Robots-Tag on .md and internal JSONs.
    client = TestClient(create_site_app(out, mode="full"))
    assert client.get("/_worker.js").status_code == 404
    assert client.get("/_headers").status_code == 404
    r_md = client.get("/guide/guide.md")
    assert r_md.status_code == 200 and "noindex" in r_md.headers.get("x-robots-tag", "")
    assert 'rel="canonical"' in r_md.headers.get("link", "")
    r_rm = client.get("/route-manifest.json")
    assert r_rm.status_code == 200 and "noindex" in r_rm.headers.get("x-robots-tag", "")
