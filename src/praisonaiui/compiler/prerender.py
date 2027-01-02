"""No-JS semantic HTML prerendering for ``aiui build`` pages.

Produces clean, strictly HTML-escaped semantic HTML (``<header>``,
``<main><article>…</article></main>``, ``<nav>``, ``<footer>``) placed directly
inside ``<div id="root">`` between ``<!--aiui-ssr-start-->`` and
``<!--aiui-ssr-end-->`` markers so crawlers, AI agents, and browsers without
JavaScript read real page headings, prose, code, tables, lists, and links.

In JS-enabled browsers, the synchronous ``<head>`` bootstrap adds
``html.aiui-js`` which hides ``[data-aiui-ssr]`` before first paint (zero
FOUC/CLS); React replaces ``#root`` via ``createRoot(rootEl).render(...)``.
If JS fails to boot, ``main.tsx`` removes ``aiui-js`` so the semantic fallback
remains readable. Under bearer/token auth, ``http_guard.strip_page_content``
removes the marked SSR block so private docs never leak (R8).
"""

from __future__ import annotations

import html
import posixpath
import re
from typing import Any, Callable

from praisonaiui.compiler.publish import with_slash

SSR_START = "<!--aiui-ssr-start-->"
SSR_END = "<!--aiui-ssr-end-->"

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
_UL_RE = re.compile(r"^[-*+]\s+(.+)$")
_OL_RE = re.compile(r"^\d+[.)]\s+(.+)$")
_HR_RE = re.compile(r"^(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{1,}:?(?:\s*\|\s*:?-{1,}:?)*\s*\|?$")
_INLINE_CODE_RE = re.compile(r"(`+)([^\n]+?)\1")
_IMAGE_RE = re.compile(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)')
_LINK_RE = re.compile(
    r'\[([^\]]+)\]\(([^()\s]+(?:\([^()\s]*\)[^()\s]*)*|\([^()\s]*\)[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)(?:\s+"[^"]*")?\)'
)
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_SAFE_HREF_RE = re.compile(r"^(?:/(?!/)[^\s\"'<>]*|https?://[^\s\"'<>]+)$", re.I)


def _safe_href(href: str) -> str | None:
    """Return ``href`` if it is a safe root-relative or http(s) URL, else None (R9)."""
    cleaned = href.strip()
    if not cleaned or not _SAFE_HREF_RE.match(cleaned):
        return None
    return cleaned


def _html_link_href(
    href: str,
    *,
    site_url: str = "",
    docs_base: str = "/docs",
    trailing_slash: bool = False,
) -> str:
    """Turn same-site ``<docs_base>/...md`` agent-markdown links back into HTML page URLs."""
    base = docs_base.rstrip("/") or "/docs"
    site = site_url.rstrip("/")

    # Only rewrite root-relative paths or URLs matching this site's own origin/prefix.
    if href.startswith(("http://", "https://")):
        if not site or not (href == site or href.startswith(site + "/")):
            return href
        prefix = site
        rel = href[len(site) :]
    elif href.startswith("/"):
        prefix = ""
        rel = href
    else:
        return href

    cut = min((i for i in (rel.find("?"), rel.find("#")) if i >= 0), default=len(rel))
    path, tail = rel[:cut], rel[cut:]
    if not (path.endswith(".md") and (path.startswith(base + "/") or path == "/index.md")):
        return href
    if path in (f"{base}/index.md", "/index.md"):
        new_path = "/"
    else:
        new_path = path[:-3]
    out = f"{prefix}{new_path}{tail}"
    return with_slash(out) if trailing_slash else out


def _format_emphasis(text: str) -> str:
    escaped = html.escape(text, quote=True)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)
    return escaped


