"""No-JS semantic HTML prerendering for ``aiui build`` pages.

Produces clean, strictly HTML-escaped semantic HTML (``<main><article>…</article></main>``)
placed directly inside ``<div id="root">`` between ``<!--aiui-ssr-start-->`` and
``<!--aiui-ssr-end-->`` markers so crawlers, AI agents, and browsers without JavaScript
read real page headings, prose, code, tables, lists, and links immediately.

React mounts with ``createRoot(rootEl).render(...)`` and replaces the SSR subtree cleanly.
Under bearer/token auth, :func:`praisonaiui.http_guard.strip_page_content` removes the
marked SSR block so private docs never leak before authentication (R8).
"""

from __future__ import annotations

import html
import posixpath
import re
from typing import Callable

SSR_START = "<!--aiui-ssr-start-->"
SSR_END = "<!--aiui-ssr-end-->"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_UL_RE = re.compile(r"^[-*+]\s+(.+)$")
_OL_RE = re.compile(r"^\d+[.)]\s+(.+)$")
_HR_RE = re.compile(r"^(?:[-*_]\s*){3,}$")
_TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_SAFE_HREF_RE = re.compile(r"^(?:/(?!/)[^\s\"'<>]*|https?://[^\s\"'<>]+)$", re.I)


def _safe_href(href: str) -> str | None:
    """Return ``href`` if it is a safe root-relative or http(s) URL, else None (R9)."""
    cleaned = href.strip()
    if not cleaned or not _SAFE_HREF_RE.match(cleaned):
        return None
    return cleaned


def _html_link_href(href: str) -> str:
    """Turn internal ``/docs/...md`` agent-markdown links back into HTML page URLs for SSR."""
    path, sep, frag = href.partition("#")
    if path.endswith(".md") and "/docs/" in path:
        if path.endswith("/docs/index.md"):
            path = path[: -len("docs/index.md")]
        else:
            path = path[:-3]
        return f"{path}#{frag}" if sep and frag else path
    return href


