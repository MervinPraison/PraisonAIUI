"""Opt-in integration benchmark running external npx SEO/agentic CLIs against a live SDK server.

Skipped by default in offline CI. Enable explicitly with::

    RUN_SEO_BENCHMARKS=1 pytest tests/integration/test_external_seo_benchmarks.py -v
"""

from __future__ import annotations

import os
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from praisonaiui.compiler import Compiler
from praisonaiui.compiler.seo_benchmark import run_external_benchmarks
from praisonaiui.schema.models import Config
from praisonaiui.site_app import create_site_app

pytestmark = pytest.mark.skipif(
    not os.environ.get("RUN_SEO_BENCHMARKS"),
    reason="Set RUN_SEO_BENCHMARKS=1 to run external npx SEO/agentic CLI benchmarks.",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_localhost_sdk_build_passes_external_seo_clis(tmp_path: Path) -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "index.md").write_text(
        "---\ntitle: SDK Benchmark\ndescription: Evaluate PraisonAIUI with real external SEO CLIs.\n---\n\n"
        "# SDK Benchmark\n\n"
        + ("PraisonAIUI generates semantic HTML, canonical URLs, sitemaps, and Markdown twins. " * 20)
        + "\n",
        encoding="utf-8",
    )
    cfg = Config.model_validate({
        "site": {"title": "SDK Benchmark", "description": "Evaluate PraisonAIUI SEO and agentic readiness."},
        "seo": {"siteUrl": base_url, "ogImages": False},
        "content": {"docs": {"dir": "docs"}},
        "templates": {"docs": {"layout": "Default", "slots": {}}},
        "routes": [{"match": "/docs/**", "template": "docs"}],
    })
    out = tmp_path / "site"
    assert Compiler(cfg, base_path=tmp_path).compile(out).success

    server = uvicorn.Server(uvicorn.Config(create_site_app(out, mode="full"), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if server.started:
                break
            time.sleep(0.1)
        assert server.started, f"Local benchmark server failed to start on {base_url}"
        report = run_external_benchmarks(base_url, tools=("seomator",), max_pages=5)
        seomator = report["results"][0]
        assert seomator["ok"] and seomator["score"] >= 85, report
    finally:
        server.should_exit = True
        thread.join(timeout=5)