def inline_md_to_html(
    text: str,
    *,
    site_url: str = "",
    docs_base: str = "/docs",
    trailing_slash: bool = False,
) -> str:
    """Convert inline Markdown (code spans, links, bold, italic) to escaped HTML (R9)."""
    codes: list[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        inner = m.group(2)
        if len(inner) >= 2 and inner.startswith(" ") and inner.endswith(" ") and inner.strip():
            inner = inner[1:-1]
        codes.append(f"<code>{html.escape(inner, quote=True)}</code>")
        return f"\x00CODE{len(codes) - 1}\x00"

    work = _INLINE_CODE_RE.sub(_stash_code, text)
    work = _IMAGE_RE.sub(lambda m: m.group(1), work)

    links: list[str] = []

    def _stash_link(m: re.Match[str]) -> str:
        label_html = _format_emphasis(m.group(1))
        href = _safe_href(m.group(2))
        if href:
            rewritten = _html_link_href(
                href, site_url=site_url, docs_base=docs_base, trailing_slash=trailing_slash
            )
            safe_url = html.escape(rewritten, quote=True)
            links.append(f'<a href="{safe_url}">{label_html}</a>')
        else:
            links.append(label_html)
        return f"\x00LINK{len(links) - 1}\x00"

    work = _LINK_RE.sub(_stash_link, work)
    escaped = _format_emphasis(work)

    for idx, anchor in enumerate(links):
        escaped = escaped.replace(f"\x00LINK{idx}\x00", anchor)
    for idx, snippet in enumerate(codes):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", snippet)
    return escaped


def _split_table_row(line: str) -> list[str]:
    """Split a GFM pipe table row without splitting inside inline code or escaped pipes."""
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|") and not stripped.endswith(r"\|"):
        stripped = stripped[:-1]
    cells: list[str] = []
    buf: list[str] = []
    in_code = False
    i = 0
    n = len(stripped)
    while i < n:
        ch = stripped[i]
        if ch == "\\" and i + 1 < n and stripped[i + 1] == "|":
            buf.append("|")
            i += 2
            continue
        if ch == "`":
            in_code = not in_code
            buf.append(ch)
        elif ch == "|" and not in_code:
            cells.append("".join(buf).strip())
            buf.clear()
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf).strip())
    return cells


def markdown_to_semantic_html(
    md: str,
    *,
    site_url: str = "",
    docs_base: str = "/docs",
    trailing_slash: bool = False,
) -> str:
    """Convert Markdown (ideally agent-cleaned Markdown) to strictly escaped semantic HTML."""
    lines = md.splitlines()
    out: list[str] = []
    i = 0

    if lines and lines[0].strip() == "---":
        for end_idx in range(1, len(lines)):
            if lines[end_idx].strip() in ("---", "..."):
                i = end_idx + 1
                break

    list_tag: str | None = None
    in_blockquote = False
    para_lines: list[str] = []
    seen_h1 = False

    def inline(t: str) -> str:
        return inline_md_to_html(
            t, site_url=site_url, docs_base=docs_base, trailing_slash=trailing_slash
        )

    def flush_para() -> None:
        if para_lines:
            out.append(f"<p>{inline(' '.join(para_lines))}</p>")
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

        # Fenced code block (3+ backticks or tildes; closing fence must match char and >= length)
        fm = _FENCE_OPEN_RE.match(stripped)
        if fm:
            flush_para()
            close_list()
            close_quote()
            fence_seq = fm.group(1)
            fence_char, fence_len = fence_seq[0], len(fence_seq)
            info = fm.group(2).strip()
            lang = re.sub(r"[^a-zA-Z0-9_+-]", "", info.split()[0]) if info else ""
            close_re = re.compile(rf"^{re.escape(fence_char)}{{{fence_len},}}\s*$")
            code_lines: list[str] = []
            i += 1
            while i < n and not close_re.match(lines[i].strip()):
                code_lines.append(lines[i])
                i += 1
            i += 1
            if lang.lower() in ("diagram", "visual", "praisonai-visual"):
                fig = _render_visual_diagram_html("\n".join(code_lines))
                if fig:
                    out.append(fig)
                    continue
            code_text = html.escape("\n".join(code_lines), quote=False)
            cls = f' class="language-{lang}"' if lang else ""
            out.append(f"<pre><code{cls}>{code_text}</code></pre>")
            continue

        if not stripped:
            flush_para()
            # Keep an open <ol> alive across blank lines when followed by indented continuation or next item.
            if list_tag == "ol":
                j = i + 1
                while j < n and not lines[j].strip():
                    j += 1
                if j >= n or not (_OL_RE.match(lines[j].strip()) or lines[j].startswith(("   ", "\t"))):
                    close_list()
            else:
                close_list()
            close_quote()
            i += 1
            continue

        # Heading (enforce single <h1> per document; support {#custom-id})
        hm = _HEADING_RE.match(stripped)
        if hm:
            flush_para()
            close_list()
            close_quote()
            level = len(hm.group(1))
            if level == 1:
                if seen_h1:
                    level = 2
                else:
                    seen_h1 = True
            from praisonaiui.compiler.agent_markdown import heading_id

            htext, hid = heading_id(hm.group(2))
            id_attr = f' id="{html.escape(hid, quote=True)}"' if hid else ""
            out.append(f"<h{level}{id_attr}>{inline(htext)}</h{level}>")
            i += 1
            continue

        if _HR_RE.match(stripped):
            flush_para()
            close_list()
            close_quote()
            out.append("<hr />")
            i += 1
            continue

        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()):
            flush_para()
            close_list()
            close_quote()
            headers = _split_table_row(stripped)
            col_count = len(headers)
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                row = _split_table_row(lines[i])
                if len(row) < col_count:
                    row.extend([""] * (col_count - len(row)))
                rows.append(row[:col_count])
                i += 1
            th = "".join(f"<th>{inline(c)}</th>" for c in headers)
            body_rows = [
                f"<tr>{''.join(f'<td>{inline(c)}</td>' for c in row)}</tr>" for row in rows
            ]
            tbody = f"<tbody>{''.join(body_rows)}</tbody>" if body_rows else ""
            out.append(f"<table><thead><tr>{th}</tr></thead>{tbody}</table>")
            continue

        if stripped.startswith(">"):
            flush_para()
            close_list()
            if not in_blockquote:
                out.append("<blockquote>")
                in_blockquote = True
            qtext = stripped[1:].lstrip()
            if qtext:
                out.append(f"<p>{inline(qtext)}</p>")
            i += 1
            continue
        close_quote()

        ulm = _UL_RE.match(stripped)
        if ulm:
            flush_para()
            if list_tag != "ul":
                close_list()
                out.append("<ul>")
                list_tag = "ul"
            out.append(f"<li>{inline(ulm.group(1))}</li>")
            i += 1
            continue

        olm = _OL_RE.match(stripped)
        if olm:
            flush_para()
            if list_tag != "ol":
                close_list()
                out.append("<ol>")
                list_tag = "ol"
            out.append(f"<li>{inline(olm.group(1))}</li>")
            i += 1
            continue

        # Indented continuation line inside an <ol> step body (from <Steps>): append inside previous <li>.
        if list_tag == "ol" and raw.startswith(("   ", "\t")) and out and out[-1].endswith("</li>"):
            out[-1] = out[-1][:-5] + f" {inline(stripped)}</li>"
            i += 1
            continue

        close_list()
        para_lines.append(stripped)
        i += 1

    flush_para()
    close_list()
    close_quote()
    return "\n".join(_dedup_leading_blockquote(out))


