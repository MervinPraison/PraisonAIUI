"""Main compiler - orchestrates the build process."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from praisonaiui.compiler import access as docs_access
from praisonaiui.compiler import agent_markdown as am
from praisonaiui.compiler import (
    agent_skills,
    boot_data,
    branding,
    changelog,
    cloudflare_worker,
    code_theme,
    csp,
    docs_api,
    integrations,
    prerender,
    site_assets,
)
from praisonaiui.compiler import components as site_components
from praisonaiui.compiler import languages as lang
from praisonaiui.compiler import og_image as og
from praisonaiui.compiler import redirects as rd
from praisonaiui.compiler import seo as head
from praisonaiui.compiler.content_lint import (
    ContentIssue,
    accent_contrast,
    check_classes,
    check_pages,
    check_raw_html,
    nav_icons,
)
from praisonaiui.compiler.docs_home import docs_home_from_frontmatter
from praisonaiui.compiler.docs_scanner import SNIPPETS_EXCLUDE, DocPage, DocsScanner
from praisonaiui.compiler.docs_tags import lint_pages, unknown_tags
from praisonaiui.compiler.llms import write_llms_files
from praisonaiui.compiler.nav_builder import (
    NavBuilder,
    external_url,
    manual_entries,
    nav_divisions,
    nav_trails,
)
from praisonaiui.compiler.nav_directory import _walk as walk_nav
from praisonaiui.compiler.nav_directory import write_directory_pages
from praisonaiui.compiler.openapi import add_spec, endpoint_ref, same_source
from praisonaiui.compiler.openapi_pages import (
    LIVE,
    api_catalog,
    build_api_reference,
    embed_markdown,
    strip_excluded,
)
from praisonaiui.compiler.playground import TRY_DIR, manual_data
from praisonaiui.compiler.publish import (
    apply_indexing,
    content_signal,
    is_excluded,
    read_ignore_file,
    robots_content,
    set_robots_meta,
    with_slash,
)
from praisonaiui.compiler.python_api import PythonApi
from praisonaiui.compiler.snippets import Snippets
from praisonaiui.compiler.versions import apply as apply_versions
from praisonaiui.compiler.versions import issues as version_issues
from praisonaiui.schema.models import LogoConfig, NavConfig, page_action_list
from praisonaiui.schema.validators import validate_config
from praisonaiui.utils import json_for_html

if TYPE_CHECKING:
    from praisonaiui.schema.models import Config


def loader_source_url(path: str) -> str:
    """The Markdown URL the docs app requests for a page route (docs/docLoader.ts: docPathToSource(canonicalDocPath())).

    ``/``, ``/docs`` and ``/docs/index`` read the docs home source; any other route reads ``<route>.source.md``.
    """
    route = path.rstrip("/") or "/"
    if route in ("/", "/docs", "/docs/index"):
        return f"/docs/index{am.SOURCE_SUFFIX}"
    return f"{route}{am.SOURCE_SUFFIX}"


@dataclass
class CompileResult:
    """Result of compilation."""

    success: bool
    files: list[str]
    error: str | None = None
    #: Docs paths left out of the output (content.docs.exclude, .aiuiignore); folders end in "/".
    excluded: list[str] = field(default_factory=list)
    #: Problems that did not stop the build, e.g. ``docs/a.md:3: <Gadget> is not a docs component …``.
    warnings: list[str] = field(default_factory=list)
    #: Things the build skipped that the author can turn on, e.g. social cards without Pillow.
    notes: list[str] = field(default_factory=list)
    #: Pages whose inlined Markdown is keyed by another URL than the docs app requests, so the
    #: page would fetch it anyway (``aiui build --strict`` fails on these). Also in ``warnings``.
    inline_mismatches: list[str] = field(default_factory=list)


class Compiler:
    """Main compiler that generates manifests from configuration."""

    def __init__(
        self, config: "Config", base_path: Path | None = None, url_base: str | None = None
    ):
        self.config = config
        self.base_path = base_path or Path.cwd()  # the project folder
        # `aiui build --base-path`: the URL path the site is published under
        # (base_path.resolve_base_path). Resolved by compile().
        self._url_base_option = url_base
        self.url_base = ""
        self._inferred_site_url: str | None = None
        self._excluded: list[str] = []
        self._inline_mismatches: list[str] = []
        self._api = None  # openapi_pages.ApiReference: endpoint pages (compile() sets it)
        self._api_sources: dict[str, Path] = {}  # route -> published source of an endpoint page
        self._route_sources: dict[str, Path] = {}  # route -> source markdown path from DocsScanner
        self._unlisted_manual_warnings: list[str] = []
        self._spec_files: list[tuple[str, str]] = []  # (title, published path) per spec
        self._has_docs_api: bool = False
        self._has_agent_skills: bool = False
        self._brand_files: dict[str, Path] = {}  # logo/favicon/background images to publish (branding.py)
        self._site_assets: site_assets.SiteAssets | None = None  # fonts, custom CSS/JS (site_assets.py)
        self._site_components: site_components.Components | None = None  # site.components (components.py)
        self._code_theme: code_theme.CodeTheme | None = None  # code block theme, grammars (code_theme.py)
        # `aiui dev` sets it: analytics and chat widgets stay off unless integrations.dev
        self.dev = False
        self._feeds: dict[str, str] = {}  # page path -> its RSS feed URL (changelog.py)
        self._og_cards: dict[str, og.Card] = {}  # page path -> its social card (og_image.py)
        # Page -> git date, kept across builds by `aiui dev` (a date only moves on commit).
        self.git_dates: dict[Path, str | None] | None = None
        self._related: dict[str, list] = {}  # page path -> its related pages (_annotate_related)
        self._titles: dict[str, str] = {}

    def compile(self, output_dir: Path, minify: bool = False) -> CompileResult:
        """
        Compile configuration and docs into manifests.

        Args:
            output_dir: Directory to write manifests
            minify: Whether to minify JSON output

        Returns:
            CompileResult with generated files
        """
        # Apply composition resolver before validation
        self._apply_composition_resolver()

        from praisonaiui.compiler.base_path import resolve_base_path

        try:
            self.url_base, self._inferred_site_url = resolve_base_path(
                self._url_base_option,
                self.config.site.base_path,
                self.config.seo.site_url if self.config.seo else None,
                self.base_path,
            )
        except ValueError as e:
            return CompileResult(success=False, files=[], error=str(e))

        # Validate first
        validation = validate_config(self.config, self.base_path)
        if not validation.valid:
            errors = "; ".join(e.message for e in validation.errors)
            return CompileResult(success=False, files=[], error=f"Validation failed: {errors}")
        self._api, self._api_sources = self._api_reference(validation.api_specs), {}
        self._lastmod_cache = {}
        self._has_llms = False

        # Install component dependencies if specified
        if self.config.dependencies and self.config.dependencies.shadcn:
            from praisonaiui.components import ensure_components

            # Let ensure_components auto-detect the frontend path
            installed, failed = ensure_components(self.config.dependencies.shadcn)
            if failed > 0:
                return CompileResult(
                    success=False, files=[], error=f"Failed to install {failed} component(s)"
                )

        # Ensure output directory exists
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / ".nojekyll").touch()
        files: list[str] = [".nojekyll"]

        indent = None if minify else 2

        # Generate docs-nav.json if docs exist
        nav: dict = {}
        notes: list[str] = []
        if self.config.content and self.config.content.docs:
            nav = self._generate_docs_nav()
            self._annotate_page_footer(nav)
            self._related = self._annotate_related(nav)
            notes = self._plan_og_cards(nav)
            self._write_json(output_dir / "docs-nav.json", nav, indent)
            files.append("docs-nav.json")

        # Generate ui-config.json (its redirects leave out those a page hides)
        self._code_theme = None  # resolved with this build's base path
        ui_config = self._generate_ui_config()
        self._site_components = None
        if self._components().tags:  # tag -> module URL (docs/CustomBlock.tsx)
            ui_config["site"]["components"] = self._components().tags
        redirects = rd.active_rules(self.config.redirects, self._page_routes(nav))
        if redirects:
            ui_config["redirects"] = [r.model_dump() for r in redirects]
        self._write_json(output_dir / "ui-config.json", ui_config, indent)
        files.append("ui-config.json")

        # Generate route-manifest.json
        route_manifest = self._generate_route_manifest()
        self._write_json(output_dir / "route-manifest.json", route_manifest, indent)
        files.append("route-manifest.json")

        # Copy viewer.html for serve command
        self._site_assets = None  # resolved again with this build's base path
        self._copy_viewer(output_dir)
        files.append("index.html")

        # Generate theme.css — always, using defaults when site.theme is None
        from praisonaiui.themes import get_radius_value, inject_theme_css

        theme = self.config.site.theme
        _, bg_light, bg_dark = branding.background(theme.background if theme else None)
        inject_theme_css(
            output_dir,
            preset=theme.preset if theme else "zinc",
            dark_mode=theme.dark_mode if theme else True,
            radius=get_radius_value(theme.radius if theme else "md"),
            accent=theme.accent if theme else None,
            accent_dark=theme.accent_dark if theme else None,
            background_image=self._css_url(self._asset(bg_light)),
            background_image_dark=self._css_url(self._asset(bg_dark)),
        )
        files.append("assets/theme.css")
        extras = self._assets()
        if extras.css or self._code().css:  # site.theme.fonts, site.theme.code
            with (output_dir / "assets" / "theme.css").open("a", encoding="utf-8") as f:
                f.write("".join(f"\n{css}" for css in (extras.css, self._code().css) if css))
        # Hide the no-JS semantic SSR subtree before first paint when JS is active (zero FOUC/CLS).
        with (output_dir / "assets" / "theme.css").open("a", encoding="utf-8") as f:
            f.write("\nhtml.aiui-js [data-aiui-ssr]{display:none}\n")
        found = self._integrations()
        if found:  # integrations: the loader beside the pages, the consent banner's CSS
            (output_dir / integrations.SCRIPT).write_text(found.script, encoding="utf-8")
            files.append(integrations.SCRIPT)
            if found.css:
                with (output_dir / "assets" / "theme.css").open("a", encoding="utf-8") as f:
                    f.write(found.css)
        if extras.inline_css:  # site.customCss as CSS text
            (output_dir / site_assets.CUSTOM_CSS).write_text(extras.inline_css, encoding="utf-8")
            files.append(site_assets.CUSTOM_CSS)

        # OpenAPI specs (loaded and checked once, by validate_config)
        self._has_docs_api = False
        self._has_agent_skills = False
        files.extend(self._write_api_specs(output_dir, validation.api_specs, indent))
        files.extend(self._write_try_data(output_dir, indent))

        # Copy docs markdown files for content loading
        warnings = [w.message for w in validation.warnings if w.category in ("navigation", "i18n")]
        warnings += [f"{i.file}: {i.message}" for i in extras.issues + self._code().issues + self._components().issues]
        if self.config.content and self.config.content.docs:
            copied = self._copy_docs(output_dir)
            if self._snippets.errors():  # a missing snippet, or one that includes itself
                return CompileResult(success=False, files=files, error="; ".join(self._snippets.errors()))
            files.extend(copied)
            warnings.extend(self.lint_docs())
            warnings.extend(self.lint_raw_html())
            warnings.extend(docs_access.build_warning(self))
        files.extend(branding.publish(self._brand_files, output_dir))  # after docs/ is rewritten
        if self._components().tags:
            files.extend(branding.publish(self._components().files, output_dir))
            files.extend(site_components.write(self._components(), output_dir))
        if self._og_cards:
            fonts = [output_dir / "assets", Path(__file__).parent.parent / "templates" / "frontend" / "assets"]
            files.extend(og.write(self._og_cards, output_dir, og.cache_dir(), fonts))

        # Generate per-route HTML pages (SPA fallback + SEO)
        if self.config.content and self.config.content.docs:
            base, site = self.config.site.route_base_docs, self._site_url() or self.url_base
            self._has_llms = (
                bool(self._site_url())
                and not self._site_noindex()
                and docs_access.page_rules(self) is None
                and any(not p.get("noindex") for p in self._collect_nav_pages(nav))
            )
            files.extend(write_directory_pages(nav, output_dir, base, site))
            files.extend(self._write_feeds(output_dir, nav))
            route_files = self._generate_route_pages(output_dir, nav)
            files.extend(route_files)
            files.extend(self._generate_sitemap(output_dir, nav))
            files.extend(self._generate_robots(output_dir))
            files.extend(docs_api.write_docs_api_files(self, output_dir, indent, nav=nav))
            skill_files = agent_skills.write_agent_skills(self, output_dir, nav)
            self._has_agent_skills = bool(skill_files)
            files.extend(skill_files)
            files.extend(write_llms_files(self, output_dir, nav))
            files.extend(self._generate_search_index(output_dir, nav))
            files.extend(docs_access.write(self, output_dir))
            files.extend(self._write_root_agent_files(output_dir))
            files.extend(cloudflare_worker.write_cloudflare_worker(self, output_dir, nav=nav))
            self._patch_homepage_seo(output_dir, nav)
            self._patch_not_found_page(output_dir)
            warnings.extend(self._unlisted_manual_warnings)
        # After every page, so a stub never takes a page's file
        files.extend(rd.write_redirects(output_dir, redirects, self.url_base, self._page_url))
        files.extend(self._write_csp(output_dir, files))  # last: it hashes every page's inline scripts

        warnings.extend(self._inline_mismatches)
        return CompileResult(success=True, files=files, excluded=self._excluded, warnings=warnings, notes=notes,
                             inline_mismatches=list(self._inline_mismatches))

    def lint_docs(self) -> list[str]:
        """Warnings for the docs pages: component tags the renderer does not know (docs_tags.py)."""
        return lint_pages((page.path for page in self._published_pages()), self.base_path, self._page_text,
                          self._components().tags)

    def lint_raw_html(self) -> list[str]:
        """``aiui build``'s warnings for raw HTML a page shows differently than written (7019) and
        classes or styles it drops (7022)."""
        out = []
        for page in self._published_pages():
            shown = page.path.relative_to(self.base_path).as_posix() if page.path.is_relative_to(self.base_path) else page.path.as_posix()
            text = self._page_text(page.path)
            out += [f"{i.code}: {i.file}:{i.line}: {i.message}" for i in check_raw_html(text, shown) + check_classes(text, shown)]
        return out

    def lint_content(self, config_file: str = "aiui.yaml", specs: dict | None = None) -> list[ContentIssue]:
        """``aiui validate``'s content checks (content_lint.py): front matter, alt text, headings, …
        ``specs``: the loaded OpenAPI specs (``validate_config``'s), for endpoint references (7012)."""
        theme = self.config.site.theme if self.config.site else None
        issues = accent_contrast(theme.accent, theme.accent_dark) if theme else []
        if self._api is None:
            self._api = self._api_reference(dict(specs or {}))
        for page, key, message in self._api.issues if self._api else []:
            text = self._snippets.read(page) if page else ""
            line = next((i + 1 for i, s in enumerate(text.splitlines()) if s.startswith(f"{key}:")), 0)
            shown = Path(os.path.relpath(page, self.base_path)).as_posix() if page else config_file
            issues.append(ContentIssue(7012, shown, line, message, "Write it as the spec has it: an HTTP "
                                       "method and the path, or webhook and its name (file name first for another spec)"))
        pages = self._published_pages()
        # A group page the build appends a directory listing to is not empty (nav_directory.py).
        base = self.config.site.route_base_docs.rstrip("/") + "/"
        nav = self._generate_docs_nav() if pages else {}
        items = walk_nav(nav.get("items", []))
        listed = frozenset(i["path"].removeprefix(base) for i in items if i.get("directory") and i.get("path") and i.get("children"))
        issues += branding.missing_images(self.config, self.base_path) + self._assets().issues + self._code().issues
        issues += self._components().issues
        moved = rd.redirect_issues(self.config.redirects, self._page_routes(nav), base, config_file)
        divisions = [d for d, _ in self.config.navigation.divisions()] if self.config.navigation else []
        from praisonaiui.compiler.related import issues as related_issues

        related = related_issues(pages, base.rstrip("/"), self._page_routes(nav),
                                lambda p: Path(os.path.relpath(p.path, self.base_path)).as_posix(),
                                lambda p: self._snippets.read(p.path))
        issues += version_issues(self.config.navigation, base)
        issues += lang.issues(self.config.navigation, self.base_path / self.config.content.docs.dir) if pages else []
        return issues + nav_icons(manual_entries(self.config)) + nav_icons(divisions) + check_pages(pages, self.base_path, listed, self._page_text) + self._snippets.issues + moved + related + docs_access.issues(self, config_file)

    def _page_routes(self, nav: dict) -> set[str]:
        """Every published page path, and the site root and docs root when there is a home page."""
        routes = {p["path"].rstrip("/") or "/" for p in self._collect_nav_pages(nav)}
        base = self.config.site.route_base_docs.rstrip("/")
        if f"{base}/index" in routes:
            routes |= {"/", base or "/"}
        return routes

    def _published_pages(self) -> list:
        """The docs pages the build publishes (``content.docs`` minus excludes)."""
        docs = self.config.content.docs if self.config.content else None
        if not docs or not (self.base_path / docs.dir).exists():
            return []
        scanner = DocsScanner(
            docs_dir=self.base_path / docs.dir,
            include=docs.include,
            exclude=self._exclude_patterns(),
            index_files=docs.index_files,
            read=self._page_text,
        )
        return scanner.scan()

    def inventory(self) -> list:
        """Return the compile-aligned :class:`DocPageInfo` inventory for local tooling."""
        from praisonaiui.compiler.inventory import build_docs_inventory

        return build_docs_inventory(self)

    @cached_property
    def _snippets(self) -> Snippets:
        docs = self.config.content.docs if self.config.content else None
        python = PythonApi(self.base_path, docs.reference.paths) if docs else None
        return Snippets(self.base_path, self.base_path / docs.dir if docs else None, self.config.variables, python)

    def _page_text(self, path: Path) -> str:
        """A docs page's source with snippets and ``{{variables}}`` expanded (compiler/snippets.py),
        and the endpoint its ``openapi:`` / ``api:`` front matter names (openapi_pages.embed_markdown)."""
        text = self._snippets.read(path)
        embed = self._api.embeds.get(path.resolve()) if self._api else None
        if embed is None:
            return text
        api = self.config.api
        examples = api.examples if api else None
        server = api.server if api else None
        return embed_markdown(text, embed, expand=bool(api and api.params and api.params.expanded == "all"),
                              languages=examples.languages if examples else None,
                              servers=[server] if isinstance(server, str) else server)

    def _apply_composition_resolver(self) -> None:
        """Apply composition resolver to auto-wire components to zones."""
        for template_name, template in self.config.templates.items():
            if template.layout == "FlexibleLayout":
                if template.zones is None:
                    from praisonaiui.schema.models import ZonesConfig
                    template.zones = ZonesConfig()
                # Auto-wire components to common zone mappings
                self._auto_wire_component_to_zone(template, "sidebar", "leftSidebar")
                self._auto_wire_component_to_zone(template, "header", "header")
                self._auto_wire_component_to_zone(template, "footer", "footer")

    def _auto_wire_component_to_zone(self, template, component_name: str, zone_name: str) -> None:
        """Auto-wire a component to a zone if component exists but zone is empty."""
        if component_name in self.config.components and template.zones:
            # Convert zone name to proper attribute name
            zone_attr = self._zone_name_to_attr(zone_name)

            # Check if the zone attribute exists and is empty
            if hasattr(template.zones, zone_attr):
                current_zone = getattr(template.zones, zone_attr, None)

                # If zone is empty, add the component as a widget
                if current_zone is None:
                    from praisonaiui.schema.models import WidgetConfig

                    component = self.config.components[component_name]
                    widget = WidgetConfig(type=component.type, props=component.props)
                    setattr(template.zones, zone_attr, [widget])

    def _zone_name_to_attr(self, zone_name: str) -> str:
        """Convert camelCase zone name to snake_case attribute name."""
        # Convert camelCase to snake_case
        result = ""
        for i, char in enumerate(zone_name):
            if char.isupper() and i > 0:
                result += "_"
            result += char.lower()
        return result

    def _generate_ui_config(self) -> dict:
        """Generate ui-config.json content."""
        result = {
            "site": {
                "title": self.config.site.title,
                "description": self.config.site.description,
                "routeBaseDocs": self.config.site.route_base_docs,
                "ui": self.config.site.ui,
                "theme": (
                    {
                        "radius": self.config.site.theme.radius,
                        "preset": self.config.site.theme.preset,
                        "darkMode": self.config.site.theme.dark_mode,
                        **(
                            {"mode": self.config.site.theme.mode}
                            if self.config.site.theme.mode
                            else {}
                        ),
                        **({"strict": True} if self.config.site.theme.strict else {}),
                        **(
                            {"toggle": self.config.site.theme.toggle}
                            if self.config.site.theme.toggle != "switch"
                            else {}
                        ),
                        **self._code().config,
                    }
                    if self.config.site.theme
                    else None
                ),
            },
            "components": {
                name: {"type": comp.type, "props": comp.props}
                for name, comp in self.config.components.items()
            },
            "templates": {
                name: self._serialize_template(template)
                for name, template in self.config.templates.items()
            },
        }

        # Add style field
        if self.config.style:
            result["style"] = self.config.style

        # Add layout config
        if self.config.layout:
            result["layout"] = {
                "mode": self.config.layout.mode,
                "width": self.config.layout.width,
                "height": self.config.layout.height,
            }

        # Add chat config
        if self.config.chat:
            chat_dict = {
                "enabled": self.config.chat.enabled,
                "name": self.config.chat.name,
            }
            if self.config.chat.starters:
                chat_dict["starters"] = [
                    {"label": s.label, "message": s.message, "icon": s.icon}
                    for s in self.config.chat.starters
                ]
            if self.config.chat.profiles:
                chat_dict["profiles"] = [
                    {
                        "name": p.name,
                        "description": p.description,
                        "agent": p.agent,
                        "icon": p.icon,
                        "default": p.default,
                    }
                    for p in self.config.chat.profiles
                ]
            if self.config.chat.features:
                chat_dict["features"] = self.config.chat.features.model_dump(by_alias=True)
            if self.config.chat.input:
                chat_dict["input"] = self.config.chat.input.model_dump(by_alias=True)
            result["chat"] = chat_dict

        # Add auth config
        if self.config.auth:
            result["auth"] = {
                "enabled": self.config.auth.enabled,
                "providers": self.config.auth.providers,
                "requireAuth": self.config.auth.require_auth,
            }

        # Add widgets config
        if self.config.widgets:
            result["widgets"] = [
                {
                    "type": w.type,
                    "name": w.name,
                    "label": w.label,
                    "default": w.default,
                    "min": w.min,
                    "max": w.max,
                    "step": w.step,
                    "options": w.options if w.options else None,
                }
                for w in self.config.widgets
            ]

        # ── Docs site fields ──

        # Navigation: tabs, anchors, dropdowns, versions (endpoint pages added where a spec is named)
        navigation = (self._api.config if self._api else self.config).navigation
        if navigation and (navigation.tabs or navigation.anchors or navigation.dropdowns or navigation.versions
                           or navigation.languages or navigation.global_):
            result["navigation"] = nav_divisions(navigation, self.config.site.route_base_docs)

        # The line above a docs page title (styling.eyebrows)
        if self.config.styling and "eyebrows" in self.config.styling.model_fields_set:
            result["styling"] = {"eyebrows": self.config.styling.eyebrows}

        # Page footer text and "Was this page helpful?" (per-page facts are in docs-nav.json).
        # No `feedback` entry: votes go to the aiui server's /api/docs/feedback (docs_feedback.py).
        docs = self.config.content.docs if self.config.content else None
        feedback = docs.feedback if docs else None
        fb = feedback.model_dump(exclude_defaults=True) if hasattr(feedback, "model_dump") else feedback
        fb = None if fb is True else fb
        if docs and (docs.edit_link or fb is False or fb):
            result["pageFooter"] = {
                **({"editText": docs.edit_link.text} if docs.edit_link else {}),
                **({"feedback": fb} if fb is False or fb else {}),
            }

        # `content.docs.telemetry`: opt-in page-load telemetry (docs_telemetry.py, docs/fieldTelemetry.ts).
        # `true` is {}: only aiui serve, which names its endpoint in the ui-config.json it serves, gets records.
        if docs and docs.telemetry:
            tel = docs.telemetry if not isinstance(docs.telemetry, bool) else None
            result["telemetry"] = tel.model_dump(by_alias=True, exclude_none=True) if tel else {}

        # `content.docs.mcp: false`: aiui serve answers no MCP (docs_mcp.py)
        if docs and not docs.mcp:
            result["mcp"] = False

        # `content.docs.assistant`: Ask AI (docs_assistant.py); aiui serve adds where to ask
        if docs and docs.assistant is False:
            result["assistant"] = False
        elif docs and not isinstance(docs.assistant, bool):
            result["assistant"] = docs.assistant.model_dump(exclude_none=True, exclude_defaults=True)

        # `content.docs.pageActions`: the page actions menu (docs/PageActions.tsx); unset keeps the default list
        if docs and "page_actions" in docs.model_fields_set and docs.page_actions is not True:
            result["pageActions"] = page_action_list(
                [a if isinstance(a, str) else a.model_dump(exclude_none=True) for a in docs.page_actions]
                if isinstance(docs.page_actions, list) else docs.page_actions
            )

        # Docs home page layout (frontmatter `layout: home` on the docs index)
        docs_home = self._docs_home()
        if docs_home is not None:
            result["docsHome"] = docs_home

        # Logo (an image in site.logo is the logo too)
        logo = self.config.logo
        if not logo and self.config.site.logo and branding.is_image(self.config.site.logo):
            logo = LogoConfig(light=self.config.site.logo)
        if logo:
            result["logo"] = {
                "light": self._asset(logo.light),
                "dark": self._asset(logo.dark),
                "href": logo.href,
            }

        # Navbar, footer and the banner above the header
        if self.config.navbar:
            result["navbar"] = self.config.navbar.model_dump(exclude_none=True, exclude_defaults=True)
            if self.config.navbar.primary:
                result["navbar"]["primary"] = self.config.navbar.primary.model_dump(exclude_none=True)
        if self.config.footer:
            result["footer"] = self.config.footer.model_dump(exclude_none=True, exclude_defaults=True)
        if self.config.banner:
            banner = self.config.banner
            # A dismissal is remembered per content, so new content shows again.
            key = hashlib.sha256(f"{banner.type}\n{banner.content}".encode()).hexdigest()[:12]
            result["banner"] = {**banner.model_dump(), "id": key}

        # Search
        if self.config.search:
            result["search"] = {
                "enabled": self.config.search.enabled,
                "provider": self.config.search.provider,
                **({"prompt": self.config.search.prompt} if self.config.search.prompt else {}),
                **({"maxResults": self.config.search.max_results} if self.config.search.max_results else {}),
            }

        # ── Enterprise features (partial implementation) ──

        # SEO configuration - basic implementation for static build
        if self.config.seo:
            result["seo"] = {
                "titleTemplate": self.config.seo.title_template,
                "defaultImage": self.config.seo.default_image,
                "twitter": self.config.seo.twitter,
                "siteUrl": (
                    self._site_url() if self.url_base else self.config.seo.site_url or self._site_url()
                ),
                "robots": self.config.seo.robots,
                "trailingSlash": self.config.seo.trailing_slash,
                **({"metatags": head.clean(self.config.seo.metatags)} if self.config.seo.metatags else {}),
            }
        elif self._site_url():
            result["seo"] = {"siteUrl": self._site_url()}

        # A11y configuration - basic implementation for frontend
        if self.config.a11y:
            result["a11y"] = {
                "skipToContent": self.config.a11y.skip_to_content,
                "focusVisible": self.config.a11y.focus_visible,
                "reduceMotion": self.config.a11y.reduce_motion,
                "ariaLabels": self.config.a11y.aria_labels,
            }

        not_found = self.config.errors.not_found if self.config.errors else None
        if not_found:
            result["errors"] = {"notFound": not_found.model_dump(exclude_none=True)}

        # I18n configuration - emit for frontend consumption
        if self.config.i18n:
            result["i18n"] = {
                "defaultLocale": self.config.i18n.default_locale,
                "locales": self.config.i18n.locales,
                "rtlLocales": self.config.i18n.rtl_locales,
                "fallbackLocale": self.config.i18n.fallback_locale,
                "translationsDir": self.config.i18n.translations_dir,
            }

        return result

    def _serialize_template(self, template) -> dict:
        """Serialize a template config including slots and zones."""
        result = {
            "layout": template.layout,
            "slots": {
                slot_name: (
                    {"ref": slot.ref}
                    if slot and slot.ref
                    else {"type": slot.type}
                    if slot and slot.type
                    else None
                )
                for slot_name, slot in template.slots.items()
            },
        }

        # Add zones if present (WordPress-style widget areas)
        zones_dict = {}
        if template.zones:
            zones_data = template.zones.model_dump(by_alias=True, exclude_none=True)
            for zone_name, widgets in zones_data.items():
                if widgets:
                    zones_dict[zone_name] = [
                        {"type": w.get("type"), "props": w.get("props", {})} for w in widgets
                    ]

        if zones_dict:
            result["zones"] = zones_dict

        return result


    def _docs_home(self) -> dict | None:
        """The docs home page layout from docs/index.md (or README.md) frontmatter."""
        if not self.config.content or not self.config.content.docs:
            return None
        docs_dir = self.base_path / self.config.content.docs.dir
        for name in ("index.md", "README.md"):
            index = docs_dir / name
            if index.is_file():
                scanner = DocsScanner(docs_dir=docs_dir)
                text = self._page_text(index)
                return docs_home_from_frontmatter(scanner._extract_frontmatter(text))
        return None

    def _annotate_page_footer(self, nav: dict) -> None:
        """Last updated and edit links for the page footer (compiler/page_meta.py)."""
        from praisonaiui.compiler.page_meta import annotate_nav, git_last_updated

        date_of = None
        if self.git_dates is not None:  # `aiui dev`: one `git log` per page per session
            dates = self.git_dates

            def date_of(path: Path) -> str | None:
                if path not in dates:
                    dates[path] = git_last_updated(path)
                return dates[path]

        docs = self.config.content.docs
        annotate_nav(
            nav,
            self._resolve_md_source,
            self.base_path / docs.dir,
            edit_pattern=docs.edit_link.pattern if docs.edit_link else None,
            last_updated=docs.last_updated,
            date_of=date_of,
        )

    def _annotate_related(self, nav: dict) -> dict[str, list]:
        """Related pages under each page (compiler/related.py); ``{path: related}`` for the ``.md`` export."""
        from praisonaiui.compiler import related

        base = self.config.site.route_base_docs.rstrip("/")
        api = {f"{base}/{p.slug}": p.text for p in (self._api.pages if self._api else [])}
        scanner, texts = DocsScanner(docs_dir=self.base_path), {}
        self._titles = {p["path"]: p["title"] for p in self._collect_nav_pages(nav)}

        def text(path: str) -> str | None:
            if path not in texts:
                src = None if path in api else self._resolve_md_source(path)
                texts[path] = api.get(path) or (self._page_text(src) if src else None)
            return texts[path]

        def body(path: str) -> str | None:
            raw = text(path)
            return None if raw is None else am.visibility(self._strip_frontmatter(raw), "humans")

        return related.annotate(nav, body, lambda path: scanner._extract_frontmatter(text(path) or ""),
                                limit=related.limit_of(self.config.content.docs.related), base=base)

    def _with_related(self, text: str, path: str) -> str:
        """A page's agent-ready ``.md`` with its related pages as a closing ``## Related pages`` list."""
        from praisonaiui.compiler import related

        entries = self._related.get(path)
        if not entries:
            return text
        lines = [f"- [{title}]({target if external else self._md_url(target.split('#')[0])})"
                 for title, target, external in related.links(entries, self._titles)]
        return text.rstrip("\n") + "\n\n## Related pages\n\n" + "\n".join(lines) + "\n"

    def _generate_docs_nav(self) -> dict:
        """Generate docs-nav.json content."""
        if not self.config.content or not self.config.content.docs:
            return {"items": []}

        docs_config = self.config.content.docs
        docs_dir = self.base_path / docs_config.dir

        nav_config = docs_config.nav or NavConfig()
        scanner = DocsScanner(
            docs_dir=docs_dir,
            include=docs_config.include,
            exclude=self._exclude_patterns(),
            index_files=docs_config.index_files,
            sort=nav_config.sort,
            read=self._page_text,
        )
        pages = scanner.scan()
        base, api = self.config.site.route_base_docs, self._api
        route_base = base.rstrip("/")
        self._route_sources = {f"{route_base}/{p.slug}": p.path for p in pages}
        self._unlisted_manual_warnings = []
        api_pages = [DocPage(path=Path(f"{p.slug}.md"), slug=p.slug, title=p.title, description=p.description,
                             hidden=p.hidden, frontmatter=p.frontmatter) for p in (api.pages if api else [])]
        extra = api.sidebar_extra(nav_config.mode == "manual") if api else []
        entries = manual_entries(api.config if api else self.config)
        if entries:
            builder = NavBuilder(pages + api_pages, base_path=base, directory=nav_config.directory)
            nav = builder.to_dict_grouped(entries + extra, docs_dir=docs_dir)
            manual_used = getattr(builder, "manual_used", set())
            for p in pages:
                if p.slug not in manual_used and not p.hidden and not p.frontmatter.get("noindex") and not external_url(p.frontmatter):
                    rel = p.path.relative_to(self.base_path).as_posix() if p.path.is_relative_to(self.base_path) else p.path.as_posix()
                    self._unlisted_manual_warnings.append(
                        f"{rel}: unlisted in manual navigation (published as hidden/noindex; add to navigation or content.docs.exclude)"
                    )
        else:
            roots = lang.roots(self.config.navigation)  # version and language folders
            nav = NavBuilder(pages, base_path=base, directory=nav_config.directory, roots=roots).to_dict()
            if api_pages:  # endpoint pages: where their spec is named, after the folders
                nav["items"] += NavBuilder(api_pages, base_path=base).to_dict_grouped(extra)["items"]
        apply_indexing(nav, self.config.seo.indexing if self.config.seo else "navigable")
        head.apply_page_seo(nav, self.config.seo, base)
        # Older versions: canonical to the default version's page; out of the sitemap and llms.txt
        self._version_quiet = apply_versions(nav, self.config.navigation, base)
        # Languages: each page's translations (hreflang) and language; other languages out of llms.txt
        self._page_lang, self._other_lang = lang.apply(nav, self.config.navigation, base)
        # Sidebar behaviour (docs/features/navigation.md): only what differs from the default.
        if not nav_config.collapsible:
            nav["collapsible"] = False
        if self.config.interaction and self.config.interaction.drilldown:
            nav["drilldown"] = True
        return nav

    def _exclude_patterns(self) -> list[str]:
        """``content.docs.exclude`` plus the lines of ``.aiuiignore`` next to the config."""
        docs = self.config.content.docs if self.config.content else None
        return [SNIPPETS_EXCLUDE, *(docs.exclude if docs else []), *read_ignore_file(self.base_path)]

    def _site_noindex(self) -> bool:
        """``seo.robots.index: false``: nothing on the site is indexed."""
        robots = self.config.seo.robots if self.config.seo else None
        return bool(robots) and not robots.get("index", True)

    def _robots_meta(self, noindex: bool) -> str:
        return robots_content(noindex, self.config.seo.robots if self.config.seo else None)

    def _custom_root_file(self, name: str) -> Path | None:
        """A hand-written ``robots.txt`` / ``sitemap.xml`` next to the config, published as is."""
        path = self.base_path / name
        return path if path.is_file() else None

    def _generate_route_manifest(self) -> dict:
        """Generate route-manifest.json content."""
        routes = []
        for i, route in enumerate(self.config.routes):
            route_entry = {
                "pattern": route.match,
                "template": route.template,
                "priority": len(self.config.routes) - i,  # First match = highest priority
            }
            if route.slots:
                route_entry["slotOverrides"] = {
                    name: (
                        {"ref": slot.ref}
                        if slot and slot.ref
                        else {"type": slot.type}
                        if slot and slot.type
                        else None
                    )
                    for name, slot in route.slots.items()
                }
            routes.append(route_entry)

        return {"routes": routes}

    def _api_reference(self, specs: dict):
        """Endpoint pages for the specs the config names and pages with ``openapi:`` / ``api:``
        front matter (compiler/openapi_pages.py), or None. A spec file named only in a page's
        front matter is loaded (relative to the config) and published too."""
        docs = self.config.content.docs if self.config.content else None
        if not docs or not (self.base_path / docs.dir).is_dir():
            return None
        scanner = DocsScanner(docs_dir=self.base_path / docs.dir, include=docs.include,
                              exclude=self._exclude_patterns(), index_files=docs.index_files)
        pages = scanner.scan()
        written = [p for p in pages if "openapi" in p.frontmatter or "api" in p.frontmatter]
        for page in written:
            ref = endpoint_ref(page.frontmatter.get("openapi"))
            if ref and ref[0] and not any(same_source(s, ref[0]) for s in specs):
                add_spec(specs, ref[0], self.base_path)
        return build_api_reference(self.config, specs, {p.slug for p in pages}, written)

    def _write_api_specs(self, output_dir: Path, specs: dict, indent: int | None) -> list[str]:
        """Each spec bundled into ``openapi/<slug>.json`` (``x-excluded`` operations
        removed), listed in ``openapi/index.json``, ``llms.txt`` and the RFC 9727
        ``/.well-known/api-catalog``."""
        self._spec_files = []
        if not specs:
            if not self._custom_root_file("openapi.json"):
                (output_dir / "openapi.json").unlink(missing_ok=True)
            return []
        (output_dir / "openapi").mkdir(parents=True, exist_ok=True)
        index = [{
            "source": s.source, "file": f"openapi/{s.slug}.json", "title": s.title,
            "openapi": s.openapi, "version": (s.document.get("info") or {}).get("version"),
            "operations": sum(1 for op in s.operations if not op.excluded),
        } for s in specs.values()]
        for spec, entry in zip(specs.values(), index):
            self._write_json(output_dir / entry["file"], strip_excluded(spec.bundled), indent)
        self._write_json(output_dir / "openapi/index.json", {"specs": index}, indent)
        self._spec_files = [(e["title"], e["file"]) for e in index]
        docs = {s.spec.source: next((p.slug for p in s.pages if not p.hidden), None)
                for s in self._api.sections} if self._api else {}
        base = self.config.site.route_base_docs.rstrip("/")
        catalog = api_catalog(self._absolute_url("/.well-known/api-catalog"), [
            (s, self._absolute_url(f"/{e['file']}"),
             self._page_url(f"{base}/{docs[s.source]}") if docs.get(s.source) else None)
            for s, e in zip(specs.values(), index)])
        (output_dir / ".well-known").mkdir(exist_ok=True)
        self._write_json(output_dir / ".well-known/api-catalog", catalog, indent)
        written = [e["file"] for e in index] + ["openapi/index.json", ".well-known/api-catalog"]
        # Also publish the primary spec at the standard root /openapi.json path (always overwrite on rebuild).
        primary = next(iter(specs.values()), None)
        if primary is not None and not self._custom_root_file("openapi.json"):
            self._write_json(output_dir / "openapi.json", strip_excluded(primary.bundled), indent)
            written.append("openapi.json")
        return written

    def _write_try_data(self, output_dir: Path, indent: int | None) -> list[str]:
        """Each endpoint page's Try-it data, ``openapi/try/<slug>.json`` (compiler/playground.py)."""
        api, tried = self._api, []
        prefill = not (self.config.api and self.config.api.examples) or self.config.api.examples.prefill
        data = [(p.slug, p.playground) for p in api.pages if p.playground] if api else []
        for path, e in (api.embeds.items() if api else []):
            if e.mode in LIVE and e.method != "webhook":
                data.append((e.slug, e.playground or manual_data(e.method, e.path, self._page_text(path),
                                                                 self.config.api, prefill)))
        for slug, value in data:
            tried.append(f"{TRY_DIR}/{slug}.json")
            (output_dir / tried[-1]).parent.mkdir(parents=True, exist_ok=True)
            self._write_json(output_dir / tried[-1], value, indent)
        return tried

    def _write_json(self, path: Path, data: dict, indent: int | None) -> None:
        """Write JSON data to file."""
        path.write_text(
            json.dumps(data, indent=indent, ensure_ascii=False), encoding="utf-8"
        )

    @staticmethod
    def _frontend_dirs() -> tuple[Path, Path]:
        """Return ``(build_dir, packaged_dir)`` for the frontend templates.

        ``build_dir`` holds the Vite build (index.html, assets/). It is the
        packaged ``templates/frontend`` unless ``AIUI_TEMPLATES_DIR`` points at
        another build (the same override the server honours), for example one
        copied with ``node scripts/sync-templates.mjs --dest <dir>``.
        """
        import os

        packaged = Path(__file__).parent.parent / "templates" / "frontend"
        override = os.environ.get("AIUI_TEMPLATES_DIR", "").strip()
        if override:
            return Path(override).expanduser().resolve(), packaged
        return packaged, packaged

    def _copy_viewer(self, output_dir: Path) -> None:
        """Copy frontend bundle to output directory."""
        import shutil

        frontend_dir, packaged_dir = self._frontend_dirs()

        if frontend_dir.exists():
            # Copy index.html and patch anti-flicker for darkMode
            shutil.copy(
                frontend_dir / "index.html",
                output_dir / "index.html",
            )
            self._patch_antiflicker(output_dir / "index.html")
            # Copy plugins directory and generate plugins.json. A build-only
            # AIUI_TEMPLATES_DIR has no plugins/: use the packaged ones. Their
            # version goes on the loader's URL (it imports them with it).
            plugins_root = frontend_dir if (frontend_dir / "plugins").is_dir() else packaged_dir
            plugins_version = self._copy_plugins(output_dir, plugins_root)
            self._patch_static_shell(output_dir / "index.html", plugins_version, self._plugin_names)
            if self.config.favicon:
                page = output_dir / "index.html"
                fav = self.config.favicon
                page.write_text(branding.patch_favicon(page.read_text(encoding="utf-8"),
                                self._asset(fav.light), self._asset(fav.dark)), encoding="utf-8")
            # Fonts in <head>, custom CSS/JS last in <body> (after the plugin loader)
            page = output_dir / "index.html"
            page.write_text(site_assets.patch_page(page.read_text(encoding="utf-8"), self._assets()),
                            encoding="utf-8")
            page.write_text(integrations.patch_page(page.read_text(encoding="utf-8"), self._integrations()),
                            encoding="utf-8")
            if self._components().tags:  # the import map for the shims the components' module imports
                script = site_components.import_map(self.url_base)
                page.write_text(site_components.patch_page(page.read_text(encoding="utf-8"), script), encoding="utf-8")
            # Copy assets folder if exists
            assets_src = frontend_dir / "assets"
            if assets_src.exists():
                assets_dst = output_dir / "assets"
                if assets_dst.exists():
                    shutil.rmtree(assets_dst)
                shutil.copytree(assets_src, assets_dst)
            # index.js and index.css keep fixed names in the bundle (their chunks
            # are content-hashed), so the site loads content-named copies of them
            # (assets/index-<sha256[:10]>.js). Must run before 404.html and the
            # per-route pages are copied from index.html.
            entry_copies = self._patch_asset_versions(
                output_dir / "index.html",
                output_dir / "assets",
                version_entry=(frontend_dir / "aiui-manifest.json").is_file(),
                manifest=frontend_dir / "aiui-manifest.json",
            )
            page.write_text(boot_data.patch_head(page.read_text(encoding="utf-8")), encoding="utf-8")
            self._patch_url_base(output_dir / "index.html")
            # The nav and route manifest in the page (compiler/boot_data.py), after the base
            # path patch so it never touches the JSON. Every page below is a copy of this one.
            docs = self.config.content.docs if self.config.content else None
            block = boot_data.script(output_dir, private_nav=bool(docs and docs.auth))
            page.write_text(boot_data.patch_body(page.read_text(encoding="utf-8"), block), encoding="utf-8")
            # Create 404.html as a copy of patched index.html
            # for SPA routing on static hosts like GitHub Pages
            not_found = output_dir / "404.html"
            html = (output_dir / "index.html").read_text(encoding="utf-8")
            not_found.write_text(set_robots_meta(html, "noindex"), encoding="utf-8")
            # Copy root-level static files (icons, favicons, etc.)
            static_exts = {
                ".svg",
                ".png",
                ".ico",
                ".webmanifest",
                ".txt",
            }
            for f in frontend_dir.iterdir():
                if f.is_file() and f.suffix in static_exts:
                    shutil.copy(f, output_dir / f.name)
            # The Vite manifest lists every file of this build. A deploy step
            # reads the previous site's copy to carry old hashed chunks forward
            # for one release (see scripts/carry-forward-assets.mjs).
            build_manifest = frontend_dir / "aiui-manifest.json"
            if build_manifest.is_file():
                shutil.copy(build_manifest, output_dir / build_manifest.name)
                if entry_copies:
                    self._list_entry_copies(output_dir / build_manifest.name, entry_copies)


    _ENTRY_ASSET_RE = re.compile(
        r"""(?P<attr>\b(?:src|href)=)(?P<q>["'])/assets/(?P<name>index\.(?:js|css))(?:\?[^"']*)?(?P=q)"""
    )
    #: Key prefix of the entry copies listed in the site's aiui-manifest.json.
    ENTRY_COPY_KEY = "aiui-entry-copy:"

    @staticmethod
    def _entry_is_imported(manifest: Path) -> bool:
        """Whether a chunk imports the entry module (``./index.js``).

        Then a renamed copy of the entry would be a second module URL and the
        entry would run twice, so the site keeps ``index.js?v=`` instead.
        """
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        if not isinstance(data, dict):
            return True
        keys = {k for k, c in data.items() if isinstance(c, dict) and c.get("file") == "assets/index.js"}
        return any(
            keys & set(c.get("imports") or []) or keys & set(c.get("dynamicImports") or [])
            for c in data.values()
            if isinstance(c, dict)
        )

    def _patch_asset_versions(
        self, html_path: Path, assets_dir: Path, *, version_entry: bool = True,
        manifest: Path | None = None,
    ) -> list[str]:
        """Point index.html's ``/assets/index.js`` and ``/assets/index.css`` at
        files named by their content: ``/assets/index-<sha256[:10]>.js``.

        Both files have fixed names in the bundle, and a static host such as
        GitHub Pages ignores the query string, so ``?v=`` alone let a cached
        old page get the new entry (or the reverse) for as long as the HTML
        was cached. The copies are written next to the originals, which stay
        so an older page's ``/assets/index.js`` still resolves. Returns the
        copies written (``assets/``-relative) for the site's manifest, which
        the deploy's carry-forward step reads to keep them one release longer.

        Without ``manifest`` (an older caller) or when a chunk imports the
        entry, the URL gets ``?v=<sha256[:10]>`` as before. A missing file
        leaves its reference untouched.

        ``version_entry=False`` leaves index.js alone. That is for bundles
        built before chunks were hashed (no ``aiui-manifest.json``): their
        chunks import ``./index.js``, which is a different module URL from
        ``index.js?v=...``, so the entry would be evaluated twice.
        """
        import shutil

        if not html_path.is_file():
            return []
        copy_names = bool(version_entry and manifest and manifest.is_file()
                          and not self._entry_is_imported(manifest))
        copies: list[str] = []

        def versioned(match: re.Match[str]) -> str:
            name = match.group("name")
            asset = assets_dir / name
            if not asset.is_file():
                return match.group(0)
            if asset.suffix == ".js" and not version_entry:
                return match.group(0)
            digest = hashlib.sha256(asset.read_bytes()).hexdigest()[:10]
            q = match.group("q")
            if copy_names:
                copy = f"{asset.stem}-{digest}{asset.suffix}"
                shutil.copyfile(asset, assets_dir / copy)
                copies.append(copy)
                return f"{match.group('attr')}{q}/assets/{copy}{q}"
            return f"{match.group('attr')}{q}/assets/{name}?v={digest}{q}"

        html = html_path.read_text(encoding="utf-8")
        patched = self._ENTRY_ASSET_RE.sub(versioned, html)
        if patched != html:
            html_path.write_text(patched, encoding="utf-8")
        return copies

    @classmethod
    def _list_entry_copies(cls, manifest: Path, copies: list[str]) -> None:
        """Add the entry copies to the site's aiui-manifest.json, so the
        deploy's carry-forward (scripts/carry-forward-assets.mjs) keeps them
        for pages cached before the next deploy, and ``aiui serve`` marks
        them immutable."""
        data = json.loads(manifest.read_text(encoding="utf-8"))
        for copy in copies:
            data[cls.ENTRY_COPY_KEY + copy] = {"file": f"assets/{copy}"}
        manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def _css_url(self, url: str | None) -> str | None:
        """A site path with ``site.basePath`` applied (for CSS, which the HTML rewrite misses)."""
        return f"{self.url_base}{url}" if url and url.startswith("/") else url

    def _asset(self, value: str | None) -> str | None:
        """A logo, favicon or background image as a site URL (branding.asset_url)."""
        return branding.asset_url(value, self.base_path, self._brand_files)

    def _assets(self) -> site_assets.SiteAssets:
        """Fonts and custom CSS/JS of the site (site_assets.collect), once per build."""
        if self._site_assets is None:
            self._site_assets = site_assets.collect(self.config.site, self.base_path, self._brand_files, self.url_base)
        return self._site_assets

    def _components(self) -> site_components.Components:
        """The site's own component tags (components.py), once per build; a plugin is asked
        only for a tag a page uses that nothing else knows."""
        if self._site_components is None:
            found = site_components.collect(self.config.site, self.base_path)
            used = {name for page in self._published_pages() for _, name in unknown_tags(self._page_text(page.path))}
            wanted = {n for n in used if n not in found.tags and site_components.is_tag(n)}
            if wanted:
                site_components.add_plugins(found, wanted)
            self._site_components = found
        return self._site_components

    def _code(self) -> code_theme.CodeTheme:
        """Code block theme and grammars (code_theme.collect), once per build."""
        if self._code_theme is None:
            self._code_theme = code_theme.collect(self.config.site.theme, self.base_path, self._brand_files, self.url_base)
        return self._code_theme

    def _integrations(self) -> integrations.Integrations | None:
        """Analytics, chat widgets and consent (``integrations:``); off in ``aiui dev``
        unless ``integrations.dev``."""
        cfg = self.config.integrations
        if cfg is None or (self.dev and not cfg.dev):
            return None
        return integrations.collect(cfg, self.url_base)

    def external_origins(self) -> dict[str, list[str]]:
        """Other hosts the built pages load from, per CSP directive (``font-src``,
        ``style-src``, ``script-src``, ``connect-src``, ...): Google Fonts,
        customCss/customJs/font URLs and each ``integrations:`` provider."""
        merged: dict[str, set[str]] = {}
        found = self._integrations()
        for origins in (self._assets().origins, found.origins if found else {}):
            for directive, hosts in origins.items():
                merged.setdefault(directive, set()).update(hosts)
        return {k: sorted(v) for k, v in sorted(merged.items())}

    def csp_mode(self) -> tuple[str | None, dict[str, list[str]]]:
        """``site.csp`` as (``"enforce"``, ``"report-only"`` or None, extra sources).
        Unset: enforced on a docs build, reported only under a tag manager (it
        runs tags the build never sees), off for any other build."""
        value = self.config.site.csp
        if value is False or (value is None and not (self.config.content and self.config.content.docs)):
            return None, {}
        if value == "report-only":
            return "report-only", {}
        extra = dict(value) if isinstance(value, dict) else {}
        report = extra.pop("report-only", None)
        if report is None and value is None:
            report = bool(self._integrations() and self.config.integrations.gtm)
        return ("report-only" if report else "enforce"), extra

    def _csp_sources(self, output_dir: Path) -> dict[str, set[str]]:
        """What the built pages load besides the site itself, per directive."""
        out: dict[str, set[str]] = {d: set(v) for d, v in self.external_origins().items()}

        def add(directive: str, *values: str) -> None:
            out.setdefault(directive, set()).update(values)

        for name in self.config.site.plugins:
            for directive, hosts in csp.PLUGINS.get(name, {}).items():
                add(directive, *hosts)
        docs = self.config.content.docs if self.config.content else None
        endpoints = [getattr(docs.feedback, "endpoint", None), getattr(docs.assistant, "endpoint", None),
                     getattr(docs.telemetry, "endpoint", None)] if docs else []
        add("connect-src", *(site_assets.origin(e) for e in endpoints if isinstance(e, str) and site_assets.is_url(e)))
        primary = self.config.navbar.primary if self.config.navbar else None
        if primary and primary.type == "github":  # the star count (docs/githubStars.ts)
            add("connect-src", csp.GITHUB_API)
        for f in sorted((output_dir / TRY_DIR).rglob("*.json")):  # Try it calls the spec's servers
            for server in json.loads(f.read_text(encoding="utf-8")).get("servers", []):
                add("connect-src", *csp.server_origins(server))
        for f in sorted(output_dir.rglob(f"*{am.SOURCE_SUFFIX}")):  # the pages the browser renders
            add("frame-src", *csp.embed_origins(f.read_text(encoding="utf-8")))
        return out

    def _write_csp(self, output_dir: Path, files: list[str]) -> list[str]:
        """The policy (compiler/csp.py) in a ``<meta>`` of every page the build
        wrote (when enforced) and in ``_headers``; returns the files written."""
        mode, extra = self.csp_mode()
        if mode is None:
            return []
        names = [f for f in dict.fromkeys([*files, "404.html"]) if f.endswith(".html")]
        pages = {p: p.read_text(encoding="utf-8") for p in (output_dir / n for n in names) if p.is_file()}
        sources = self._csp_sources(output_dir)
        sources.setdefault("script-src", set()).update(*(csp.inline_hashes(t) for t in pages.values()))
        policy = csp.build(sources, extra)
        if mode == "enforce":
            meta = csp.render(policy, meta=True)
            for page, text in pages.items():
                page.write_text(csp.patch_page(text, meta), encoding="utf-8")
        name = csp.HEADER if mode == "enforce" else csp.REPORT_ONLY
        headers_text = csp.headers_file(name, csp.render(policy))
        prefix = self.url_base
        if (output_dir / ".well-known" / "api-catalog").is_file():
            headers_text += (
                f"\n{prefix}/.well-known/api-catalog\n"
                '  Content-Type: application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"; charset=utf-8\n'
            )
        if (output_dir / ".well-known" / "mcp" / "server-card.json").is_file():
            headers_text += (
                f"\n{prefix}/.well-known/mcp/server-card.json\n"
                "  Content-Type: application/mcp-server-card+json; charset=utf-8\n"
            )
        if self._site_url():
            for noindex_path in (
                "/route-manifest.json", "/docs-nav.json", "/ui-config.json",
                "/search-index.json", "/search-index/*", "/plugins/plugins.json", "/aiui-manifest.json",
            ):
                headers_text += f"\n{prefix}{noindex_path}\n  X-Robots-Tag: noindex, nofollow\n"
        (output_dir / csp.HEADERS_FILE).write_text(headers_text, encoding="utf-8")
        return [csp.HEADERS_FILE]

    def _color_mode(self) -> str:
        """``site.theme.mode`` (light, dark or system), else from ``darkMode``."""
        theme = self.config.site.theme
        mode = theme.mode if theme else None
        if mode is None:
            mode = "dark" if (theme.dark_mode if theme else True) else "light"
        return mode

    def _patch_antiflicker(self, html_path: Path) -> None:
        """Patch the theme bootstrap in index.html.

        The default colour mode is ``site.theme.mode`` (``system`` follows the
        OS), else ``darkMode``. Preset ``paper`` also marks ``<html>`` with
        ``data-aiui-look="paper"``, which assets/theme.css paints from the
        first frame (themes.get_paper_first_paint_css).
        """
        from praisonaiui.themes import PAPER_LOOK

        theme = self.config.site.theme
        mode = self._color_mode()
        dark_default = {
            "dark": "true",
            "light": "false",
            "system": "matchMedia('(prefers-color-scheme: dark)').matches",
        }[mode]
        html = html_path.read_text(encoding="utf-8")
        html = html.replace("__AIUI_DARK_DEFAULT__", dark_default)
        if "classList.add('aiui-js')" not in html:
            html = html.replace(
                "(function(){try{",
                "(function(){document.documentElement.classList.add('aiui-js');try{",
                1,
            )
        if "html.aiui-js [data-aiui-ssr]" not in html and "</head>" in html:
            html = html.replace(
                "</head>",
                "  <style>html.aiui-js [data-aiui-ssr]{display:none}</style>\n</head>",
                1,
            )
        if theme and theme.strict:  # the configured mode only: a stored choice is ignored
            html = html.replace("localStorage.getItem('aiui-theme-preference')", "null")
        if theme and theme.preset == PAPER_LOOK and "data-aiui-look=" not in html:
            html = re.sub(r"<html\b", f'<html data-aiui-look="{PAPER_LOOK}"', html, count=1)
        decoration = branding.background(theme.background if theme else None)[0]
        if decoration and "data-aiui-bg=" not in html:
            html = re.sub(r"<html\b", f'<html data-aiui-bg="{decoration}"', html, count=1)
        html_path.write_text(html, encoding="utf-8")

    _ROOT_URL_RE = re.compile(r"""(\s(?:src|href)=)(["'])/(?!/)""")

    def _patch_url_base(self, html_path: Path) -> None:
        """Under a base path, prefix the shell's root-absolute ``src``/``href``
        URLs (assets, icon, plugin loader, sitemap) and tell the app the base
        with ``<meta name="aiui-base">`` (src/frontend/src/lib/url.ts). The
        per-route pages copy this file, and their own links go through
        ``_absolute_url``. No base: the file is left as it is."""
        if not self.url_base or not html_path.is_file():
            return
        html = html_path.read_text(encoding="utf-8")
        html = self._ROOT_URL_RE.sub(rf"\1\2{self.url_base}/", html)
        html = html.replace(
            "<head>", f'<head>\n  <meta name="aiui-base" content="{self.url_base}" />', 1
        )
        html_path.write_text(html, encoding="utf-8")

    _LOADER_RE = re.compile(r"""(/plugins/plugin-loader\.js)(?:\?[^"']*)?(["'])""")

    def _patch_static_shell(
        self, html_path: Path, plugins_version: str = "", plugin_names: list[str] | None = None
    ) -> None:
        """Patch built index.html for static hosts (GitHub Pages).

        - Strip trailing slashes from the URL bar before React hydrates.
        - Load plugin-loader.js (not included in the Vite bundle), as
          ``plugin-loader.js?v=<plugins_version>``: the loader imports every
          plugin with that ``?v=``, so a build's plugins are cached and the
          next build's are not mistaken for them.
        - Name the plugins on the loader's tag (``data-plugins``), so it
          loads them without first fetching ``plugins.json``.
        """
        html = html_path.read_text(encoding="utf-8")
        canonical_script = (
            '<script id="aiui-canonical-url">'
            "(function(){var p=location.pathname.replace(/\\/+$/, '')||'/';"
            "if(p!==location.pathname){history.replaceState(null,'',"
            "p+location.search+location.hash);}})();"
            "</script>"
        )
        if 'id="aiui-canonical-url"' not in html and not self._trailing_slash():
            html = html.replace("<head>", f"<head>\n  {canonical_script}", 1)
        if 'rel="sitemap"' not in html:
            html = html.replace(
                "<head>",
                '<head>\n  <link rel="sitemap" type="application/xml" href="/sitemap.xml" />',
                1,
            )
        if "plugin-loader.js" not in html:
            html = html.replace(
                "</body>",
                '  <script src="/plugins/plugin-loader.js"></script>\n</body>',
            )
        if plugins_version:
            html = self._LOADER_RE.sub(rf"\1?v={plugins_version}\2", html)
        if plugin_names is not None and "data-plugins=" not in html:
            names = self._escape_html(",".join(plugin_names))
            html = re.sub(r"(<script\b[^>]*?plugin-loader\.js[^\"']*[\"'])", rf'\1 data-plugins="{names}"', html, count=1)
        html_path.write_text(html, encoding="utf-8")

    def _copy_plugins(self, output_dir: Path, frontend_dir: Path) -> str:
        """Copy frontend plugins and generate plugins.json config.

        Returns the plugins' version: the first 10 hex of a sha256 over the
        copied files' names and bytes ("" when there is no plugins folder).
        plugins.json carries it as ``version`` too.
        """
        import hashlib
        import shutil

        self._plugin_names: list[str] | None = None
        plugins_src = frontend_dir / "plugins"
        if not plugins_src.exists():
            return ""

        plugins_dst = output_dir / "plugins"
        if plugins_dst.exists():
            shutil.rmtree(plugins_dst)
        plugins_dst.mkdir(parents=True)

        # Always copy the plugin loader (core infrastructure)
        loader = plugins_src / "plugin-loader.js"
        if loader.exists():
            shutil.copy(loader, plugins_dst / "plugin-loader.js")

        # Get enabled plugins from site config
        enabled_plugins = []
        if self.config.site and hasattr(self.config.site, "plugins"):
            enabled_plugins = list(self.config.site.plugins)

        # Copy each enabled plugin file
        for plugin_name in enabled_plugins:
            plugin_file = plugins_src / f"{plugin_name}.js"
            if plugin_file.exists():
                shutil.copy(plugin_file, plugins_dst / plugin_file.name)

        # Generate plugins.json (consumed by plugin-loader.js)
        # fetch-retry must load first to intercept fetches
        ordered = []
        if "fetch-retry" in enabled_plugins:
            ordered.append("fetch-retry")
        for p in enabled_plugins:
            if p != "fetch-retry":
                ordered.append(p)

        digest = hashlib.sha256()
        for f in sorted(plugins_dst.glob("*.js")):
            digest.update(f.name.encode("utf-8") + b"\0" + f.read_bytes())
        version = digest.hexdigest()[:10]

        self._plugin_names = ordered
        plugins_config = {"plugins": ordered, "version": version}
        (plugins_dst / "plugins.json").write_text(
            json.dumps(plugins_config, indent=2), encoding="utf-8"
        )
        return version

    def _generate_route_pages(self, output_dir: Path, nav: dict) -> list[str]:
        """Generate per-route HTML files for SPA fallback and SEO.

        For each page in the docs navigation, creates a flat HTML file at
        the route path (e.g. _site/docs/concepts/configuration.html).
        GitHub Pages serves /docs/concepts/configuration from that file
        without appending a trailing slash. A copy at
        <route>/index.html serves hosts without that mapping.
        Each file is a copy of the SPA shell with page-specific:
          - <title> tag
          - <meta name="description">
          - <link rel="canonical">
          - Open Graph tags (og:title, og:description, og:url)
          - Pre-rendered markdown content in <noscript> for SEO crawlers
        """

        template_path = output_dir / "index.html"
        if not template_path.exists():
            return []

        template_html = template_path.read_text(encoding="utf-8")
        site_title = self.config.site.title
        site_desc = self.config.site.description or f"Documentation built with {site_title}"
        files: list[str] = []

        # Collect all pages from nav (including nested children)
        pages = self._collect_nav_pages(nav)
        home_path = self._docs_home_path(nav)
        hero_preload = self._hero_preload(nav)
        trails = nav_trails(nav)

        for page in pages:
            path = page["path"]  # e.g. "/docs/concepts/configuration"
            title = page["title"]  # e.g. "YAML Configuration"

            # Build file system path — flat .html file so static hosts (GitHub Pages)
            # serve /docs/testing without a trailing-slash redirect.
            relative = path.lstrip("/")
            page_file = output_dir / f"{relative}.html"
            page_file.parent.mkdir(parents=True, exist_ok=True)

            # Build page-specific HTML
            page_title = self._format_page_title(title, site_title)
            page_desc = page.get("description") or f"{title} - {site_desc}"
            html = self._with_lang(template_html, page.get("lang"))

            # Add canonical URL, OG tags, and semantic no-JS SSR HTML before </head>
            tags = self._page_tags(path, page_title, page_desc, page)
            has_og_title_override = "og:title" in (page.get("seo") or {}) or "og:title" in head.clean(
                self.config.seo.metatags if self.config.seo else None
            )
            rendered_title = page_title if has_og_title_override else (tags.get("og:title") or page_title)
            # Replace <title> (honor seo.titleTemplate consistently with og:title)
            html = html.replace(
                "<title>Documentation</title>",
                f"<title>{self._escape_html(rendered_title)}</title>",
            )

            # Replace meta description
            html = html.replace(
                'content="Documentation built with PraisonAIUI"',
                f'content="{self._escape_html(page_desc)}"',
            )
            strip_keys = list(tags) + (["og:locale"] if page.get("lang") and "og:locale" not in tags else [])
            html = set_robots_meta(head.strip_meta(html, strip_keys), tags["robots"])
            seo_tags = head.render(tags)
            json_ld = self._build_json_ld(path, title, page_desc, trails.get(path, []), tags, page)

            # Render clean semantic HTML directly inside <div id="root"> (no <noscript> trap)
            page_ssr = self._get_noscript_content(output_dir, path)
            if path.rstrip("/") == home_path:
                page_ssr = prerender.render_docs_home_html(
                    self._docs_home(), site_title, site_desc,
                    self.config.site.route_base_docs, self._page_url, body_html=page_ssr,
                )
            crawl_nav = self._build_crawl_nav_html(nav)
            ssr_header = prerender.render_ssr_header(
                self.config.navbar, site_title, self.config.site.route_base_docs, self._page_url
            )
            ssr_footer = prerender.render_ssr_footer(self.config.footer, self._page_url)
            ssr_block = prerender.wrap_ssr_root(
                page_ssr, crawl_nav, header_html=ssr_header, footer_html=ssr_footer
            )

            # Inject SEO tags (and, on the docs home, the hero preload) before </head>
            head_extra = f"\n{hero_preload}" if hero_preload and path.rstrip("/") == home_path else ""
            if path in self._feeds:
                head_extra += "\n" + changelog.head_link(page_title, self._feeds[path])
            html = html.replace(
                "</head>",
                f"{seo_tags}\n{self._markdown_link(path)}\n{json_ld}{head_extra}\n</head>",
            )

            # Inject semantic SSR content inside <div id="root">, and the page's
            # markdown after it (docs/docLoader.ts adoptInlinedDoc)
            html = html.replace(
                '<div id="root"></div>',
                f'<div id="root">{ssr_block}</div>'
                + self._inline_doc_script(output_dir, path),
            )

            page_file.write_text(html, encoding="utf-8")
            files.append(f"{relative}.html")
            # Hosts that do not map /x to x.html (S3, `python -m http.server`)
            # serve /x/ from x/index.html; the canonical-URL script then drops
            # the slash. GitHub Pages and Netlify still answer /x with x.html.
            dir_index = output_dir / relative / "index.html"
            if not dir_index.exists():
                dir_index.parent.mkdir(parents=True, exist_ok=True)
                dir_index.write_text(html, encoding="utf-8")
                files.append(f"{relative}/index.html")

        return files

    @staticmethod
    def _with_lang(html: str, code: str | None) -> str:
        """``html`` with ``<html lang>`` set to the page's language (``navigation.languages``)."""
        return re.sub(r'(<html\b[^>]*?\blang=")[^"]*"', rf'\g<1>{code}"', html, count=1) if code else html

    def _collect_nav_pages(self, nav: dict) -> list[dict]:
        """Recursively collect all pages from docs-nav.json."""
        pages: list[dict] = []
        quiet = getattr(self, "_version_quiet", set())

        def walk(items: list[dict]) -> None:
            for item in items:
                if item.get("path"):
                    pages.append(
                        {
                            "path": item["path"],
                            # The page's own title (the sidebar may show a shorter nav_title)
                            "title": item.get("pageTitle") or item.get("title", ""),
                            "description": item.get("description", ""),
                            # An unindexed version's page: out of the sitemap and llms.txt, in search
                            "noindex": bool(item.get("noindex")) or item["path"] in quiet,
                            "hidden": bool(item.get("hidden")),
                            "searchable": item.get("searchable") is not False and not item.get("noindex"),
                            "seo": item.get("seo") or {},
                            "lastUpdated": item.get("lastUpdated"),
                            "lang": getattr(self, "_page_lang", {}).get(item["path"]),
                        }
                    )
                if item.get("children"):
                    walk(item["children"])

        walk(nav.get("items", []))
        return pages

    def _site_url(self) -> str | None:
        """The site's public URL, with the base path (``https://u.github.io/repo``)."""
        site = self._origin_url()
        if site and self.url_base and not site.endswith(self.url_base):
            site += self.url_base
        return site

    def _origin_url(self) -> str | None:
        if self.config.seo and self.config.seo.site_url:
            return self.config.seo.site_url.rstrip("/")
        for candidate in (self.base_path / "CNAME", self.base_path / "docs" / "CNAME"):
            if candidate.exists():
                domain = candidate.read_text(encoding="utf-8").strip()
                if domain and "." in domain:
                    return f"https://{domain.rstrip('/')}"
        return self._inferred_site_url

    def _public_path(self, path: str) -> str:
        """The URL a page is published at: the docs home (`/docs`, `/docs/index`) is the site root."""
        base = self.config.site.route_base_docs.rstrip("/")
        trimmed = path.rstrip("/") or "/"
        if trimmed in (base, f"{base}/index"):
            return "/"
        return path

    def _trailing_slash(self) -> bool:
        return bool(self.config.seo and self.config.seo.trailing_slash)

    def _page_url(self, path: str) -> str:
        """A page's absolute URL, ending in ``/`` with ``seo.trailingSlash`` (canonical, sitemap, llms)."""
        url = self._absolute_url(path)
        return with_slash(url) if self._trailing_slash() else url

    def _absolute_url(self, path: str) -> str:
        path = self._public_path(path)
        site = self._site_url()
        if not site:
            return f"{self.url_base}{path}" if path.startswith("/") else path
        if not path.startswith("/"):
            path = f"/{path}"
        return f"{site}{path}"

    def _md_url(self, path: str) -> str:
        """The URL of a page's agent-ready Markdown (``https://site/docs/guide.md``)."""
        return (self._site_url() or self.url_base) + am.page_md_path(path, self.config.site.route_base_docs)

    def _link_base(self, src: Path) -> dict[str, str]:
        """How links in ``src`` (a file in the docs folder) resolve: ``page_dir``, ``docs_base``, ``site``."""
        base = self.config.site.route_base_docs.rstrip("/")
        try:
            folder = src.parent.relative_to(self.base_path / self.config.content.docs.dir).as_posix()
        except ValueError:  # an endpoint page (openapi_pages.py): its links are absolute
            folder = "."
        return {"page_dir": f"{base}/{folder}".removesuffix("/.") or "/", "docs_base": base or "/",
                "site": self._site_url() or self.url_base}

    def _agent_markdown(self, src: Path, title: str, description: str, instructions: bool = True) -> str:
        """``src`` (a file in the docs folder) as agent-ready Markdown (compiler/agent_markdown.py)."""
        markdown = self.config.markdown
        return am.to_agent_markdown(
            self._page_text(src), title=title, description=description, **self._link_base(src),
            instructions=markdown.instructions if markdown and instructions else None,
        )

    def _write_feeds(self, output_dir: Path, nav: dict) -> list[str]:
        """``<page>/rss.xml`` for each page with front matter ``rss: true``: its ``<Update>``
        entries (compiler/changelog.py). The page's head links it (_generate_route_pages)."""
        files: list[str] = []
        self._feeds = {}  # `aiui dev` builds again with the same compiler
        scanner = DocsScanner(docs_dir=self.base_path)
        site_title = self.config.site.title
        for page in self._collect_nav_pages(nav):
            src = self._resolve_md_source(page["path"])
            text = self._page_text(src) if src else ""
            if not src or scanner._extract_frontmatter(text).get("rss") is not True:
                continue
            rel = f"{self._public_path(page['path']).strip('/')}/{changelog.FEED}".lstrip("/")
            url = f"{self._absolute_url(page['path']).rstrip('/')}/{changelog.FEED}"
            xml = changelog.feed(
                title=f"{page['title']} | {site_title}", description=page["description"],
                page_url=self._page_url(page["path"]), feed_url=url,
                entries=changelog.updates(self._strip_frontmatter(text), **self._link_base(src)),
            )
            (output_dir / rel).parent.mkdir(parents=True, exist_ok=True)
            (output_dir / rel).write_text(xml, encoding="utf-8")
            self._feeds[page["path"]] = url
            files.append(rel)
        return files

    def _generate_sitemap(self, output_dir: Path, nav: dict) -> list[str]:
        """sitemap.xml: every indexable page. A ``sitemap.xml`` next to the config
        is published instead; with ``seo.robots.index: false`` there is none."""
        custom = self._custom_root_file("sitemap.xml")
        if custom:
            (output_dir / "sitemap.xml").write_bytes(custom.read_bytes())
            return ["sitemap.xml"]
        if self._site_noindex():
            (output_dir / "sitemap.xml").unlink(missing_ok=True)
            return []
        site = self._site_url()
        if not site:
            return []

        urls = []
        rules = docs_access.page_rules(self)  # with content.docs.auth: open pages only
        pages = [p for p in self._collect_nav_pages(nav) if docs_access.is_public(rules, p["path"])]
        home = self._docs_home_path(nav)
        if docs_access.is_public(rules, "/") and not any(p["noindex"] and p["path"].rstrip("/") == home for p in pages):
            home_page = next((p for p in pages if p["path"].rstrip("/") == home), {})
            docs_dir = self.config.content.docs.dir if self.config.content and self.config.content.docs else "docs"
            root_lastmod = self._resolve_lastmod(
                self._resolve_md_source(home) or (self.base_path / docs_dir / "index.md"),
                home_page,
            )
            alternates = self._alternates(home_page) if home_page else {}
            urls.append(self._sitemap_url_entry(self._absolute_url("/"), root_lastmod, alternates))
        for page in pages:
            if page.get("noindex"):
                continue
            path = page["path"].rstrip("/") or "/"
            if self._public_path(path) == "/":
                continue  # the docs home is the site root, listed above
            loc = self._page_url(path)
            canon_override = (page.get("seo") or {}).get("canonical")
            if canon_override:
                resolved_canon = (
                    self._page_url(canon_override)
                    if canon_override.startswith("/") and not canon_override.startswith("//")
                    else canon_override
                )
                if resolved_canon != loc:
                    continue  # non-canonical page pointing elsewhere: keep out of sitemap.xml
            lastmod = self._resolve_lastmod(self._resolve_md_source(path), page)
            urls.append(self._sitemap_url_entry(loc, lastmod, self._alternates(page)))
        xhtml = ' xmlns:xhtml="http://www.w3.org/1999/xhtml"' if "<xhtml:link" in "".join(urls) else ""

        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"{xhtml}>\n'
            + "\n".join(urls)
            + "\n</urlset>\n"
        )
        (output_dir / "sitemap.xml").write_text(xml, encoding="utf-8")
        return ["sitemap.xml"]

    def _alternates(self, page: dict) -> dict[str, str]:
        """A page's translations as ``{hreflang: absolute URL}`` (compiler/lang.py)."""
        n = len(lang.HREFLANG)
        return {k[n:]: self._page_url(v) for k, v in page["seo"].items() if k.startswith(lang.HREFLANG)}

    @staticmethod
    def _sitemap_url_entry(loc: str, lastmod: str | None, alternates: dict[str, str] | None = None) -> str:
        safe_loc = Compiler._escape_html(loc)
        links = "".join(f'<xhtml:link rel="alternate" hreflang="{Compiler._escape_html(code)}" '
                        f'href="{Compiler._escape_html(url)}"/>' for code, url in (alternates or {}).items())
        if lastmod:
            return f"  <url><loc>{safe_loc}</loc><lastmod>{lastmod}</lastmod>{links}</url>"
        return f"  <url><loc>{safe_loc}</loc>{links}</url>"

    def _resolve_lastmod(self, path: Path | None, page: dict | None = None) -> str | None:
        """Prefer explicit ``lastUpdated`` or git commit date; omit on shallow git clones."""
        if page and page.get("lastUpdated"):
            return page["lastUpdated"]
        if not path or not path.is_file():
            return None
        from praisonaiui.compiler import page_meta

        cache = getattr(self, "_lastmod_cache", None)
        if cache is None:
            cache = {}
            self._lastmod_cache = cache
        key = str(path.resolve())
        if key in cache:
            return cache[key]
        date = page_meta.git_last_updated(path)
        if date:
            cache[key] = date
            return date
        # Inside a git repo where git_last_updated returned None (shallow clone boundary or
        # untracked file in a CI checkout), omit <lastmod> instead of emitting checkout mtime.
        if page_meta.git_root(str(path.parent)):
            cache[key] = None
            return None
        fallback = self._format_lastmod(path)
        cache[key] = fallback
        return fallback

    @staticmethod
    def _format_lastmod(path: Path | None) -> str | None:
        if not path or not path.is_file():
            return None
        from datetime import datetime, timezone

        mtime = path.stat().st_mtime
        return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d")

    def _resolve_md_source(self, route_path: str) -> Path | None:
        """Map a docs route path to its source markdown file."""
        if not self.config.content or not self.config.content.docs:
            return None

        base = self.config.site.route_base_docs.rstrip("/")
        if not route_path.startswith(base):
            return None

        if route_path.rstrip("/") in self._api_sources:
            return self._api_sources[route_path.rstrip("/")]
        if route_path.rstrip("/") in self._route_sources:
            candidate = self._route_sources[route_path.rstrip("/")]
            if candidate.is_file():
                return candidate
        rel = route_path[len(base) :].lstrip("/")
        docs_dir = self.base_path / self.config.content.docs.dir
        index_files = ["index.md", "index.mdx", "README.md", *self.config.content.docs.index_files]
        candidates = [docs_dir / f"{rel}.md", docs_dir / f"{rel}.mdx", *(docs_dir / rel / n for n in index_files)]
        if rel in ("", "index"):
            candidates[:0] = [docs_dir / "index.md", docs_dir / "index.mdx", *(docs_dir / n for n in index_files)]

        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def _generate_robots(self, output_dir: Path) -> list[str]:
        """robots.txt. A ``robots.txt`` next to the config is published instead.

        ``seo.robots.follow`` is a page-level hint (the robots meta); robots.txt
        cannot say it, so it no longer blocks ``/docs/``.
        """
        custom = self._custom_root_file("robots.txt")
        if custom:
            (output_dir / "robots.txt").write_bytes(custom.read_bytes())
            return ["robots.txt"]
        noindex = self._site_noindex()
        lines = ["User-agent: *", "Disallow: /" if noindex else "Allow: /"]
        signal = content_signal(
            self.config.seo.content_signals.model_dump() if self.config.seo and self.config.seo.content_signals else None
        )
        if signal and not noindex:
            lines.append(signal)

        site = self._site_url()
        if site and not noindex:
            lines.append(f"Sitemap: {site}/sitemap.xml")
            lines.append(f"# LLM index: {site}/llms.txt")

        (output_dir / "robots.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return ["robots.txt"]

    def _generate_search_index(self, output_dir: Path, nav: dict) -> list[str]:
        """Write ``search-index.json``: every page's headings and text for the
        docs search dialog (compiler/search_index.py), and the same split up
        under ``search-index/`` so the dialog downloads only what a query needs
        (not for a site with sign-in: docs_auth.py cuts the whole file per
        reader). ``noindex`` pages (and hidden ones, see publish.apply_indexing)
        are left out, as from the sitemap, and so are ``searchable: false`` pages."""
        import shutil

        from praisonaiui.compiler.search_index import SHARDS_DIR, page_entry, write_shards

        shutil.rmtree(output_dir / SHARDS_DIR, ignore_errors=True)  # an earlier build's
        if self.config.search and self.config.search.enabled is False:
            return []
        scanner = DocsScanner(docs_dir=self.base_path)
        pages = []
        for page in self._collect_nav_pages(nav):
            if not page["searchable"]:  # noindex pages too (an older version's stay: search filters by version)
                continue
            md_path = self._resolve_md_source(page["path"])
            text = self._page_text(md_path) if md_path else ""
            meta = scanner._extract_frontmatter(text)
            body = am.visibility(self._strip_frontmatter(text), "humans")
            pages.append(page_entry(page["path"], page["title"], page["description"], body, meta))
        if not pages:
            return []
        # Compact: older dialogs, the MCP server and Ask AI read it whole.
        text = json.dumps({"version": 1, "pages": pages}, ensure_ascii=False, separators=(",", ":"))
        (output_dir / "search-index.json").write_text(text, encoding="utf-8")
        docs = self.config.content.docs if self.config.content else None
        if docs and docs.auth:
            return ["search-index.json"]
        return ["search-index.json", *write_shards(output_dir, pages, text)]

    @staticmethod
    def _strip_frontmatter(content: str) -> str:
        if content.startswith("---"):
            end_idx = content.find("---", 3)
            if end_idx != -1:
                return content[end_idx + 3 :].lstrip("\n")
        return content

    def _patch_homepage_seo(self, output_dir: Path, nav: dict) -> None:
        """Add canonical and crawl hints to root index.html."""
        index_path = output_dir / "index.html"
        if not index_path.exists():
            return

        docs_home = self._docs_home_path(nav)

        site_title = self.config.site.title
        site_desc = self.config.site.description or f"Documentation for {site_title}"
        page_title = f"{site_title}"
        page = next((p for p in self._collect_nav_pages(nav) if p["path"].rstrip("/") == docs_home), {})
        tags = self._page_tags(docs_home, page_title, site_desc, page)
        json_ld = self._build_json_ld(docs_home, page_title, site_desc, (), tags, page)
        crawl_nav = self._build_crawl_nav_html(nav)

        html = self._with_lang(index_path.read_text(encoding="utf-8"), page.get("lang"))
        html = html.replace(
            "<title>Documentation</title>",
            f"<title>{self._escape_html(page_title)}</title>",
        )
        html = html.replace(
            'content="Documentation built with PraisonAIUI"',
            f'content="{self._escape_html(site_desc)}"',
        )
        if "</head>" in html and 'rel="canonical"' not in html:
            strip_keys = list(tags) + (["og:locale"] if page.get("lang") and "og:locale" not in tags else [])
            html = head.strip_meta(html, strip_keys).replace(
                "</head>", f"{head.render(tags)}\n{self._markdown_link(docs_home)}\n{json_ld}\n</head>", 1
            )
        html = set_robots_meta(html, tags["robots"])
        preload = self._hero_preload(nav)
        if preload and 'rel="preload" as="image"' not in html:
            html = html.replace("</head>", f"{preload}\n</head>", 1)
        if '<div id="root"></div>' in html:
            home_body = self._get_noscript_content(output_dir, docs_home)
            home_ssr = prerender.render_docs_home_html(
                self._docs_home(), site_title, site_desc,
                self.config.site.route_base_docs, self._page_url, body_html=home_body,
            )
            ssr_header = prerender.render_ssr_header(
                self.config.navbar, site_title, self.config.site.route_base_docs, self._page_url
            )
            ssr_footer = prerender.render_ssr_footer(self.config.footer, self._page_url)
            ssr_block = prerender.wrap_ssr_root(
                home_ssr, crawl_nav, header_html=ssr_header, footer_html=ssr_footer
            )
            html = html.replace(
                '<div id="root"></div>',
                f'<div id="root">{ssr_block}</div>'
                + self._inline_doc_script(output_dir, docs_home),
            )
        index_path.write_text(html, encoding="utf-8")

    def _patch_not_found_page(self, output_dir: Path) -> None:
        """Give ``404.html`` a real title, description, and semantic no-JS 404 body."""
        not_found = output_dir / "404.html"
        if not not_found.is_file():
            return
        site_title = self.config.site.title
        title = f"Page Not Found | {site_title}"
        desc = f"The requested page on {site_title} could not be found."
        html = not_found.read_text(encoding="utf-8")
        html = html.replace("<title>Documentation</title>", f"<title>{self._escape_html(title)}</title>")
        html = html.replace(
            'content="Documentation built with PraisonAIUI"',
            f'content="{self._escape_html(desc)}"',
        )
        llms_url = self._absolute_url("/llms.txt") if (output_dir / "llms.txt").is_file() else None
        sitemap_url = self._absolute_url("/sitemap.xml") if (output_dir / "sitemap.xml").is_file() else None
        if '<div id="root"></div>' in html:
            ssr_404 = prerender.not_found_html(
                site_title,
                self._page_url("/"),
                llms_url,
                sitemap_url,
            )
            html = html.replace('<div id="root"></div>', f'<div id="root">{ssr_404}</div>', 1)
        not_found.write_text(html, encoding="utf-8")

    def _write_root_agent_files(self, output_dir: Path) -> list[str]:
        """Write root ``index.md`` (mirror of docs home) and ``404.md`` for agents."""
        written: list[str] = []
        base = self.config.site.route_base_docs.strip("/")
        docs_index_md = output_dir / base / "index.md" if base else output_dir / "index.md"
        root_index_md = output_dir / "index.md"
        if docs_index_md.is_file() and docs_index_md != root_index_md:
            root_index_md.write_bytes(docs_index_md.read_bytes())
            written.append("index.md")
        llms_url = self._absolute_url("/llms.txt") if (output_dir / "llms.txt").is_file() else None
        sitemap_url = self._absolute_url("/sitemap.xml") if (output_dir / "sitemap.xml").is_file() else None
        md_404 = prerender.not_found_markdown(
            self.config.site.title,
            self._page_url("/"),
            llms_url,
            sitemap_url,
        )
        (output_dir / "404.md").write_text(md_404, encoding="utf-8")
        written.append("404.md")
        return written

    @staticmethod
    def _format_page_title(title: str, site_title: str) -> str:
        """Return ``title | site_title``, avoiding duplicate ``Site | Site`` or double brand."""
        t = (title or "").strip()
        s = (site_title or "").strip()
        if not t or t.casefold() == s.casefold():
            return s or t
        if len(s) >= 2 and re.search(rf"\b{re.escape(s)}\b", t, re.I):
            return t
        return f"{t} | {s}" if s else t

    @staticmethod
    def _og_locale(lang_code: str | None) -> str | None:
        if not lang_code:
            return None
        code = lang_code.strip().replace("-", "_")
        if "_" in code:
            a, b = code.split("_", 1)
            return f"{a.lower()}_{b.upper()}"
        mapping = {
            "en": "en_US", "fr": "fr_FR", "de": "de_DE", "es": "es_ES", "it": "it_IT",
            "pt": "pt_BR", "ja": "ja_JP", "ko": "ko_KR", "zh": "zh_CN", "nl": "nl_NL",
            "ru": "ru_RU", "ar": "ar_AR", "hi": "hi_IN", "ta": "ta_IN", "te": "te_IN", "ml": "ml_IN",
        }
        return mapping.get(code.lower())

    def _docs_home_path(self, nav: dict) -> str:
        """The route of the docs home page (``<routeBaseDocs>/index`` unless the nav names another)."""
        base = self.config.site.route_base_docs.rstrip("/") or "/docs"
        expected = f"{base}/index"
        for page in self._collect_nav_pages(nav):
            p = page["path"].rstrip("/")
            if p == expected or p.endswith(expected):
                return p or expected
        return expected

    def _hero_preload(self, nav: dict) -> str:
        """Preload tags for the docs home hero image (docs_home.hero_preload_tags)."""
        from praisonaiui.compiler.docs_home import hero_preload_tags

        tags = hero_preload_tags(self._docs_home(), self._docs_home_path(nav), self._color_mode())
        return self._ROOT_URL_RE.sub(rf"\1\2{self.url_base}/", tags) if self.url_base else tags

    def _build_crawl_nav_html(self, nav: dict) -> str:
        """Static nav links for non-JS crawlers (public pages only under docs.auth, R8)."""
        rules = docs_access.page_rules(self)
        links: list[str] = []
        for page in self._collect_nav_pages(nav):
            if page["hidden"] or page.get("noindex") or not docs_access.is_public(rules, page["path"]):
                continue
            path = page["path"].rstrip("/") or "/"
            title = self._escape_html(page["title"])
            url = self._escape_html(self._page_url(path))
            links.append(f'<li><a href="{url}">{title}</a></li>')

        if not links:
            return ""

        return (
            '<nav aria-label="Documentation">'
            f'<ul>{"".join(links)}</ul>'
            "</nav>"
        )

    def _page_tags(self, path: str, title: str, description: str, page: dict | None = None) -> dict[str, str]:
        """The page's head tags (compiler/seo.py): the defaults below, then
        ``seo.metatags``, then the page's ``seo`` map (``seo.paths`` + frontmatter)."""
        page = page or {}
        seo = self.config.seo
        site_title = self.config.site.title
        # The page's own title, without the " | Site" suffix
        page_title = title.removesuffix(f" | {site_title}")
        template = seo.title_template if seo and seo.title_template else ""
        if page_title.strip().casefold() == site_title.strip().casefold() or (
            len(site_title.strip()) >= 2 and re.search(rf"\b{re.escape(site_title.strip())}\b", page_title, re.I)
        ):
            t = page_title.strip() or site_title
        elif "%s" in template:
            parts = template.split("%s")
            if len(parts) >= 3:
                t = f"{parts[0]}{page_title}{parts[1]}{site_title}{''.join(parts[2:])}"
            else:
                t = template.replace("%s", page_title, 1)
        else:
            t = template or title

        is_home = self._public_path(path) == "/"
        tags = {
            "canonical": self._page_url(path),
            "og:title": t,
            "og:description": description,
            "og:type": "website" if is_home else "article",
            "og:site_name": site_title,
            "twitter:title": t,
            "twitter:description": description,
            "robots": self._robots_meta(bool(page.get("noindex"))),
            "is-agentic-site-type": (seo.site_type if seo and seo.site_type else "content"),
        }
        locale = self._og_locale(page.get("lang") or (self.config.i18n.default_locale if self.config.i18n else None))
        if locale:
            tags["og:locale"] = locale
        image = self._og_image(path, page)
        if image:
            tags["og:image"] = image
        if seo and seo.twitter and "handle" in seo.twitter:
            tags["twitter:site"] = seo.twitter["handle"]
        overrides = {**head.clean(seo.metatags if seo else None), **page.get("seo", {})}
        tags = head.merge(tags, overrides, self._absolute_url)
        for key in ("canonical", "og:url"):
            ov = overrides.get(key)
            if isinstance(ov, str) and ov.startswith("/") and not ov.startswith("//"):
                tags[key] = self._page_url(ov)
        if "canonical" in overrides and "og:url" not in overrides and "canonical" in tags:
            tags["og:url"] = tags["canonical"]
        for key, value in page.get("seo", {}).items():  # translations: URLs as the canonical writes them
            if key.startswith(lang.HREFLANG) and value.startswith("/"):
                tags[key] = self._page_url(value)
        return tags

    def _og_image(self, path: str, page: dict) -> str | None:
        """The page's ``og:image`` before overrides: its generated social card, else
        ``seo.defaultImage`` (absolute)."""
        if path in self._og_cards:
            return self._absolute_url("/" + og.card_path(path))
        image = self.config.seo.default_image if self.config.seo else None
        if image and not image.startswith(("http://", "https://")):
            image = self._absolute_url(image)
        return image

    def _plan_og_cards(self, nav: dict) -> list[str]:
        """A social card (og_image.py) for each page whose og:image no tag layer sets; its
        URL goes into the page's ``seo`` map, so the docs app sets it on navigation too.
        Returns the build note when Pillow is missing."""
        seo = self.config.seo
        if (seo and not seo.og_images) or "og:image" in head.clean(seo.metatags if seo else None):
            return []
        if not og.available():
            return [og.NOTE]
        dark = self._color_mode() != "light"
        site = urlparse(self._site_url() or "")
        base = og.Card(title="", site=self.config.site.title, host=(site.netloc + site.path).rstrip("/"),
                       logo=og.logo_file(self.config, self.base_path, dark), **og.style(self.config.site.theme, dark))
        trails = nav_trails(nav)
        for item in walk_nav(nav.get("items", [])):
            path, tags = item.get("path"), item.get("seo") or {}
            if not path or item.get("href") or "og:image" in tags:
                continue
            crumbs = trails.get(path) or []
            self._og_cards[path] = replace(
                base, title=item.get("pageTitle") or item.get("title", ""), description=item.get("description", ""),
                eyebrow=crumbs[-1]["title"] if crumbs else "",
            )
            item["seo"] = {**tags, "og:image": "/" + og.card_path(path)}
        return []

    def _markdown_link(self, path: str) -> str:
        """``<link rel="alternate">`` tags for page Markdown and site ``llms.txt``."""
        href = self._escape_html(self._md_url(path))
        tags = f'  <link rel="alternate" type="text/markdown" href="{href}" />'
        if getattr(self, "_has_llms", False):
            llms_href = self._escape_html(self._absolute_url("/llms.txt"))
            tags += f'\n  <link rel="alternate" type="text/plain" href="{llms_href}" title="LLMs index" />'
        return tags

    def _build_json_ld(
        self, path: str, title: str, description: str, trail: list[dict] | tuple = (),
        tags: dict[str, str] | None = None, page: dict | None = None,
    ) -> str:
        """One JSON-LD ``@graph`` script (compiler/seo.py json_ld); the docs app keeps it
        while ``data-page`` is the page it shows."""
        tags = tags or {}
        url = tags.get("canonical") or self._page_url(path)
        org = self.config.seo.organization if self.config.seo else None
        logo = (org and org.logo) or (self.config.logo and self._asset(self.config.logo.light)) or self.config.site.logo
        if logo and not logo.startswith(("http://", "https://", "/")):
            logo = None  # an emoji or a relative name, not an image URL
        if not logo:
            # Auto-fallback to the generated raster PNG social card (Google-valid Organization logo).
            docs_home = f"{self.config.site.route_base_docs.rstrip('/') or '/docs'}/index"
            home_card = docs_home if docs_home in self._og_cards else next(iter(self._og_cards), None)
            if home_card:
                logo = "/" + og.card_path(home_card)
            elif self.config.seo and self.config.seo.default_image:
                di = self.config.seo.default_image
                if not re.split(r"[?#]", di, maxsplit=1)[0].lower().endswith(".svg"):
                    logo = di
        search = self.config.search
        contact_url = org.contact_url if org else None
        if contact_url and contact_url.startswith("/"):
            contact_url = self._absolute_url(contact_url)
        site = {
            "url": self._site_url() or self.url_base,
            "name": self.config.site.title,
            "description": self.config.site.description or "",
            "search": not (search and search.enabled is False),
            "organization": {
                "name": org and org.name,
                "url": org and org.url,
                "description": org and org.description,
                "logo": self._absolute_url(logo) if logo and logo.startswith("/") else logo,
                "email": org and org.email,
                "telephone": org and org.telephone,
                "contactUrl": contact_url,
                "address": org and org.address,
                "sameAs": org.same_as if org else [],
            },
        }
        is_home = self._public_path(path) == "/"
        crumbs = [(c["title"], self._page_url(c["path"])) for c in trail if c.get("path")]
        if not is_home:
            home_url = self._page_url("/")
            if not crumbs or crumbs[0][1] != home_url:
                crumbs = [(self.config.site.title, home_url), *crumbs]
        ld = head.json_ld({
            "url": url, "title": title, "description": description,
            "isHome": is_home,
            "crumbs": crumbs,
            "dateModified": self._resolve_lastmod(self._resolve_md_source(path), page),
            "inLanguage": (page or {}).get("lang") or (self.config.i18n.default_locale if self.config.i18n else None),
            "keywords": tags.get("keywords"),
            "image": tags.get("og:image"),
        }, site)
        return (f'  <script type="application/ld+json" id="aiui-jsonld" data-page="{self._escape_html(url)}">'
                f"{json_for_html(ld, separators=None)}</script>")

    # The JSON script docs/docLoader.ts adoptInlinedDoc() reads.
    INITIAL_DOC_ID = "aiui-initial-doc"
    # Largest page inlined; a bigger one is fetched as before.
    INITIAL_DOC_MAX_BYTES = 200_000

    def _inline_doc_script(self, output_dir: Path, path: str) -> str:
        """The page's published markdown as a JSON script, so it renders without a request.

        The URL is the file ``aiui build`` publishes next to the page; the
        loader uses the text only when the app asks for that same URL. ``<``,
        ``>`` and ``&`` are escaped so the text can never close the tag.
        """
        relative = path.strip("/")
        for candidate in (output_dir / f"{relative}{am.SOURCE_SUFFIX}", output_dir / relative / f"index{am.SOURCE_SUFFIX}"):
            if candidate.is_file() and candidate.stat().st_size <= self.INITIAL_DOC_MAX_BYTES:
                url = "/" + candidate.relative_to(output_dir).as_posix()
                expected = loader_source_url(path)
                if url != expected:
                    self._inline_mismatches.append(
                        f"{path}: inlined Markdown is keyed {url} but the docs app requests {expected}; "
                        "the page fetches it on every load"
                    )
                text = candidate.read_text(encoding="utf-8")
                payload = json_for_html({"url": url, "text": text}, separators=None)
                return f'<script type="application/json" id="{self.INITIAL_DOC_ID}">{payload}</script>'
        return ""

    def _get_noscript_content(self, output_dir: Path, path: str) -> str:
        """Load cleaned agent Markdown (falling back to source) and convert to semantic HTML."""
        relative = path.lstrip("/")
        # Prefer the cleaned agent-ready `.md` (MDX tags like <Steps>, <Card>, <Tabs> already converted
        # and internal links already resolved); fall back to `.source.md`.
        md_candidates = [
            output_dir / f"{relative}.md",
            output_dir / relative / "index.md",
            output_dir / f"{relative}{am.SOURCE_SUFFIX}",
            output_dir / relative / f"index{am.SOURCE_SUFFIX}",
        ]

        md_content = None
        for candidate in md_candidates:
            if candidate.exists():
                md_content = candidate.read_text(encoding="utf-8")
                break

        if not md_content:
            return ""

        return prerender.markdown_to_semantic_html(
            md_content,
            site_url=self._site_url() or self.url_base,
            docs_base=self.config.site.route_base_docs,
            trailing_slash=self._trailing_slash(),
        )

    @staticmethod
    def _simple_md_to_html(md: str) -> str:
        """Convert Markdown to escaped semantic HTML for no-JS SSR output."""
        return prerender.markdown_to_semantic_html(md)

    @staticmethod
    def _inline_md_to_html(text: str) -> str:
        """Convert inline Markdown (links, emphasis, code) to escaped HTML."""
        return prerender.inline_md_to_html(text)

    @staticmethod
    def _escape_html(text: str) -> str:
        """Escape HTML special characters for meta tags."""
        return (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    def _copy_docs(self, output_dir: Path) -> list[str]:
        """Copy markdown docs to output directory for content loading."""
        import shutil

        if not self.config.content or not self.config.content.docs:
            return []

        docs_config = self.config.content.docs
        docs_dir = self.base_path / docs_config.dir

        if not docs_dir.exists():
            return []

        # Create output docs directory
        docs_output = output_dir / "docs"
        if docs_output.exists():
            shutil.rmtree(docs_output)

        # Copy the docs folder, less what content.docs.exclude and .aiuiignore
        # leave out: an excluded draft is never published, page or asset.
        patterns = self._exclude_patterns()
        self._excluded = []

        def ignore(folder: str, names: list[str]) -> set[str]:
            rel_dir = Path(folder).relative_to(docs_dir).as_posix()
            skipped = set()
            for name in names:
                rel = name if rel_dir == "." else f"{rel_dir}/{name}"
                if is_excluded(rel, patterns):
                    skipped.add(name)
                    self._excluded.append(rel + ("/" if (Path(folder) / name).is_dir() else ""))
            return skipped

        shutil.copytree(docs_dir, docs_output, ignore=ignore if patterns else None)
        for rel in self._excluded:  # a folder left empty by the exclude goes too
            folder = (docs_output / rel.rstrip("/")).parent
            while folder != docs_output and folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
                folder = folder.parent

        # The client fetches a page's markdown at `<route>.md`. A page whose
        # route differs from its file (`typescript/index.md` -> /docs/typescript,
        # `adr/0001-x.md` -> /docs/adr/x) also gets a copy at its route, so a
        # static host with no server logic finds it.
        route_dir = output_dir / self.config.site.route_base_docs.strip("/")
        base = self.config.site.route_base_docs.rstrip("/")
        scanner = DocsScanner(
            docs_dir=docs_dir,
            include=docs_config.include,
            exclude=patterns,
            index_files=docs_config.index_files,
            read=self._page_text,
        )
        # The browser renders the source (`<route>.source.md`); `<route>.md`,
        # and the copy of the page's own file, are the agent-ready Markdown.
        for page in scanner.scan():
            if external_url(page.frontmatter):  # a sidebar link elsewhere: nothing to publish
                (docs_output / page.path.relative_to(docs_dir)).unlink(missing_ok=True)
                continue
            md = route_dir / am.page_md_path(f"/{page.slug}", "/").lstrip("/")
            md.parent.mkdir(parents=True, exist_ok=True)
            md.with_name(md.name[: -len(".md")] + am.SOURCE_SUFFIX).write_text(self._page_text(page.path), encoding="utf-8")
            text = self._with_related(self._agent_markdown(page.path, page.title, page.description), f"{base}/{page.slug}".rstrip("/"))
            own = docs_output / page.path.relative_to(docs_dir)
            for target in {md, own} if own.exists() else {md}:
                target.write_text(text, encoding="utf-8")
        # Endpoint pages generated from OpenAPI specs: published the same way.
        for api_page in self._api.pages if self._api else []:
            md = route_dir / am.page_md_path(f"/{api_page.slug}", "/").lstrip("/")
            src = md.with_name(md.name[: -len(".md")] + am.SOURCE_SUFFIX)
            md.parent.mkdir(parents=True, exist_ok=True)
            src.write_text(api_page.text, encoding="utf-8")
            text = self._agent_markdown(src, api_page.title, api_page.description)
            md.write_text(self._with_related(text, f"{base}/{api_page.slug}"), encoding="utf-8")
            self._api_sources[f"{base}/{api_page.slug}"] = src

        # Return list of copied files (simplified)
        return ["docs/"]
