"""Agent Skills Discovery index (``/.well-known/agent-skills/index.json`` and ``SKILL.md``).

Publishes an Agent Skills Discovery v0.2.0 manifest alongside a concise ``SKILL.md``
for every public, indexable docs site built by ``aiui build``. When ``content.docs.auth``
is enabled, only explicitly public pages are included (R8); if none are public, no
skill files are emitted.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from praisonaiui.compiler import access as docs_access

if TYPE_CHECKING:
    from praisonaiui.compiler.compiler import Compiler

SCHEMA_URL = "https://schemas.agentskills.io/discovery/0.2.0/schema.json"
SKILLS_DIR = ".well-known/agent-skills"
INDEX_PATH = f"{SKILLS_DIR}/index.json"


def _skill_slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:64] or "docs"


def _skill_markdown(c: Compiler, slug: str, pages: list[dict], *, has_auth: bool) -> str:
    title = c.config.site.title
    desc = c.config.site.description or f"Documentation for {title}."
    home_url = c._page_url("/")
    llms_url = c._absolute_url("/llms.txt")
    llms_full_url = c._absolute_url("/llms-full.txt")
    sitemap_url = c._absolute_url("/sitemap.xml")

    fm_desc = (
        f"Read and navigate {title} documentation in clean Markdown. "
        f"Use when answering questions about {title} configuration, guides, or APIs."
    ).replace("\n", " ")

    lines = [
        "---",
        f"name: {slug}",
        f"description: {json.dumps(fm_desc, ensure_ascii=False)}",
        "---",
        "",
        f"# {title} Documentation Skill",
        "",
        f"> {desc}",
        "",
        "## When to use this skill",
        "",
        f"Use this skill whenever a user asks how to install, configure, integrate, or troubleshoot **{title}**.",
        "Prefer fetching the machine-readable Markdown endpoints listed below instead of scraping HTML.",
        "",
        "## Machine-readable endpoints",
        "",
        f"- **Site home**: {home_url}",
        f"- **Index (`llms.txt`)**: {llms_url} — structured table of contents linking every page's `.md` source",
        f"- **Complete corpus (`llms-full.txt`)**: {llms_full_url} — all public documentation pages concatenated",
        f"- **XML Sitemap**: {sitemap_url}",
        "- **Markdown per page**: append `.md` to any documentation route, or send `Accept: text/markdown`",
    ]
    if not has_auth and (c._spec_files or c._has_docs_api):
        lines.append(f"- **API catalog (RFC 9727)**: {c._absolute_url('/.well-known/api-catalog')}")
        lines.append(f"- **OpenAPI specification**: {c._absolute_url('/openapi.json')}")
        for spec_title, spec_file in c._spec_files:
            lines.append(f"- **OpenAPI ({spec_title})**: {c._absolute_url('/' + spec_file)}")

    top_pages = [p for p in pages if not p.get("noindex")][:12]
    if top_pages:
        lines += ["", "## Key entry pages", ""]
        for page in top_pages:
            entry = f"- [{page['title']}]({c._md_url(page['path'])})"
            if page.get("description"):
                entry += f": {page['description']}"
            lines.append(entry)

    return "\n".join(lines) + "\n"


def write_agent_skills(c: Compiler, output_dir: Path, nav: dict) -> list[str]:
    """Write ``/.well-known/agent-skills/index.json`` and ``SKILL.md`` for public docs builds."""
    skills_root = output_dir / SKILLS_DIR
    shutil.rmtree(skills_root, ignore_errors=True)
    if c._site_noindex():
        return []
    rules = docs_access.page_rules(c)
    pages = [
        p
        for p in c._collect_nav_pages(nav)
        if not p.get("noindex") and docs_access.is_public(rules, p["path"])
    ]
    if not pages:
        return []

    slug = _skill_slug(c.config.site.title)
    skill_rel = f"{SKILLS_DIR}/{slug}/SKILL.md"
    skill_path = output_dir / skill_rel
    skill_path.parent.mkdir(parents=True, exist_ok=True)

    skill_text = _skill_markdown(c, slug, pages, has_auth=rules is not None)
    skill_bytes = skill_text.encode("utf-8")
    skill_path.write_bytes(skill_bytes)
    digest = "sha256:" + hashlib.sha256(skill_bytes).hexdigest()

    index_payload = {
        "$schema": SCHEMA_URL,
        "skills": [
            {
                "name": slug,
                "type": "skill-md",
                "description": (
                    f"Use when reading or searching {c.config.site.title} documentation, "
                    "guides, and API references."
                ),
                "url": c._absolute_url("/" + skill_rel),
                "digest": digest,
            }
        ],
    }
    index_file = output_dir / INDEX_PATH
    index_file.parent.mkdir(parents=True, exist_ok=True)
    index_file.write_text(
        json.dumps(index_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return [skill_rel, INDEX_PATH]
