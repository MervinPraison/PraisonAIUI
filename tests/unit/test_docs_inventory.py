"""Tests for compile-aligned docs inventory (Compiler.inventory / aiui.list_docs_pages)."""

from __future__ import annotations

import json
from pathlib import Path

import praisonaiui as aiui
from praisonaiui.compiler.compiler import Compiler
from praisonaiui.schema.loader import load_config_file
from praisonaiui.schema.models import Config


def test_docs_inventory_matches_strict_build_with_numbered_dirs_ignore_snippets_and_aliases(tmp_path: Path):
    docs = tmp_path / "docs"
    (docs / "01-guides").mkdir(parents=True)
    (docs / "internal").mkdir(parents=True)
    (docs / "snippets").mkdir()
    (docs / "snippets" / "intro.mdx").write_text("Shared intro line.", encoding="utf-8")

    (docs / "index.md").write_text(
        "---\ntitle: {{product}} Home\n---\n\n# {{product}} Home\n\n<Snippet file=\"intro.mdx\" />\n",
        encoding="utf-8",
    )
    (docs / "01-guides" / "02-setup.md").write_text(
        "# Setup Guide\n\nFollow these steps.\n",
        encoding="utf-8",
    )
    (docs / "draft-ignored.md").write_text("# Should be ignored via .aiuiignore\n", encoding="utf-8")
    (docs / "internal" / "secret.md").write_text("# Excluded via config\n", encoding="utf-8")
    (tmp_path / ".aiuiignore").write_text("draft-ignored.md\n", encoding="utf-8")

    # Minimal OpenAPI spec so the compiler also emits a generated API reference page.
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Demo API", "version": "1.0.0"},
        "paths": {
            "/v1/items": {
                "get": {
                    "summary": "List items",
                    "responses": {"200": {"description": "OK"}},
                }
            }
        },
    }
    (tmp_path / "openapi.json").write_text(json.dumps(spec), encoding="utf-8")

    (tmp_path / "aiui.yaml").write_text(
        """schemaVersion: 1
site:
  title: Inventory Test
  routeBaseDocs: /kb
variables:
  product: PraisonAI
api:
  openapi: openapi.json
redirects:
  - source: /legacy-setup
    destination: /kb/guides/setup
    permanent: true
  - source: /legacy/:slug*
    destination: /kb/guides/:slug*
content:
  docs:
    dir: ./docs
    include:
      - "**/*.md"
    exclude:
      - "internal/**"
""",
        encoding="utf-8",
    )

    # Compare inventory against real strict compile output.
    cfg = Config.model_validate(load_config_file(tmp_path / "aiui.yaml"))
    compiler = Compiler(cfg, base_path=tmp_path)
    out_dir = tmp_path / "dist"
    result = compiler.compile(out_dir)
    assert result.success, result.error

    entries = aiui.list_docs_pages(tmp_path)
    by_route = {e.route: e for e in entries}

    # 1. Editable Markdown pages: numbered prefixes stripped, variables expanded, relative paths.
    assert "/kb/index" in by_route
    assert by_route["/kb/index"].kind == "editable"
    assert by_route["/kb/index"].editable is True
    assert by_route["/kb/index"].title == "PraisonAI Home"
    assert by_route["/kb/index"].source_path == "docs/index.md"

    assert "/kb/guides/setup" in by_route
    assert by_route["/kb/guides/setup"].kind == "editable"
    assert by_route["/kb/guides/setup"].editable is True
    assert by_route["/kb/guides/setup"].source_path == "docs/01-guides/02-setup.md"
    assert (out_dir / "kb" / "guides" / "setup.html").is_file()

    # 2. Ignored (.aiuiignore) and excluded (config exclude) pages never appear.
    assert not any("draft-ignored" in e.route for e in entries)
    assert not any("secret" in e.route for e in entries)

    # 3. Generated OpenAPI pages appear as generated (editable=False, source_path=None).
    generated = [e for e in entries if e.kind == "generated"]
    assert generated, "expected at least one generated OpenAPI page"
    assert all(e.editable is False and e.source_path is None for e in generated)

    # 4. Index root aliases and redirects appear as aliases (never editable).
    assert by_route["/"].kind == "alias"
    assert by_route["/"].editable is False
    assert by_route["/"].target == "/kb/index"
    assert by_route["/kb"].kind == "alias"
    assert by_route["/kb"].target == "/kb/index"
    assert by_route["/legacy-setup"].kind == "alias"
    assert by_route["/legacy-setup"].editable is False
    assert by_route["/legacy-setup"].target == "/kb/guides/setup"
    # Pattern redirects are not concrete routes and stay out of the inventory.
    assert not any(":" in e.route or "legacy/" in e.route for e in entries)

    # 5. Public compiled manifests never leak local filesystem source_path entries.
    nav_text = (out_dir / "docs-nav.json").read_text(encoding="utf-8")
    assert "01-guides/02-setup.md" not in nav_text
