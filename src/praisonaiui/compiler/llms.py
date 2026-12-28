"""``llms.txt`` and ``llms-full.txt`` (docs/features/ai-ready-docs.md).

``llms.txt`` has one ``##`` section per nav group linking each page's agent-ready
``.md``; ``llms-full.txt`` holds those pages. Both are also at ``/.well-known/``;
with ``navigation.languages`` they hold the default language, and each other
language has its own ``llms-<code>.txt``;
a file of the same name next to ``aiui.yaml`` is published instead.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from praisonaiui.compiler import languages
from praisonaiui.compiler.agent_markdown import instructions_block

if TYPE_CHECKING:
    from praisonaiui.compiler.compiler import Compiler


def _indexed(c: Compiler, items: list[dict], lang: str | None = None) -> list[dict]:
    """Indexable pages; ``lang``: that language's only, else every page but other languages' (languages.py)."""
    other = getattr(c, "_other_lang", set())
    return [p for p in c._collect_nav_pages({"items": items}) if not p["noindex"]
            and (p["lang"] == lang if lang else p["path"] not in other)]


def _language_files(c: Compiler, items: list[dict]) -> dict[str, str]:
    """``llms-<code>.txt`` for each language besides the default: its pages, one list."""
    out = {}
    for lang, sub in languages.resolved(c.config.navigation):
        pages = _indexed(c, items, lang.language) if sub and not lang.hidden else []
        if pages:
            lines = [*_header(c), "", f"## Docs ({lang.name or lang.language})", ""]
            lines += [f"- [{p['title']}]({c._md_url(p['path'])})" + (f": {p['description']}" if p["description"] else "")
                      for p in pages]
            out[f"llms-{lang.language.lower()}.txt"] = "\n".join(lines) + "\n"
    return out


def _header(c: Compiler) -> list[str]:
    site = c.config.site
    lines = [f"# {site.title}", "", f"> {site.description or f'Documentation for {site.title}'}"]
    block = instructions_block(c.config.markdown.instructions if c.config.markdown else None)
    if block:
        lines += ["", block]
    else:
        lines += [
            "",
            f"## When to use {site.title}",
            "",
            f"Use this documentation when answering questions about installing, configuring, or using {site.title}. "
            "Prefer fetching individual `.md` page URLs listed below or sending `Accept: text/markdown` on any page route.",
        ]
    return lines


def _package_links(c: Compiler) -> list[tuple[str, str]]:
    """Extract official CLI/package registry URLs (PyPI, npm, Homebrew) from config."""
    registries = ("pypi.org/project/", "npmjs.com/package/", "formulae.brew.sh/")
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    candidates: list[tuple[str, str]] = []
    if c.config.seo and c.config.seo.organization:
        for url in c.config.seo.organization.same_as or []:
            candidates.append(("Official package / CLI", url))
    if c.config.footer:
        for col in c.config.footer.links or []:
            for item in col.items or []:
                candidates.append((item.label or "Package", item.href or ""))
    for label, url in candidates:
        if any(r in url for r in registries) and url not in seen:
            seen.add(url)
            out.append((label, url))
    return out


def _index(c: Compiler, items: list[dict], full: bool, translations: tuple[str, ...] = ()) -> str:
    """One section per top-level nav group; pages outside a group first, as ``Docs``."""
    loose = [item for item in items if not item.get("children")]
    sections = [("Docs", _indexed(c, loose))]
    sections += [(item["title"], _indexed(c, [item])) for item in items if item.get("children")]
    lines = _header(c)
    for name, pages in sections:
        lines += ["", f"## {name}", ""] if pages else []
        for page in pages:
            entry = f"- [{page['title']}]({c._md_url(page['path'])})"
            lines.append(f"{entry}: {page['description']}" if page["description"] else entry)
    if c._spec_files or c._has_docs_api:
        lines += ["", "## OpenAPI specs", ""]
        if c._spec_files:
            lines += [f"- [{title}]({c._absolute_url('/' + file)})" for title, file in c._spec_files]
        else:
            lines.append(
                f"- [{c.config.site.title} Documentation API (OpenAPI 3.1)]({c._absolute_url('/openapi.json')}): "
                "Public, read-only search and retrieval API (no authentication or OAuth required)"
            )
            lines.append(
                "- Versioning & deprecation policy: Stable `/api/v1` endpoints; breaking changes introduce a new major "
                "URL prefix (`/api/v2`) and deprecated endpoints emit RFC 9745 `Deprecation` and RFC 8594 `Sunset` "
                "headers at least 90 days before removal."
            )
        lines.append(f"- [API Catalog (RFC 9727)]({c._absolute_url('/.well-known/api-catalog')})")
    pkg_links = _package_links(c)
    if pkg_links:
        lines += ["", "## CLI & Package Registry", ""]
        lines += [f"- [{label}]({url})" for label, url in pkg_links]
    if translations:  # the other languages' indexes
        lines += ["", "## Languages", ""] + [f"- [{n}]({c._absolute_url('/' + n)})" for n in translations]
    optional: list[str] = []
    if full:
        optional.append(f"- [Complete documentation]({c._absolute_url('/llms-full.txt')}): All pages in one file")
    if c._has_agent_skills:
        optional.append(
            f"- [Agent Skills Discovery]({c._absolute_url('/.well-known/agent-skills/index.json')}): Machine-readable skill manifest"
        )
    if c._site_url():
        optional.append(f"- [XML Sitemap]({c._absolute_url('/sitemap.xml')}): Indexable URLs")
    if optional:
        lines += ["", "## Optional", "", *optional]
    return "\n".join(lines) + "\n"


def _full(c: Compiler, pages: list[dict]) -> str:
    parts = ["\n".join(_header(c))]
    for page in pages:
        src = c._resolve_md_source(page["path"])
        if src:
            md = c._agent_markdown(src, page["title"], page["description"], instructions=False)
            first, _, rest = md.partition("\n")
            parts.append(f"{first}\n\nSource: {c._page_url(page['path'].rstrip('/') or '/')}\n{rest.rstrip()}")
    return "\n\n---\n\n".join(parts) + "\n" if len(parts) > 1 else ""


def write_llms_files(c: Compiler, output_dir: Path, nav: dict) -> list[str]:
    """Write llms-full.txt and llms.txt (and their /.well-known/ copies); return their paths."""
    names = ("llms-full.txt", "llms.txt")
    for name in names:
        (output_dir / name).unlink(missing_ok=True)
        (output_dir / ".well-known" / name).unlink(missing_ok=True)
    items = nav.get("items", [])
    if c._site_noindex() or not _indexed(c, items):
        return []
    files: list[str] = []
    translated = _language_files(c, items)
    for name, text in translated.items():
        (output_dir / name).write_text(text, encoding="utf-8")
        files.append(name)
    for name in names:
        custom = c._custom_root_file(name)
        if custom:
            text = custom.read_text(encoding="utf-8")
        elif name == "llms.txt":
            text = _index(c, items, full="llms-full.txt" in files, translations=tuple(translated))
        else:
            text = _full(c, _indexed(c, items))
        for path in (output_dir / name, output_dir / ".well-known" / name) if text else ():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            files.append(path.relative_to(output_dir).as_posix())
    return files