def inline_md_to_html(text: str) -> str:
    """Convert inline Markdown (code spans, links, bold, italic) to escaped HTML (R9)."""
    # Protect inline code spans first so brackets/asterisks inside code stay literal.
    codes: list[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        codes.append(f"<code>{html.escape(m.group(1), quote=True)}</code>")
        return f"\x00CODE{len(codes) - 1}\x00"

    work = _INLINE_CODE_RE.sub(_stash_code, text)

    # Render markdown images as plain alt text (avoids broken relative image paths in SSR).
    work = _IMAGE_RE.sub(lambda m: m.group(1), work)

    # Extract links before escaping so we can validate & escape href and label independently.
    links: list[str] = []

    def _stash_link(m: re.Match[str]) -> str:
        label = html.escape(m.group(1), quote=True)
        href = _safe_href(m.group(2))
        if href:
            safe_url = html.escape(_html_link_href(href), quote=True)
            links.append(f'<a href="{safe_url}">{label}</a>')
        else:
            links.append(label)
        return f"\x00LINK{len(links) - 1}\x00"

    work = _LINK_RE.sub(_stash_link, work)
    escaped = html.escape(work, quote=True)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)

    for idx, anchor in enumerate(links):
        escaped = escaped.replace(f"\x00LINK{idx}\x00", anchor)
    for idx, snippet in enumerate(codes):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", snippet)
    return escaped


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def markdown_to_semantic_html(md: str) -> str:
    """Convert Markdown (ideally agent-cleaned Markdown) to strictly escaped semantic HTML."""
    lines = md.splitlines()
    out: list[str] = []
    i = 0

    # Strip leading YAML frontmatter block if present.
    if lines and lines[0].strip() == "---":
        for end_idx in range(1, len(lines)):
            if lines[end_idx].strip() in ("---", "..."):
                i = end_idx + 1
                break

    list_tag: str | None = None
    in_blockquote = False
    para_lines: list[str] = []

    def flush_para() -> None:
        if para_lines:
            joined = " ".join(para_lines)
            out.append(f"<p>{inline_md_to_html(joined)}</p>")
            para_lines.clear()

    def close_list() -> None:
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    def close_quote() -> None:
        nonlocal in_blockquote
        if in_blockquote:
            out.append("</blockquote>")
            in_blockquote = False

    n = len(lines)
    while i < n:
        raw = lines[i]
        stripped = raw.strip()

        # Fenced code block (``` or ~~~)
        if stripped.startswith(("```", "~~~")):
            flush_para()
            close_list()
            close_quote()
            fence = stripped[:3]
            lang = re.sub(r"[^a-zA-Z0-9_+-]", "", stripped[3:].split()[0]) if len(stripped) > 3 and stripped[3:].strip() else ""
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith(fence):
                code_lines.append(lines[i])
                i += 1
            i += 1  # consume closing fence
            code_text = html.escape("\n".join(code_lines), quote=False)
            cls = f' class="language-{lang}"' if lang else ""
            out.append(f"<pre><code{cls}>{code_text}</code></pre>")
            continue

        # Blank line
        if not stripped:
            flush_para()
            close_list()
            close_quote()
            i += 1
            continue

        # Heading
        hm = _HEADING_RE.match(stripped)
        if hm:
            flush_para()
            close_list()
            close_quote()
            level = len(hm.group(1))
            out.append(f"<h{level}>{inline_md_to_html(hm.group(2))}</h{level}>")
            i += 1
            continue

        # Horizontal rule
        if _HR_RE.match(stripped):
            flush_para()
            close_list()
            close_quote()
            out.append("<hr />")
            i += 1
            continue

        # Pipe table (header row + separator row)
        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            flush_para()
            close_list()
            close_quote()
            headers = _split_table_row(stripped)
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                rows.append(_split_table_row(lines[i]))
                i += 1
            th = "".join(f"<th>{inline_md_to_html(c)}</th>" for c in headers)
            body_rows = []
            for row in rows:
                tds = "".join(f"<td>{inline_md_to_html(c)}</td>" for c in row)
                body_rows.append(f"<tr>{tds}</tr>")
            tbody = f"<tbody>{''.join(body_rows)}</tbody>" if body_rows else ""
            out.append(f"<table><thead><tr>{th}</tr></thead>{tbody}</table>")
            continue

        # Blockquote
        if stripped.startswith(">"):
            flush_para()
            close_list()
            if not in_blockquote:
                out.append("<blockquote>")
                in_blockquote = True
            qtext = stripped[1:].lstrip()
            if qtext:
                out.append(f"<p>{inline_md_to_html(qtext)}</p>")
            i += 1
            continue
        close_quote()

        # Unordered list item
        ulm = _UL_RE.match(stripped)
        if ulm:
            flush_para()
            if list_tag != "ul":
                close_list()
                out.append("<ul>")
                list_tag = "ul"
            out.append(f"<li>{inline_md_to_html(ulm.group(1))}</li>")
            i += 1
            continue

        # Ordered list item
        olm = _OL_RE.match(stripped)
        if olm:
            flush_para()
            if list_tag != "ol":
                close_list()
                out.append("<ol>")
                list_tag = "ol"
            out.append(f"<li>{inline_md_to_html(olm.group(1))}</li>")
            i += 1
            continue

        close_list()
        para_lines.append(stripped)
        i += 1

    flush_para()
    close_list()
    close_quote()
    return "\n".join(out)


def _resolve_doc_href(raw: str, docs_base: str, page_url: Callable[[str], str]) -> str | None:
    """Resolve a relative ``docsHome`` link (e.g. ``tutorials/01-first-chat.md``) to its public URL."""
    href = raw.strip()
    if not href:
        return None
    if href.startswith(("http://", "https://")):
        return href
    if href.startswith("/"):
        return page_url(href)
    base = docs_base.rstrip("/")
    path, sep, frag = href.partition("#")
    path = re.sub(r"\.(?:mdx?|html)$", "", path, flags=re.I)
    # Strip leading numeric ordering prefix on each segment (matching DocsScanner._path_to_slug)
    parts = [re.sub(r"^\d+-", "", seg) for seg in posixpath.normpath(path).split("/") if seg and seg != "."]
    if parts and parts[-1].lower() in ("index", "readme"):
        parts = parts[:-1]
    route = f"{base}/{'/'.join(parts)}" if parts else (base or "/")
    url = page_url(route)
    return f"{url}#{frag}" if sep and frag else url


