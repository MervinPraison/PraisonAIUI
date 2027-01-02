"""Deterministic SDK SEO, Schema.org, Agentic, Security & HTML benchmark gate."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from praisonaiui.compiler import Compiler, boot_data
from praisonaiui.compiler.seo_benchmark import (
    evaluate_site_build,
    parse_external_tool_output,
    run_external_benchmarks,
)
from praisonaiui.schema.models import Config


def _build_benchmark_site(tmp_path: Path) -> Path:
    docs = tmp_path / "docs"
    (docs / "guide").mkdir(parents=True)
    (docs / "index.md").write_text(
        """---
title: Benchmark Docs
description: Production-grade Python UI and documentation framework for AI agents.
layout: home
hero:
  name: Benchmark Docs
  text: Fast agent-ready documentation
  tagline: Built-in SEO, structured data, Markdown negotiation, and MCP discovery.
  actions:
    - text: Get Started
      link: guide/quickstart.md
features:
  - title: Technical SEO
    details: Canonical URLs, sitemaps, JSON-LD, and semantic SSR HTML out of the box.
    link: guide/quickstart.md
---

## Overview

Build documentation sites that rank in Google and serve clean Markdown to AI agents.
""",
        encoding="utf-8",
    )
    (docs / "guide" / "quickstart.md").write_text(
        "---\ntitle: Quickstart\ndescription: Install and deploy your first PraisonAIUI docs site in minutes.\n---\n\n"
        "# Quickstart\n\n"
        "Install PraisonAIUI and compile a complete static documentation site with full SEO and agentic discovery.\n\n"
        + ("Clear documentation paragraph explaining configuration, routing, and deployment workflows. " * 25)
        + "\n",
        encoding="utf-8",
    )
    cfg = Config.model_validate({
        "site": {"title": "Benchmark Docs", "description": "Agent-ready Python docs framework."},
        "navbar": {"primary": {"type": "button", "label": "Quickstart", "href": "/docs/guide/quickstart"}},
        "footer": {
            "links": [{"header": "Docs", "items": [{"label": "Quickstart", "href": "/docs/guide/quickstart"}]}],
        },
        "seo": {
            "siteUrl": "https://bench.example.test",
            "siteType": "content",
            "ogImages": False,
            "contentSignals": {"search": True, "aiInput": True, "aiTrain": True},
            "organization": {
                "name": "Benchmark Org",
                "url": "https://example.test",
                "description": "Builds open-source agentic UI frameworks.",
                "email": "support@example.test",
            },
        },
        "content": {"docs": {"dir": "docs"}},
        "templates": {"docs": {"layout": "ThreeColumnLayout", "slots": {}}},
        "routes": [{"match": "/docs/**", "template": "docs"}],
    })
    out = tmp_path / "site"
    res = Compiler(cfg, base_path=tmp_path).compile(out)
    assert res.success, res.error
    return out


def test_sdk_build_achieves_perfect_seo_and_agentic_benchmark(tmp_path: Path) -> None:
    out = _build_benchmark_site(tmp_path)
    report = evaluate_site_build(out, sample_route="/docs/guide/quickstart")
    assert report["failed"] == [], f"Benchmark failures: {report['failed']}"
    assert report["score"] == 100
    assert report["grade"] == "A+"
    assert report["categories"] == {
        "seo": 100,
        "schema": 100,
        "agentic": 100,
        "security": 100,
        "html": 100,
    }


def test_boot_data_cap_prevents_large_nav_bloat_in_html(tmp_path: Path) -> None:
    assert boot_data.MAX_BYTES == 24_000
    big_nav = {"items": [{"title": f"Page {i}", "path": f"/docs/page-{i}", "description": "x" * 180} for i in range(150)]}
    (tmp_path / "docs-nav.json").write_text(json.dumps(big_nav), encoding="utf-8")
    (tmp_path / "route-manifest.json").write_text(json.dumps({"routes": []}), encoding="utf-8")
    block = boot_data.script(tmp_path)
    assert "/docs-nav.json" not in block
    assert "/route-manifest.json" in block


def test_external_cli_output_parsers_normalize_scores() -> None:
    assert parse_external_tool_output("seomator", 'banner\n{"overallScore": 99}') == {
        "tool": "seomator", "score": 99, "grade": "A+", "ok": True,
    }
    assert parse_external_tool_output("squirrelscan", '{"score": {"overall": 88, "grade": "B"}}') == {
        "tool": "squirrelscan", "score": 88, "grade": "B", "ok": True,
    }
    assert parse_external_tool_output("agentmarkup", '{"score": {"score": 100, "grade": "A+"}}') == {
        "tool": "agentmarkup", "score": 100, "grade": "A+", "ok": True,
    }
    assert parse_external_tool_output("geo-audit", '{"score": 100, "grade": "A+"}') == {
        "tool": "geo-audit", "score": 100, "grade": "A+", "ok": True,
    }
    assert parse_external_tool_output("mdn-observatory", '{"scan": {"score": 120, "grade": "A+"}}') == {
        "tool": "mdn-observatory", "score": 120, "grade": "A+", "ok": True,
    }
    assert parse_external_tool_output("is-agentic", '{"score": 100}') == {
        "tool": "is-agentic", "score": 100, "grade": "A+", "ok": True,
    }
    assert parse_external_tool_output("seomator", 'log {not json}\n{"overallScore": 98}')["score"] == 98
    assert parse_external_tool_output("geo-audit", '{"score": true}')["ok"] is False


def test_benchmark_input_guards_and_cli_runner(tmp_path: Path) -> None:
    out = _build_benchmark_site(tmp_path)
    with pytest.raises(ValueError, match="escapes output_dir"):
        evaluate_site_build(out, sample_route="../../etc/passwd")
    with pytest.raises(ValueError, match="escapes output_dir"):
        evaluate_site_build(out, docs_base="../../etc")
    with pytest.raises(FileNotFoundError, match="sample_route not found"):
        evaluate_site_build(out, sample_route="/docs/nonexistent")
    for bad_url in ("--malicious-flag", "file:///etc/passwd", "https://--help", "https://user:pass@example.com", "https://a.com/x y"):
        with pytest.raises(ValueError, match="http\\(s\\) URL"):
            run_external_benchmarks(bad_url)
    with pytest.raises(ValueError, match="Unknown benchmark tool"):
        run_external_benchmarks("https://ui.praison.ai", tools=("nonexistent-tool",))

    repo_root = Path(__file__).resolve().parents[2]
    script = repo_root / "scripts" / "seo_benchmark.py"
    env = {**os.environ, "PYTHONPATH": str(repo_root / "src")}
    proc = subprocess.run(
        [sys.executable, str(script), "--build-dir", str(out), "--min-score", "100", "--json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["local"]["score"] == 100
    assert data["local"]["grade"] == "A+"
