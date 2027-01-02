"""Built-in SEO, Schema.org, Agentic, Security & HTML Quality benchmark evaluator.

Evaluates any compiled PraisonAIUI static docs build (and optionally runs
external CLI benchmarks such as ``@seomator/seo-audit``, ``squirrelscan``,
``llms-txt-geo-audit``, ``@agentmarkup/audit``, ``@mdn/mdn-http-observatory``,
and ``is-agentic``) so SDK regressions in SEO, structured data, security headers,
or agent readiness are caught automatically in CI.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

from starlette.testclient import TestClient

from praisonaiui.compiler import boot_data
from praisonaiui.http_guard import strip_page_content
from praisonaiui.site_app import create_site_app

_H1_RE = re.compile(r"<h1\b[^>]*>.*?</h1>", re.S | re.I)
_JSONLD_RE = re.compile(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I)
_CANONICAL_RE = re.compile(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"', re.I)
_HTML_LANG_RE = re.compile(r'<html[^>]+lang="([^"]+)"', re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.S | re.I)


@dataclass(frozen=True)
class BenchmarkCheck:
    """One atomic SEO/agentic/security check inside a category."""

    id: str
    category: str
    points: int
    passed: bool
    detail: str


def _grade(score: int) -> str:
    if score >= 97:
        return "A+"
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


def _visible_text_ratio(html_text: str) -> float:
    if not html_text:
        return 0.0
    stripped = _SCRIPT_STYLE_RE.sub(" ", html_text)
    visible = " ".join(_TAG_RE.sub(" ", stripped).split())
    return len(visible) / max(1, len(html_text))


def _graph_by_type(html_text: str) -> dict[str, dict[str, Any]]:
    matches = _JSONLD_RE.findall(html_text)
    if not matches:
        return {}
    try:
        parsed = json.loads(matches[0])
    except ValueError:
        return {}
    nodes = parsed.get("@graph") if isinstance(parsed, dict) else None
    if not isinstance(nodes, list):
        return {}
    return {str(n.get("@type")): n for n in nodes if isinstance(n, dict) and n.get("@type")}


def evaluate_site_build(
    output_dir: Path,
    *,
    sample_route: str | None = None,
    docs_base: str = "/docs",
) -> dict[str, Any]:
    """Score a compiled PraisonAIUI build directory (0–100) across 5 quality pillars."""
    checks: list[BenchmarkCheck] = []
    root = output_dir.resolve()

    def add(cid: str, category: str, points: int, passed: bool, detail: str) -> None:
        checks.append(BenchmarkCheck(cid, category, points, bool(passed), detail))

    index_path = output_dir / "index.html"
    home_html = index_path.read_text(encoding="utf-8") if index_path.is_file() else ""
    docs_dir = output_dir / docs_base.strip("/")
    inner_files = sorted(
        p for p in docs_dir.rglob("*.html")
        if p.name != "index.html" and '<meta http-equiv="refresh"' not in p.read_text(encoding="utf-8")
    ) if docs_dir.is_dir() else []

    if sample_route:
        candidate = (root / f"{sample_route.lstrip('/')}.html").resolve()
        if not candidate.is_relative_to(root):
            raise ValueError(f"sample_route escapes output_dir: {sample_route!r}")
        sample_file: Path | None = candidate
    else:
        sample_file = inner_files[0] if inner_files else None
    sample_html = sample_file.read_text(encoding="utf-8") if sample_file and sample_file.is_file() else ""
    sample_path = (
        "/" + sample_file.resolve().relative_to(root).as_posix().removesuffix(".html")
        if sample_file and sample_file.is_file()
        else None
    )

    # ── 1. Technical SEO & Crawlability (25 pts) ──
    home_canon = _CANONICAL_RE.search(home_html)
    sample_canon = _CANONICAL_RE.search(sample_html) if sample_html else None
    add(
        "seo.canonical",
        "seo",
        5,
        bool(home_canon and (not sample_html or sample_canon)),
        f"home={home_canon.group(1) if home_canon else None}, sample={sample_canon.group(1) if sample_canon else None}",
    )
    home_h1s = len(_H1_RE.findall(home_html))
    sample_h1s = len(_H1_RE.findall(sample_html)) if sample_html else 1
    add("seo.single_h1", "seo", 5, home_h1s == 1 and sample_h1s == 1, f"home={home_h1s}, sample={sample_h1s}")

    sitemap_path = output_dir / "sitemap.xml"
    sitemap_xml = sitemap_path.read_text(encoding="utf-8") if sitemap_path.is_file() else ""
    add(
        "seo.sitemap_valid",
        "seo",
        5,
        "<urlset" in sitemap_xml and "<loc>https://" in sitemap_xml and "<lastmod>" in sitemap_xml,
        f"bytes={len(sitemap_xml)}",
    )

    robots_path = output_dir / "robots.txt"
    robots_txt = robots_path.read_text(encoding="utf-8") if robots_path.is_file() else ""
    add(
        "seo.robots_ai_allowed",
        "seo",
        5,
        "Sitemap:" in robots_txt and "Disallow: /\n" not in robots_txt,
        f"bytes={len(robots_txt)}",
    )

    ssr_chunk = sample_html.split("<!--aiui-ssr-start-->", 1)[-1].split("<!--aiui-ssr-end-->", 1)[0] if "<!--aiui-ssr-start-->" in sample_html else sample_html
    no_leaks = not any(tok in ssr_chunk for tok in ("language-diagram", "!!! ", '=== "', "<noscript>"))
    add("seo.clean_ssr", "seo", 5, no_leaks, "checked for raw diagram/MkDocs/noscript leaks")

    # ── 2. Structured Data / Schema.org (20 pts) ──
    home_graph = _graph_by_type(home_html)
    sample_graph = _graph_by_type(sample_html) if sample_html else {}
    org = home_graph.get("Organization") or {}
    add(
        "schema.organization",
        "schema",
        5,
        bool(org.get("name") and org.get("url")),
        f"org={org.get('name')}",
    )
    website = home_graph.get("WebSite") or {}
    add(
        "schema.website_search",
        "schema",
        5,
        bool(website.get("url") and isinstance(website.get("potentialAction"), dict)),
        f"has_search={isinstance(website.get('potentialAction'), dict)}",
    )
    article = sample_graph.get("TechArticle") or {}
    add(
        "schema.article",
        "schema",
        5,
        bool(not sample_html or (article.get("headline") and article.get("publisher") and article.get("mainEntityOfPage"))),
        f"headline={article.get('headline')}",
    )
    crumbs = sample_graph.get("BreadcrumbList") or {}
    add(
        "schema.breadcrumbs",
        "schema",
        5,
        bool(not sample_html or len(crumbs.get("itemListElement") or []) >= 2),
        f"items={len(crumbs.get('itemListElement') or [])}",
    )

    # ── 3. Agentic & GEO Readiness (25 pts) ──
    with TestClient(create_site_app(output_dir, mode="full")) as client:
        r_md = client.get(sample_path or "/", headers={"Accept": "text/markdown", "Accept-Encoding": "gzip"})
        r_406 = client.get("/", headers={"Accept": "application/xml"})
        r_404_md = client.get("/__aiui-bench-404__", headers={"Accept": "text/markdown"})
        r_cat = client.get("/.well-known/api-catalog")
        r_spec = client.get("/openapi.json")
        r_pages = client.get("/api/v1/pages")
        r_bad = client.get("/api/v1/search")
        r_card = client.get("/.well-known/mcp/server-card.json")
        r_404_html = client.get("/__aiui-bench-404__")

    vary_tokens = {v.strip().lower() for v in r_md.headers.get("vary", "").split(",")}
    add(
        "agentic.markdown_negotiation",
        "agentic",
        5,
        r_md.status_code == 200
        and r_md.headers.get("content-type", "").startswith("text/markdown")
        and "accept" in vary_tokens
        and int(r_md.headers.get("x-markdown-tokens", "0")) > 0,
        f"status={r_md.status_code}, ct={r_md.headers.get('content-type')}",
    )
    add(
        "agentic.http_semantics",
        "agentic",
        5,
        r_406.status_code == 406
        and r_404_md.status_code == 404
        and r_404_md.headers.get("content-type", "").startswith("text/markdown"),
        f"406={r_406.status_code}, 404_md={r_404_md.status_code}",
    )
    llms_ok = (output_dir / "llms.txt").is_file() and (output_dir / "llms-full.txt").is_file()
    add("agentic.llms_txt", "agentic", 5, llms_ok, f"llms={llms_ok}")

    skills_ok = False
    skills_idx = output_dir / ".well-known" / "agent-skills" / "index.json"
    if skills_idx.is_file():
        try:
            idx_data = json.loads(skills_idx.read_text(encoding="utf-8"))
            sk = (idx_data.get("skills") or [{}])[0]
            sk_file = output_dir / ".well-known" / "agent-skills" / str(sk.get("name", "")) / "SKILL.md"
            if sk_file.is_file():
                digest = "sha256:" + hashlib.sha256(sk_file.read_bytes()).hexdigest()
                skills_ok = sk.get("digest") == digest
        except (OSError, ValueError):
            skills_ok = False
    add("agentic.skills_digest", "agentic", 5, skills_ok, f"verified={skills_ok}")

    api_mcp_ok = (
        r_cat.status_code == 200 and "application/linkset+json" in r_cat.headers.get("content-type", "")
        and r_spec.status_code == 200 and "application/vnd.oai.openapi+json" in r_spec.headers.get("content-type", "")
        and r_pages.status_code == 200
        and r_bad.status_code == 400 and "application/problem+json" in r_bad.headers.get("content-type", "")
        and r_card.status_code == 200 and "application/mcp-server-card+json" in r_card.headers.get("content-type", "")
    )
    add("agentic.api_and_mcp", "agentic", 5, api_mcp_ok, f"cat={r_cat.status_code}, spec={r_spec.status_code}, mcp={r_card.status_code}")

    # ── 4. Security & Index Hygiene (15 pts) ──
    headers_file = output_dir / "_headers"
    csp_ok = "Content-Security-Policy" in home_html and headers_file.is_file()
    add("security.csp", "security", 5, csp_ok, f"headers_file={headers_file.is_file()}")

    html_404 = (output_dir / "404.html").read_text(encoding="utf-8") if (output_dir / "404.html").is_file() else ""
    add(
        "security.true_404_noindex",
        "security",
        5,
        r_404_html.status_code == 404 and "noindex" in html_404,
        f"status={r_404_html.status_code}",
    )

    stripped = strip_page_content(sample_html or home_html)
    add(
        "security.auth_strip",
        "security",
        5,
        '<div id="root"></div>' in stripped and "aiui-boot-data" not in stripped,
        "verified strip_page_content removes SSR & boot data",
    )

    # ── 5. HTML Quality, A11y & Token Efficiency (15 pts) ──
    lang_m = _HTML_LANG_RE.search(home_html)
    add(
        "html.landmarks_and_lang",
        "html",
        5,
        bool(lang_m and "<main" in home_html and "<nav" in home_html),
        f"lang={lang_m.group(1) if lang_m else None}",
    )
    no_xss = 'href="javascript:' not in home_html and 'href="javascript:' not in sample_html
    add("html.safe_links", "html", 5, no_xss, "no javascript: hrefs in SSR HTML")

    boot_m = re.search(rf'<script[^>]+id="{boot_data.ID}"[^>]*>(.*?)</script>', home_html, re.S)
    boot_bytes = len(boot_m.group(1).encode("utf-8")) if boot_m else 0
    ratio = _visible_text_ratio(sample_html or home_html)
    add(
        "html.boot_budget_and_ratio",
        "html",
        5,
        boot_bytes <= boot_data.MAX_BYTES + 2048 and ratio >= 0.05,
        f"boot_bytes={boot_bytes} (cap={boot_data.MAX_BYTES}), text_ratio={ratio:.1%}",
    )

    earned = sum(c.points for c in checks if c.passed)
    available = sum(c.points for c in checks)
    score = round(100 * earned / available) if available else 0
    categories: dict[str, dict[str, int]] = {}
    for c in checks:
        cat = categories.setdefault(c.category, {"earned": 0, "available": 0})
        cat["available"] += c.points
        if c.passed:
            cat["earned"] += c.points
    return {
        "score": score,
        "grade": _grade(score),
        "earned": earned,
        "available": available,
        "categories": {
            k: round(100 * v["earned"] / v["available"]) if v["available"] else 0
            for k, v in categories.items()
        },
        "failed": [asdict(c) for c in checks if not c.passed],
        "checks": [asdict(c) for c in checks],
    }


def _extract_json(raw: str) -> dict[str, Any]:
    start = raw.find("{")
    if start < 0:
        return {}
    try:
        data = json.loads(raw[start:])
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def parse_external_tool_output(tool: str, stdout: str) -> dict[str, Any]:
    """Normalize JSON output from supported external SEO/agentic/security CLIs."""
    data = _extract_json(stdout)
    if not data:
        return {"tool": tool, "score": None, "grade": None, "ok": False}
    if tool == "seomator":
        score = data.get("overallScore") if data.get("overallScore") is not None else data.get("score")
        return {"tool": tool, "score": score, "grade": _grade(int(score)) if isinstance(score, (int, float)) else None, "ok": score is not None}
    if tool == "squirrelscan":
        sc = data.get("score") or {}
        score = sc.get("overall") if isinstance(sc, dict) else sc
        grade = sc.get("grade") if isinstance(sc, dict) else None
        return {"tool": tool, "score": score, "grade": grade, "ok": score is not None}
    if tool == "agentmarkup":
        sc = data.get("score") or {}
        score = sc.get("score") if isinstance(sc, dict) else sc
        grade = sc.get("grade") if isinstance(sc, dict) else None
        return {"tool": tool, "score": score, "grade": grade, "ok": score is not None}
    if tool == "geo-audit":
        score = data.get("score")
        return {"tool": tool, "score": score, "grade": data.get("grade"), "ok": score is not None}
    if tool == "mdn-observatory":
        scan = data.get("scan") or data
        score = scan.get("score")
        return {"tool": tool, "score": score, "grade": scan.get("grade"), "ok": score is not None}
    if tool == "is-agentic":
        score = data.get("score")
        return {"tool": tool, "score": score, "grade": _grade(int(score)) if isinstance(score, (int, float)) else None, "ok": score is not None}
    return {"tool": tool, "score": data.get("score"), "grade": data.get("grade"), "ok": data.get("score") is not None}


def run_external_benchmarks(
    target_url: str,
    *,
    tools: Sequence[str] = ("seomator", "squirrelscan", "geo-audit", "agentmarkup", "mdn-observatory", "is-agentic"),
    timeout: int = 120,
    max_pages: int = 10,
) -> dict[str, Any]:
    """Run external npx SEO/agentic/security CLIs against ``target_url`` and aggregate scores."""
    url = target_url.strip()
    parsed_url = urlparse(url)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc or url.startswith("-"):
        raise ValueError(f"target_url must be a valid http(s) URL, got: {target_url!r}")
    host = parsed_url.netloc
    pages = max(1, int(max_pages))
    commands: dict[str, list[str]] = {
        "seomator": ["npx", "-y", "@seomator/seo-audit", "audit", url, "--max-pages", str(pages), "--format", "json"],
        "squirrelscan": ["npx", "-y", "squirrelscan", "audit", url, "--max-pages", str(pages), "-f", "json"],
        "geo-audit": ["npx", "-y", "llms-txt-geo-audit", url, "--json"],
        "agentmarkup": ["npx", "-y", "@agentmarkup/audit", url, "--score", "--json", "--timeout", "15000"],
        "mdn-observatory": ["npx", "-y", "@mdn/mdn-http-observatory", host],
        "is-agentic": ["npx", "-y", "is-agentic", url, "--json"],
    }
    results: list[dict[str, Any]] = []
    for tool in tools:
        cmd = commands.get(tool)
        if not cmd:
            continue
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            parsed = parse_external_tool_output(tool, proc.stdout)
            parsed["returncode"] = proc.returncode
            results.append(parsed)
        except (OSError, subprocess.TimeoutExpired) as exc:
            results.append({"tool": tool, "score": None, "grade": None, "ok": False, "error": str(exc)})
    scored = [r["score"] for r in results if isinstance(r.get("score"), (int, float))]
    avg = round(sum(min(100, s) for s in scored) / len(scored)) if scored else None
    return {"target": target_url, "average_score": avg, "results": results}