def render_docs_home_html(
    docs_home: dict | None,
    site_title: str,
    site_desc: str,
    docs_base: str,
    page_url: Callable[[str], str],
    body_html: str = "",
) -> str:
    """Render semantic homepage HTML (hero + features + optional body) with a clear ``<h1>``."""
    parts: list[str] = []
    hero = (docs_home or {}).get("hero") or {}
    features = (docs_home or {}).get("features") or []

    heading_title = hero.get("name") or site_title
    heading_sub = hero.get("text") or ""
    tagline = hero.get("tagline") or site_desc

    parts.append("<header>")
    if heading_sub and heading_sub.casefold() != heading_title.casefold():
        parts.append(f"<h1>{html.escape(heading_title)} — {html.escape(heading_sub)}</h1>")
    else:
        parts.append(f"<h1>{html.escape(heading_title)}</h1>")
    if tagline:
        parts.append(f"<p>{html.escape(tagline)}</p>")

    actions = hero.get("actions") or []
    action_links: list[str] = []
    for action in actions:
        url = _resolve_doc_href(action.get("link", ""), docs_base, page_url)
        text = action.get("text", "").strip()
        if url and text and _safe_href(url):
            action_links.append(
                f'<li><a href="{html.escape(url, quote=True)}">{html.escape(text)}</a></li>'
            )
    if action_links:
        parts.append(f'<ul>{"".join(action_links)}</ul>')
    parts.append("</header>")

    if features:
        feat_items: list[str] = []
        for feat in features:
            ftitle = feat.get("title", "").strip()
            fdetails = feat.get("details", "").strip()
            if not ftitle:
                continue
            item = f"<h2>{html.escape(ftitle)}</h2>"
            if fdetails:
                item += f"<p>{html.escape(fdetails)}</p>"
            flink = _resolve_doc_href(feat.get("link", ""), docs_base, page_url)
            if flink and _safe_href(flink):
                flabel = feat.get("linkText") or ftitle
                item += f'<p><a href="{html.escape(flink, quote=True)}">{html.escape(flabel)}</a></p>'
            feat_items.append(f"<section>{item}</section>")
        if feat_items:
            parts.append("\n".join(feat_items))

    if body_html:
        # Avoid duplicate <h1> when docs/index.md also starts with `# SiteTitle`.
        cleaned = re.sub(r"<h1>(.*?)</h1>", r"<h2>\1</h2>", body_html, count=1)
        parts.append(cleaned)

    return "\n".join(parts)


def wrap_ssr_root(main_html: str, nav_html: str) -> str:
    """Wrap semantic SSR ``<main>`` and ``<nav>`` inside ``<div id="root">`` markers."""
    inner = ""
    if main_html:
        inner += f"<main><article>{main_html}</article></main>"
    if nav_html:
        inner += nav_html
    if not inner:
        return ""
    return (
        f'{SSR_START}<div data-aiui-ssr="true" '
        'style="max-width:48rem;margin:0 auto;padding:2rem 1.5rem;line-height:1.6">'
        f"{inner}</div>{SSR_END}"
    )


def not_found_html(site_title: str, home_url: str, llms_url: str, sitemap_url: str) -> str:
    """Semantic 404 body for ``404.html`` so non-JS clients see a helpful error page."""
    home = html.escape(home_url, quote=True)
    llms = html.escape(llms_url, quote=True)
    sitemap = html.escape(sitemap_url, quote=True)
    title = html.escape(site_title)
    body = (
        f"<h1>Page not found</h1>"
        f"<p>The requested page on {title} does not exist or has moved.</p>"
        f"<ul>"
        f'<li><a href="{home}">Documentation home</a></li>'
        f'<li><a href="{llms}">LLM index (llms.txt)</a></li>'
        f'<li><a href="{sitemap}">XML sitemap</a></li>'
        f"</ul>"
    )
    return wrap_ssr_root(body, "")


def not_found_markdown(site_title: str, home_url: str, llms_url: str, sitemap_url: str) -> str:
    """Agent-friendly Markdown 404 body served on ``Accept: text/markdown`` for missing routes."""
    return (
        f"# 404 — Page Not Found\n\n"
        f"The requested page on **{site_title}** does not exist or has moved.\n\n"
        f"## Where to look instead\n\n"
        f"- [Documentation home]({home_url})\n"
        f"- [Machine-readable index (`llms.txt`)]({llms_url})\n"
        f"- [XML Sitemap]({sitemap_url})\n"
    )
