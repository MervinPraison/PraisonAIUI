#!/usr/bin/env python3
"""Run PraisonAIUI's built-in SEO/Agentic scorecard and optional external CLI benchmarks.

Examples:
    # Fast offline SDK build evaluation (0-100 scorecard)
    python3 scripts/seo_benchmark.py --build-dir ./dist --min-score 95

    # Run external CLIs against a live deployed PraisonAIUI site
    python3 scripts/seo_benchmark.py --url https://ui.praison.ai --external --min-score 85 --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from praisonaiui.compiler.seo_benchmark import evaluate_site_build, run_external_benchmarks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate PraisonAIUI SEO, Schema, Security & Agentic readiness.")
    parser.add_argument("--build-dir", type=Path, help="Compiled static build directory to evaluate offline.")
    parser.add_argument("--url", help="Target URL for external CLI benchmarks (e.g. https://ui.praison.ai).")
    parser.add_argument(
        "--external",
        action="store_true",
        help="Invoke external npx CLIs (@seomator/seo-audit, squirrelscan, llms-txt-geo-audit, @agentmarkup/audit, MDN Observatory, is-agentic).",
    )
    parser.add_argument(
        "--tools",
        default="seomator,squirrelscan,geo-audit,agentmarkup,mdn-observatory,is-agentic",
        help="Comma-separated external tools to run with --external.",
    )
    parser.add_argument("--min-score", type=int, default=90, help="Fail with exit code 1 if score is below this threshold.")
    parser.add_argument("--max-pages", type=int, default=10, help="Max pages per crawl for crawler CLIs.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON output.")
    args = parser.parse_args(argv)

    if not args.build_dir and not args.external:
        parser.error("Provide --build-dir and/or --external with --url.")

    report: dict[str, object] = {}
    failed = False

    if args.build_dir:
        local = evaluate_site_build(args.build_dir)
        report["local"] = local
        if local["score"] < args.min_score:
            failed = True

    if args.external:
        if not args.url:
            parser.error("--external requires --url.")
        tools = [t.strip() for t in args.tools.split(",") if t.strip()]
        ext = run_external_benchmarks(args.url, tools=tools, max_pages=args.max_pages)
        report["external"] = ext
        avg = ext.get("average_score")
        if not ext.get("all_ok") or avg is None or avg < args.min_score:
            failed = True

    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        if "local" in report:
            loc = report["local"]
            print(f"Local SDK Benchmark: {loc['score']}/100 ({loc['grade']}) categories={loc['categories']}")
            for f in loc["failed"]:
                print(f"  FAIL {f['id']}: {f['detail']}")
        if "external" in report:
            ext = report["external"]
            print(f"External Benchmarks ({ext['target']}): avg={ext['average_score']}/100")
            for r in ext["results"]:
                print(f"  - {r['tool']:16} score={r['score']} grade={r['grade']} ok={r['ok']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