_TAG_RE = re.compile(r"<[^>]+>")


def _plain_html_text(fragment: str) -> str:
    return " ".join(html.unescape(_TAG_RE.sub("", fragment)).split()).casefold()


def _dedup_leading_blockquote(nodes: list[str]) -> list[str]:
    """Drop an opening ``<blockquote><p>X</p></blockquote>`` duplicated by the next ``<p>``."""
    idx = 1 if nodes and re.match(r"<h1[\s>]", nodes[0]) else 0
    if (
        len(nodes) >= idx + 4
        and nodes[idx] == "<blockquote>"
        and nodes[idx + 1].startswith("<p>")
        and nodes[idx + 2] == "</blockquote>"
        and nodes[idx + 3].startswith("<p>")
    ):
        q = _plain_html_text(nodes[idx + 1]).rstrip(".\u2026 ")
        p = _plain_html_text(nodes[idx + 3])
        if q and p.startswith(q):
            return nodes[:idx] + nodes[idx + 3 :]
    return nodes


def _diagram_items_html(items: object, _depth: int = 0) -> str:
    if not isinstance(items, list) or _depth > 16:
        return ""
    lis: list[str] = []
    for entry in items:
        if isinstance(entry, str) and entry.strip():
            lis.append(f"<li>{html.escape(entry.strip())}</li>")
        elif isinstance(entry, dict):
            label = str(entry.get("title") or entry.get("label") or entry.get("name") or "").strip()
            detail = str(entry.get("description") or entry.get("subtitle") or entry.get("detail") or "").strip()
            href = str(entry.get("href") or entry.get("url") or "").strip()
            parts: list[str] = []
            if label:
                esc_label = html.escape(label)
                if href and _safe_href(href):
                    parts.append(f'<strong><a href="{html.escape(href, quote=True)}">{esc_label}</a></strong>')
                else:
                    parts.append(f"<strong>{esc_label}</strong>")
            if detail:
                parts.append(html.escape(detail))
            nested = ""
            for child_key in ("children", "items", "nodes", "steps"):
                if entry.get(child_key):
                    nested += _diagram_items_html(entry[child_key], _depth + 1)
            if parts or nested:
                lis.append(f"<li>{' — '.join(parts)}{nested}</li>")
    return f"<ul>{''.join(lis)}</ul>" if lis else ""


