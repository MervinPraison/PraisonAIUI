"""Compile-aligned documentation page inventory for local editors and CMS tools.

Exposes :class:`DocPageInfo`, :func:`build_docs_inventory`, and
:func:`list_docs_pages` so local tools (such as CMS editors or link/content
checkers) obtain the exact canonical routes, titles, checkout-relative source
paths, and editability classifications that ``aiui build`` publishes — without
re-implementing config loading, ``.aiuiignore`` rules, snippet/variable
expansion, or generated-page detection.

Source paths are intentionally returned only by this local tooling API and are
never emitted into public build manifests.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Optional

if TYPE_CHECKING:
    from praisonaiui.compiler.compiler import Compiler

DocPageKind = Literal["editable", "generated", "alias"]


@dataclass(frozen=True)
class DocPageInfo:
    """One page or route entry in a compiled PraisonAIUI docs site."""

    route: str
    title: str
    source_path: Optional[str]
    kind: DocPageKind
    editable: bool
    target: Optional[str] = None
    hidden: bool = False

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "route": self.route,
            "title": self.title,
            "source_path": self.source_path,
            "kind": self.kind,
            "editable": self.editable,
            "hidden": self.hidden,
        }
        if self.target is not None:
            out["target"] = self.target
        return out


def _canonical_route(base: str, slug: str) -> str:
    clean_base = base.rstrip("/")
    clean_slug = slug.lstrip("/")
    if not clean_base:
        return f"/{clean_slug}" if clean_slug else "/"
    return f"{clean_base}/{clean_slug}" if clean_slug else clean_base


def _relative_source(path: Path, base_path: Path) -> str:
    try:
        return path.resolve().relative_to(base_path.resolve()).as_posix()
    except ValueError:
        return Path(os.path.relpath(path, base_path)).as_posix()


def build_docs_inventory(compiler: Compiler) -> list[DocPageInfo]:
    """Return the compile-aligned inventory of editable, generated, and alias routes."""
    from praisonaiui.compiler import redirects as rd

    docs_cfg = compiler.config.content.docs if compiler.config.content else None
    base = compiler.config.site.route_base_docs.rstrip("/")

    if compiler._api is None:
        from praisonaiui.compiler.openapi import load_config_specs

        specs = load_config_specs(compiler.config, compiler.base_path)
        compiler._api = compiler._api_reference(specs)

    entries: list[DocPageInfo] = []
    page_routes: set[str] = set()

    # 1. Editable Markdown/MDX source pages scanned with compiler excludes, .aiuiignore,
    #    numbered-folder stripping, index_files, and expanded snippets/variables.
    if docs_cfg is not None:
        for page in compiler._published_pages():
            route = _canonical_route(base, page.slug)
            page_routes.add(route.rstrip("/") or "/")
            entries.append(
                DocPageInfo(
                    route=route,
                    title=page.title,
                    source_path=_relative_source(page.path, compiler.base_path),
                    kind="editable",
                    editable=True,
                    hidden=bool(page.hidden),
                )
            )

    # 2. Generated API / OpenAPI pages (never editable Markdown on disk).
    if compiler._api is not None:
        for gen in compiler._api.pages:
            route = _canonical_route(base, gen.slug)
            if route in page_routes:
                continue
            page_routes.add(route.rstrip("/") or "/")
            entries.append(
                DocPageInfo(
                    route=route,
                    title=gen.title,
                    source_path=None,
                    kind="generated",
                    editable=False,
                    hidden=bool(gen.hidden),
                )
            )

    # 3. Root / docs-base index aliases matching Compiler._page_routes().
    index_route = f"{base}/index" if base else "/index"
    if index_route in page_routes:
        index_title = next((e.title for e in entries if e.route == index_route), "Home")
        for alias_route in sorted({r for r in ("/", base or "/") if r != index_route}):
            if alias_route not in page_routes:
                page_routes.add(alias_route)
                entries.append(
                    DocPageInfo(
                        route=alias_route,
                        title=index_title,
                        source_path=None,
                        kind="alias",
                        editable=False,
                        target=index_route,
                    )
                )

    # 4. Active redirect aliases (exact rules not shadowed by real pages). Pattern
    #    rules (``/old/:slug*``) are not concrete routes, so they are left out.
    for rule in rd.active_rules(compiler.config.redirects, page_routes):
        src = rd._norm(rule.source)
        if not rd.is_exact(rule.source) or src in page_routes:
            continue
        entries.append(
            DocPageInfo(
                route=src,
                title="",
                source_path=None,
                kind="alias",
                editable=False,
                target=rule.destination,
            )
        )

    entries.sort(key=lambda item: (item.route, item.kind))
    return entries


def list_docs_pages(
    config_path: Optional[Path | str] = None,
    *,
    base_path: Optional[Path | str] = None,
) -> list[DocPageInfo]:
    """Load a PraisonAIUI docs config and return its compile-aligned page inventory.

    Args:
        config_path: Path to ``aiui.yaml`` (or directory containing ``aiui.yaml`` /
            ``aiui.template.yaml``). Defaults to the current working directory.
        base_path: Optional project checkout root (defaults to the config file's parent).
    """
    from praisonaiui.compiler.compiler import Compiler
    from praisonaiui.schema.loader import load_config_file
    from praisonaiui.schema.models import Config

    resolved_cfg: Optional[Path]
    if config_path is None:
        search_dir = Path(base_path).resolve() if base_path is not None else Path.cwd()
        resolved_cfg = _find_config(search_dir)
    else:
        cand = Path(config_path).resolve()
        resolved_cfg = _find_config(cand) if cand.is_dir() else cand

    if resolved_cfg is None or not resolved_cfg.is_file():
        raise FileNotFoundError(
            f"PraisonAIUI config file not found at {config_path or Path.cwd()}"
        )

    cfg = Config.model_validate(load_config_file(resolved_cfg))
    root = Path(base_path).resolve() if base_path is not None else resolved_cfg.parent
    return Compiler(cfg, base_path=root).inventory()


def _find_config(directory: Path) -> Optional[Path]:
    for name in ("aiui.yaml", "aiui.template.yaml"):
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


__all__ = ["DocPageInfo", "DocPageKind", "build_docs_inventory", "list_docs_pages"]
