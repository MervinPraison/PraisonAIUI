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
import math
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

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
    try:
        from starlette.testclient import TestClient
    except (ImportError, RuntimeError) as exc:
        raise RuntimeError(
            "evaluate_site_build requires httpx (`pip install httpx` or `pip install 'aiui[dev]'`)."
        ) from exc

    checks: list[BenchmarkCheck] = []
    root = output_dir.resolve()

    def add(cid: str, category: str, points: int, passed: bool, detail: str) -> None:
        checks.append(BenchmarkCheck(cid, category, points, bool(passed), detail))

    index_path = output_dir / "index.html"
    home_html = index_path.read_text(encoding="utf-8") if index_path.is_file() else ""
    docs_dir = (root / docs_base.strip("/")).resolve()
    if not docs_dir.is_relative_to(root):
        raise ValueError(f"docs_base escapes output_dir: {docs_base!r}")

    sample_file: Path | None = None
    if sample_route is not None:
        rel_route = sample_route.strip("/").removesuffix(".html")
        candidates = (
            [root / "index.html"]
            if not rel_route
            else [root / f"{rel_route}.html", root / rel_route / "index.html"]
        )
        for cand in candidates:
            resolved = cand.resolve()
            if not resolved.is_relative_to(root):
                raise ValueError(f"sample_route escapes output_dir: {sample_route!r}")
            if resolved.is_file():
                sample_file = resolved
                break
        if sample_file is None:
            raise FileNotFoundError(f"sample_route not found in build output: {sample_route!r}")
    elif docs_dir.is_dir():
        for p in sorted(docs_dir.rglob("*.html")):
            if p == docs_dir / "index.html":
                continue
            if '<meta http-equiv="refresh"' not in p.read_text(encoding="utf-8"):
                sample_file = p.resolve()
                break

    sample_html = sample_file.read_text(encoding="utf-8") if sample_file and sample_file.is_file() else ""
    if sample_file and sample_file.is_file():
        rel_posix = sample_file.relative_to(root).as_posix()
        if rel_posix == "index.html":
            sample_path: str | None = "/"
        elif rel_posix.endswith("/index.html"):
            sample_path = "/" + rel_posix.removesuffix("/index.html")
        else:
            sample_path = "/" + rel_posix.removesuffix(".html")
    else:
        sample_path = None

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
    lastmod_ok = ("<lastmod>" not in sitemap_xml) or bool(re.search(r"<lastmod>\d{4}-\d{2}-\d{2}", sitemap_xml))
    add(
        "seo.sitemap_valid",
        "seo",
        5,
        "<urlset" in sitemap_xml and "<loc>https://" in sitemap_xml and lastmod_ok,
        f"bytes={len(sitemap_xml)}",
    )

    robots_path = output_dir / "robots.txt"
    robots_txt = robots_path.read_text(encoding="utf-8") if robots_path.is_file() else ""
    blocks_root = bool(re.search(r"(?m)^Disallow:\s*/\s*$", robots_txt))
    add(
        "seo.robots_ai_allowed",
        "seo",
        5,
        "Sitemap:" in robots_txt and not blocks_root,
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
    try:
        md_tokens = int(r_md.headers.get("x-markdown-tokens", "0"))
    except ValueError:
        md_tokens = 0
    add(
        "agentic.markdown_negotiation",
        "agentic",
        5,
        r_md.status_code == 200
        and r_md.headers.get("content-type", "").startswith("text/markdown")
        and "accept" in vary_tokens
        and md_tokens > 0,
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
            skills = idx_data.get("skills") if isinstance(idx_data, dict) else None
            sk = skills[0] if isinstance(skills, list) and skills and isinstance(skills[0], dict) else {}
            sk_name = str(sk.get("name", ""))
            sk_file = (root / ".well-known" / "agent-skills" / sk_name / "SKILL.md").resolve()
            if sk_name and sk_file.is_relative_to(root) and sk_file.is_file():
                digest = "sha256:" + hashlib.sha256(sk_file.read_bytes()).hexdigest()
                skills_ok = sk.get("digest") == digest
        except (OSError, ValueError, TypeError, AttributeError):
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
    boot_ok = True
    max_entry_bytes = 0
    if boot_m:
        try:
            boot_payload = json.loads(boot_m.group(1).replace("\\u003c", "<"))
            if isinstance(boot_payload, dict):
                for val in boot_payload.values():
                    entry_len = len(json.dumps(val).encode("utf-8"))
                    max_entry_bytes = max(max_entry_bytes, entry_len)
                    if entry_len > boot_data.MAX_BYTES + 2048:
                        boot_ok = False
        except ValueError:
            boot_ok = False
    ratio = _visible_text_ratio(sample_html or home_html)
    add(
        "html.boot_budget_and_ratio",
        "html",
        5,
        boot_ok and ratio >= 0.05,
        f"max_entry_bytes={max_entry_bytes} (cap={boot_data.MAX_BYTES}), text_ratio={ratio:.1%}",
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
    decoder = json.JSONDecoder()
    idx = 0
    while True:
        start = raw.find("{", idx)
        if start < 0:
            return {}
        try:
            data, _ = decoder.raw_decode(raw, start)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
        idx = start + 1


def _numeric_score(val: Any) -> int | float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        return None
    return val


def parse_external_tool_output(tool: str, stdout: str) -> dict[str, Any]:
    """Normalize JSON output from supported external SEO/agentic/security CLIs."""
    data = _extract_json(stdout)
    if not data:
        return {"tool": tool, "score": None, "grade": None, "ok": False}
    if tool == "seomator":
        score = _numeric_score(data.get("overallScore") if data.get("overallScore") is not None else data.get("score"))
        return {"tool": tool, "score": score, "grade": _grade(int(score)) if score is not None else None, "ok": score is not None}
    if tool == "squirrelscan":
        sc = data.get("score")
        score = _numeric_score(sc.get("overall") if isinstance(sc, dict) else sc)
        grade = sc.get("grade") if isinstance(sc, dict) else None
        return {"tool": tool, "score": score, "grade": grade, "ok": score is not None}
    if tool == "agentmarkup":
        sc = data.get("score")
        score = _numeric_score(sc.get("score") if isinstance(sc, dict) else sc)
        grade = sc.get("grade") if isinstance(sc, dict) else None
        return {"tool": tool, "score": score, "grade": grade, "ok": score is not None}
    if tool == "geo-audit":
        score = _numeric_score(data.get("score"))
        return {"tool": tool, "score": score, "grade": data.get("grade"), "ok": score is not None}
    if tool == "mdn-observatory":
        scan = data.get("scan") if isinstance(data.get("scan"), dict) else data
        score = _numeric_score(scan.get("score"))
        return {"tool": tool, "score": score, "grade": scan.get("grade"), "ok": score is not None}
    if tool == "is-agentic":
        score = _numeric_score(data.get("score"))
        return {"tool": tool, "score": score, "grade": _grade(int(score)) if score is not None else None, "ok": score is not None}
    score = _numeric_score(data.get("score"))
    return {"tool": tool, "score": score, "grade": data.get("grade"), "ok": score is not None}


def run_external_benchmarks(
    target_url: str,
    *,
    tools: Sequence[str] = ("seomator", "squirrelscan", "geo-audit", "agentmarkup", "mdn-observatory", "is-agentic"),
    timeout: int = 120,
    max_pages: int = 10,
) -> dict[str, Any]:
    """Run external npx SEO/agentic/security CLIs against ``target_url`` and aggregate scores."""
    url = target_url.strip()
    if any(c.isspace() or ord(c) < 32 for c in url) or url.startswith("-"):
        raise ValueError(f"target_url must be a valid http(s) URL, got: {target_url!r}")
    parsed_url = urlparse(url)
    hostname = parsed_url.hostname or ""
    if (
        parsed_url.scheme not in ("http", "https")
        or not hostname
        or hostname.startswith("-")
        or parsed_url.username is not None
        or parsed_url.password is not None
    ):
        raise ValueError(f"target_url must be a valid http(s) URL without credentials, got: {target_url!r}")
    pages = max(1, int(max_pages))
    commands: dict[str, list[str]] = {
        "seomator": ["npx", "-y", "@seomator/seo-audit", "audit", url, "--max-pages", str(pages), "--format", "json"],
        "squirrelscan": ["npx", "-y", "squirrelscan", "audit", url, "--max-pages", str(pages), "-f", "json"],
        "geo-audit": ["npx", "-y", "llms-txt-geo-audit", url, "--json"],
        "agentmarkup": ["npx", "-y", "@agentmarkup/audit", url, "--score", "--json", "--timeout", "15000"],
        "mdn-observatory": ["npx", "-y", "@mdn/mdn-http-observatory", hostname],
        "is-agentic": ["npx", "-y", "is-agentic", url, "--json"],
    }
    unknown = [t for t in tools if t not in commands]
    if unknown:
        raise ValueError(f"Unknown benchmark tool(s): {', '.join(unknown)}. Valid: {', '.join(commands)}")
    results: list[dict[str, Any]] = []
    for tool in tools:
        cmd = commands[tool]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            parsed = parse_external_tool_output(tool, proc.stdout)
            parsed["returncode"] = proc.returncode
            results.append(parsed)
        except (OSError, subprocess.TimeoutExpired) as exc:
            results.append({"tool": tool, "score": None, "grade": None, "ok": False, "error": str(exc)})
    scored = [r["score"] for r in results if isinstance(r.get("score"), (int, float)) and not isinstance(r.get("score"), bool)]
    avg = round(sum(min(100, s) for s in scored) / len(scored)) if scored else None
    all_ok = bool(results) and all(r.get("ok") for r in results)
    return {"target": url, "average_score": avg, "all_ok": all_ok, "results": results}