def _render_visual_diagram_html(yaml_text: str) -> str | None:
    """Render a ``diagram`` / ``visual`` YAML fence as semantic HTML for SSR crawlers."""
    import yaml

    try:
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        # Tolerate unquoted '?' inside YAML flow mappings (e.g. {title: Who publishes this?})
        fixed = re.sub(
            r'([{\s,][A-Za-z0-9_-]+:\s*)([^"\',{}\r\n]*\?[^"\',{}\r\n]*)',
            lambda m: f'{m.group(1)}"{m.group(2).strip()}"',
            yaml_text,
        )
        try:
            data = yaml.safe_load(fixed)
        except yaml.YAMLError:
            return None
    if not isinstance(data, dict):
        return None

    caption = str(data.get("title") or data.get("label") or data.get("eyebrow") or "").strip()
    body_parts: list[str] = []
    if isinstance(data.get("root"), dict):
        body_parts.append(_diagram_items_html([data["root"]]))
    for key in ("nodes", "steps", "items", "columns", "lanes", "layers", "groups", "cards", "stages", "branches"):
        if data.get(key):
            rendered = _diagram_items_html(data[key])
            if rendered:
                body_parts.append(rendered)
    if not caption and not body_parts:
        return None
    cap_html = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
    return f'<figure class="aiui-ssr-diagram">{cap_html}{"".join(body_parts)}</figure>'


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
    """Render semantic homepage HTML (hero + features + optional body) with one clear ``<h1>``."""
    # Plain docs/index.md without `layout: home`: render body directly without duplicating title/description.
    if not docs_home and body_html.strip():
        cleaned = body_html.strip()
        if re.search(r"<h1[\s>]", cleaned):
            return cleaned
        lead = f"<h1>{html.escape(site_title)}</h1>"
        if site_desc:
            lead += f"\n<p>{html.escape(site_desc)}</p>"
        return f"{lead}\n{cleaned}"

    parts: list[str] = []
    hero = (docs_home or {}).get("hero") or {}
    features = (docs_home or {}).get("features") or []

    heading_title = hero.get("name") or site_title
    heading_sub = hero.get("text") or ""
    tagline = hero.get("tagline") or site_desc

    parts.append("<section>")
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
    parts.append("</section>")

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
        cleaned = body_html
        # Strip redundant leading <h1>{site_title}</h1> + <blockquote> description injected by agent_markdown.
        if docs_home:
            cleaned = re.sub(r"^\s*<h1\b[^>]*>.*?</h1>\s*(?:<blockquote>\s*<p>.*?</p>\s*</blockquote>\s*)?", "", cleaned, count=1, flags=re.S)
        # Demote any remaining <h1> to <h2> so the page has strictly one <h1>.
        cleaned = re.sub(r"<h1(\b[^>]*)>(.*?)</h1>", r"<h2\1>\2</h2>", cleaned, flags=re.S)
        if cleaned.strip():
            parts.append(cleaned.strip())

    return "\n".join(parts)


def render_ssr_header(
    navbar: Any,
    site_title: str,
    docs_base: str,
    page_url: Callable[[str], str],
) -> str:
    """Render semantic ``<header>`` links (home, docs, navbar primary/links) for non-JS clients."""
    links: list[str] = []
    home_href = _safe_href(page_url("/"))
    if home_href:
        links.append(f'<li><a href="{html.escape(home_href, quote=True)}">{html.escape(site_title)}</a></li>')
    docs_href = _safe_href(page_url(docs_base or "/docs"))
    if docs_href and docs_href != home_href:
        links.append(f'<li><a href="{html.escape(docs_href, quote=True)}">Documentation</a></li>')
    if navbar:
        primary = getattr(navbar, "primary", None)
        if primary and getattr(primary, "href", None):
            href = _safe_href(page_url(primary.href) if primary.href.startswith("/") else primary.href)
            label = getattr(primary, "label", None) or "Get Started"
            if href:
                links.append(f'<li><a href="{html.escape(href, quote=True)}">{html.escape(label)}</a></li>')
        for item in getattr(navbar, "links", None) or []:
            href = getattr(item, "href", None)
            label = getattr(item, "label", None)
            if href and label:
                resolved = _safe_href(page_url(href) if href.startswith("/") else href)
                if resolved:
                    links.append(f'<li><a href="{html.escape(resolved, quote=True)}">{html.escape(label)}</a></li>')
    if not links:
        return ""
    return f'<header><nav aria-label="Site"><ul>{"".join(links)}</ul></nav></header>'


