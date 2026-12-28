"""Tests for PraisonAIUI technical SEO and Is Agentic (100/100) readiness fixes."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from starlette.testclient import TestClient

from praisonaiui.compiler import Compiler, prerender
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


def _build_rich_site(tmp_path: Path, *, with_openapi: bool = False) -> tuple[Path, object]:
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
</Steps>

See the [setup guide](guide/setup.md) for details.
""",
        encoding="utf-8",
    )
    (docs / "tutorials" / "01-first-chat.md").write_text(
        "---\ntitle: First Chat\ndescription: Build your first agent chat.\n---\n\n"
        "# First Chat\n\n"
        "A detailed tutorial with enough body copy for crawlers.\n\n"
        "| Flag | Default |\n|---|---|\n| `--port` | `8000` |\n\n"
        "```python\nprint('<script>alert(1)</script>')\n```\n\n"
        "- Item one\n- Item two\n\n"
        "1. Step one\n2. Step two\n",
        encoding="utf-8",
    )
    (docs / "guide" / "setup.md").write_text(
        "# Setup <img src=x onerror=alert(1)>\n\n"
        "Safe [link](https://example.com) and unsafe [xss](javascript:alert(1)).\n\n"
        + ("Detailed documentation paragraph for compression testing. " * 40)
        + "\n",
        encoding="utf-8",
    )
    (docs / "unlisted.md").write_text("# Unlisted\n\nNot in manual navigation.\n", encoding="utf-8")

    raw_cfg: dict = {
        "site": {
            "title": "Acme Docs",
            "description": "Fast Python docs and agent UI framework.",
        },
        "seo": {
            "siteUrl": "https://docs.acme.test",
            "siteType": "content",
            "defaultImage": "/icon.svg",
            "ogImages": False,
            "contentSignals": {"search": True, "aiInput": True, "aiTrain": True},
            "organization": {
                "name": "Acme Inc",
                "url": "https://acme.test",
                "description": "Acme builds agentic Python tooling.",
                "logo": "/icon.svg",
                "email": "support@acme.test",
                "contactUrl": "https://acme.test/contact",
                "address": {"addressCountry": "GB"},
                "sameAs": ["https://github.com/acme/docs"],
            },
        },
        "navigation": {
            "tabs": [
                {
                    "tab": "Docs",
                    "groups": [
                        {
                            "group": "Start",
                            "pages": ["index", "tutorials/01-first-chat", "guide/setup"],
                        }
                    ],
                }
            ]
        },
        "content": {"docs": {"dir": "docs", "nav": {"mode": "manual"}}},
        "templates": {"docs": {"layout": "ThreeColumnLayout", "slots": {}}},
        "routes": [{"match": "/docs/**", "template": "docs"}],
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

    # Homepage has visible <h1>, hero, features, and links directly inside #root (no <noscript> trap).
    home = (out / "index.html").read_text(encoding="utf-8")
    assert "<noscript>" not in home
    assert 'data-aiui-ssr="true"' in home
    assert "<h1>Acme Docs — Agent-ready web interfaces in Python</h1>" in home
    assert "Semantic HTML" in home
    assert 'href="https://docs.acme.test/docs/tutorials/first-chat"' in home
    assert "<title>Acme Docs</title>" in home
    assert _tag(home, "og:title") == ["Acme Docs"]  # no "Acme Docs | Acme Docs"
    assert _tag(home, "og:type") == ["website"]
    assert _tag(home, "twitter:card") == ["summary"]  # SVG never gets summary_large_image
    assert _tag(home, "is-agentic-site-type") == ["content"]

    home_graph = _graph(home)
    assert "WebPage" in home_graph and "TechArticle" not in home_graph
    org = home_graph["Organization"]
    assert org["description"] == "Acme builds agentic Python tooling."
    assert org["email"] == "support@acme.test"
    assert org["contactPoint"]["url"] == "https://acme.test/contact"
    assert org["address"] == {"@type": "PostalAddress", "addressCountry": "GB"}

    # Number-prefixed file resolves cleanly across sitemap, search-index, llms-full, and HTML.
    tutorial = (out / "docs" / "tutorials" / "first-chat.html").read_text(encoding="utf-8")
    assert "<h1>First Chat</h1>" in tutorial
    assert "<table><thead><tr><th>Flag</th><th>Default</th></tr></thead>" in tutorial
    assert "<pre><code class=\"language-python\">print('&lt;script&gt;alert(1)&lt;/script&gt;')</code></pre>" in tutorial
    assert "<ul>\n<li>Item one</li>\n<li>Item two</li>\n</ul>" in tutorial
    assert "<ol>\n<li>Step one</li>\n<li>Step two</li>\n</ol>" in tutorial
    assert "https://docs.acme.test/docs/tutorials/first-chat" in (out / "sitemap.xml").read_text()
    assert "# First Chat" in (out / "llms-full.txt").read_text()
    # Manual nav inner page still gets a valid BreadcrumbList JSON-LD starting at Home.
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
    assert 'href="https://example.com"' in ssr_chunk

    # R8 auth safety: strip_page_content removes the SSR block cleanly leaving empty #root.
    stripped = strip_page_content(setup)
    assert '<div id="root"></div>' in stripped
    assert "Detailed documentation paragraph" not in stripped


def test_agent_skills_root_files_and_404_page(tmp_path: Path) -> None:
    out, _ = _build_rich_site(tmp_path, with_openapi=True)

    # Agent Skills Discovery v0.2.0 manifest with verified sha256 digest.
    idx = json.loads((out / ".well-known" / "agent-skills" / "index.json").read_text(encoding="utf-8"))
    assert len(idx["skills"]) == 1
    skill = idx["skills"][0]
    assert skill["type"] == "skill-md"
    skill_file = out / ".well-known" / "agent-skills" / skill["name"] / "SKILL.md"
    assert skill_file.is_file()
    expected_digest = "sha256:" + hashlib.sha256(skill_file.read_bytes()).hexdigest()
    assert skill["digest"] == expected_digest

    # Root index.md, 404.md, patched 404.html, openapi.json alias, and api-catalog _headers.
    assert (out / "index.md").is_file()
    assert "# 404" in (out / "404.md").read_text(encoding="utf-8")
    html_404 = (out / "404.html").read_text(encoding="utf-8")
    assert "<title>Page Not Found | Acme Docs</title>" in html_404
    assert "<h1>Page not found</h1>" in html_404
    assert (out / "openapi.json").is_file()
    headers_txt = (out / "_headers").read_text(encoding="utf-8")
    assert "/.well-known/api-catalog" in headers_txt
    assert "application/linkset+json" in headers_txt

    llms = (out / "llms.txt").read_text(encoding="utf-8")
    assert ".well-known/agent-skills/index.json" in llms
    assert ".well-known/api-catalog" in llms
    assert "sitemap.xml" in llms


def test_site_app_vary_merge_link_headers_api_catalog_and_true_404(tmp_path: Path) -> None:
    out, _ = _build_rich_site(tmp_path, with_openapi=True)
    client = TestClient(create_site_app(out, mode="full"))

    # Homepage HTML carries Vary: Accept, Link headers, and merges Vary when gzipped.
    r_home = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert r_home.status_code == 200
    vary_home = {v.strip().lower() for v in r_home.headers.get("vary", "").split(",")}
    assert {"accept", "accept-encoding"} <= vary_home
    assert 'rel="describedby"' in r_home.headers.get("link", "")
    assert 'rel="api-catalog"' in r_home.headers.get("link", "")

    # Large page with Accept: text/markdown + Accept-Encoding: gzip preserves BOTH Vary tokens + x-markdown-tokens.
    r_md = client.get("/docs/guide/setup", headers={"Accept": "text/markdown", "Accept-Encoding": "gzip"})
    assert r_md.status_code == 200
    assert r_md.headers["content-type"].startswith("text/markdown")
    assert int(r_md.headers["x-markdown-tokens"]) > 10
    vary_md = {v.strip().lower() for v in r_md.headers.get("vary", "").split(",")}
    assert {"accept", "accept-encoding"} <= vary_md

    # RFC 9727 api-catalog uses application/linkset+json media type.
    r_cat = client.get("/.well-known/api-catalog")
    assert r_cat.status_code == 200
    assert "application/linkset+json" in r_cat.headers["content-type"]

    # Missing route returns true HTTP 404 (not soft-404 200), and Markdown 404 when requested.
    r_404 = client.get("/docs/does-not-exist-xyz")
    assert r_404.status_code == 404
    assert "Page not found" in r_404.text

    r_404_md = client.get("/docs/does-not-exist-xyz", headers={"Accept": "text/markdown"})
    assert r_404_md.status_code == 404
    assert r_404_md.headers["content-type"].startswith("text/markdown")
    assert "accept" in r_404_md.headers.get("vary", "").lower()
    assert "# 404" in r_404_md.text

    # Upgraded MCP server card & domain ai-catalog.json.
    card = client.get("/.well-known/mcp/server-card.json").json()
    assert card["$schema"].startswith("https://")
    assert card["remotes"][0]["type"] == "streamable-http"
    assert card["transport"]["type"] == "streamable-http"
    ai_cat = client.get("/.well-known/ai-catalog.json").json()
    assert ai_cat["mcp"]["endpoint"].endswith("/mcp")


def test_description_truncates_on_word_boundary(tmp_path: Path) -> None:
    text = ("Alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon phi chi psi omega " * 3)
    desc = DocsScanner(tmp_path)._extract_description(text)
    assert len(desc) <= 160
    assert not desc.endswith("om") and desc.split()[-1] in text.split()


def test_prerender_strips_internal_md_suffix_for_html_links() -> None:
    html = prerender.markdown_to_semantic_html(
        "Read [Quickstart](https://ui.praison.ai/docs/getting-started/quickstart.md) and [Home](https://ui.praison.ai/docs/index.md)."
    )
    assert 'href="https://ui.praison.ai/docs/getting-started/quickstart"' in html
    assert 'href="https://ui.praison.ai/"' in html