def render_ssr_footer(footer: Any, page_url: Callable[[str], str]) -> str:
    """Render semantic ``<footer>`` links (About/Contact/Privacy, PyPI, GitHub, etc.) for non-JS clients."""
    if not footer:
        return ""
    sections: list[str] = []
    for col in getattr(footer, "links", None) or []:
        header = getattr(col, "header", None) or ""
        items: list[str] = []
        for entry in getattr(col, "items", None) or []:
            href = getattr(entry, "href", None)
            label = getattr(entry, "label", None)
            if href and label:
                resolved = _safe_href(page_url(href) if href.startswith("/") else href)
                if resolved:
                    items.append(f'<li><a href="{html.escape(resolved, quote=True)}">{html.escape(label)}</a></li>')
        if items:
            heading = f"<h2>{html.escape(header)}</h2>" if header else ""
            sections.append(f"<section>{heading}<ul>{''.join(items)}</ul></section>")
    socials = getattr(footer, "socials", None) or {}
    if isinstance(socials, dict):
        soc_items: list[str] = []
        for name, url in socials.items():
            if isinstance(url, str) and (safe := _safe_href(url)):
                soc_items.append(f'<li><a href="{html.escape(safe, quote=True)}">{html.escape(str(name))}</a></li>')
        if soc_items:
            sections.append(f"<section><ul>{''.join(soc_items)}</ul></section>")
    if not sections:
        return ""
    return f"<footer>{''.join(sections)}</footer>"


def wrap_ssr_root(
    main_html: str,
    nav_html: str,
    *,
    header_html: str = "",
    footer_html: str = "",
) -> str:
    """Wrap semantic SSR landmarks inside ``<div id="root">`` markers (no inline style)."""
    inner = '<a href="#main-content">Skip to main content</a>' if main_html else ""
    if header_html:
        inner += header_html
    if main_html:
        inner += f'<main id="main-content"><article>{main_html}</article></main>'
    if nav_html:
        inner += nav_html
    if footer_html:
        inner += footer_html
    if not inner:
        return ""
    return f'{SSR_START}<div data-aiui-ssr="true">{inner}</div>{SSR_END}'


def not_found_html(
    site_title: str,
    home_url: str,
    llms_url: str | None = None,
    sitemap_url: str | None = None,
) -> str:
    """Semantic 404 body for ``404.html`` so non-JS clients see a helpful error page."""
    home = html.escape(home_url, quote=True)
    title = html.escape(site_title)
    items = [f'<li><a href="{home}">Documentation home</a></li>']
    if llms_url:
        items.append(f'<li><a href="{html.escape(llms_url, quote=True)}">LLM index (llms.txt)</a></li>')
    if sitemap_url:
        items.append(f'<li><a href="{html.escape(sitemap_url, quote=True)}">XML sitemap</a></li>')
    body = (
        "<h1>Page not found</h1>"
        f"<p>The requested page on {title} does not exist or has moved.</p>"
        f"<ul>{''.join(items)}</ul>"
    )
    return wrap_ssr_root(body, "")


def not_found_markdown(
    site_title: str,
    home_url: str,
    llms_url: str | None = None,
    sitemap_url: str | None = None,
) -> str:
    """Agent-friendly Markdown 404 body served on ``Accept: text/markdown`` for missing routes."""
    lines = [
        "# 404 — Page Not Found",
        "",
        f"The requested page on **{site_title}** does not exist or has moved.",
        "",
        "## Where to look instead",
        "",
        f"- [Documentation home]({home_url})",
    ]
    if llms_url:
        lines.append(f"- [Machine-readable index (`llms.txt`)]({llms_url})")
    if sitemap_url:
        lines.append(f"- [XML Sitemap]({sitemap_url})")
    return "\n".join(lines) + "\n"
