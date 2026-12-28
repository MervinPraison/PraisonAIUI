"""Docs folder scanner - discovers markdown files and extracts metadata."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

#: The docs folder's ``snippets/``: text pages include (compiler/snippets.py), never a page
#: itself. Always the first exclude pattern, so ``!snippets`` in content.docs.exclude re-includes it.
SNIPPETS_EXCLUDE = "/snippets"


@dataclass
class DocPage:
    """Represents a discovered documentation page."""

    path: Path
    slug: str
    title: str
    order: int = 0
    description: str = ""
    noindex: bool = False
    hidden: bool = False  # frontmatter `hidden: true`: routable, but not in the sidebar
    searchable: bool = True  # frontmatter `searchable: false`: left out of the site's own search
    frontmatter: dict = field(default_factory=dict)


#: Inline component / HTML tags and comments, left out of a fallback description.
_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_COMMENT = re.compile(r"<!--.*?-->")


class DocsScanner:
    """Scans a docs directory and discovers pages."""

    def __init__(
        self,
        docs_dir: Path,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        index_files: list[str] | None = None,
        sort: str = "filesystem",
        read: Callable[[Path], str] | None = None,
    ):
        self.docs_dir = docs_dir
        self.include = include or ["**/*.md", "**/*.mdx"]
        self.exclude = [SNIPPETS_EXCLUDE, *(exclude or [])]
        self.index_files = index_files or ["index.md", "README.md"]
        self.sort = sort  # content.docs.nav.sort: filesystem | alpha | date
        self.read = read  # the page text, e.g. with snippets expanded (Compiler._page_text)

    def scan(self) -> list[DocPage]:
        """
        Scan the docs directory and return discovered pages.

        Returns:
            List of DocPage objects
        """
        pages: list[DocPage] = []

        if not self.docs_dir.exists():
            return pages

        # Find all matching files
        for pattern in self.include:
            for file_path in self.docs_dir.glob(pattern):
                if file_path.is_file() and not self._is_excluded(file_path):
                    page = self._parse_page(file_path)
                    pages.append(page)

        # Inside a folder: frontmatter `order` first, then nav.sort (file name,
        # title, or frontmatter `date` newest first; undated pages last).
        if self.sort == "alpha":
            pages.sort(key=lambda p: (p.path.parent, p.order, str(p.title).lower(), p.path.name))
        elif self.sort == "date":
            pages.sort(key=lambda p: p.path.name)
            pages.sort(key=lambda p: str(p.frontmatter.get("date") or ""), reverse=True)
            pages.sort(key=lambda p: (p.path.parent, p.order))
        else:
            pages.sort(key=lambda p: (p.path.parent, p.order, p.path.name))

        return pages

    def _is_excluded(self, path: Path) -> bool:
        """Whether an exclude pattern (or ``.aiuiignore`` line) covers the path (publish.is_excluded)."""
        from praisonaiui.compiler.publish import is_excluded

        return is_excluded(path.relative_to(self.docs_dir).as_posix(), self.exclude)

    def _parse_page(self, file_path: Path) -> DocPage:
        """Parse a markdown file and extract metadata."""
        content = self.read(file_path) if self.read else file_path.read_text(encoding="utf-8")

        # Extract frontmatter
        frontmatter = self._extract_frontmatter(content)

        # Determine slug
        slug = self._path_to_slug(file_path)

        # Determine title (from frontmatter or first heading)
        title = frontmatter.get("title") or self._extract_title(content) or slug
        description = str(frontmatter.get("description", "") or "").strip()
        if not description:
            description = self._extract_description(content)
        noindex = bool(frontmatter.get("noindex", False))

        # Extract order from frontmatter or filename
        order = frontmatter.get("order", 0)
        if isinstance(order, bool) or not isinstance(order, (int, float)):
            order = 0  # `order: "3"` would break sorting; aiui validate reports it (7001)
        if order == 0:
            # Try to extract number prefix from filename (e.g., "01-intro.md")
            match = re.match(r"^(\d+)", file_path.stem)
            if match:
                order = int(match.group(1))

        return DocPage(
            path=file_path,
            slug=slug,
            title=title,
            order=order,
            description=description,
            noindex=noindex,
            hidden=frontmatter.get("hidden") is True,
            searchable=frontmatter.get("searchable") is not False,
            frontmatter=frontmatter,
        )

    def _extract_description(self, content: str) -> str:
        """First paragraph after frontmatter — used for meta description when omitted."""
        if content.startswith("---"):
            end_idx = content.find("---", 3)
            if end_idx != -1:
                content = content[end_idx + 3 :]

        def _clean(raw: str) -> str:
            text = _TAG.sub(" ", _COMMENT.sub(" ", raw))
            text = re.sub(r"!\[([^\]]*)\]\([^)]+\)", r"\1", text)
            text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
            text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
            text = re.sub(r"\*([^*]+)\*", r"\1", text)
            text = re.sub(r"`([^`]+)`", r"\1", text)
            return re.sub(r"\s+", " ", text).strip()

        def _trim(text: str) -> str:
            if len(text) <= 160:
                return text
            # Prefer a complete sentence boundary >= 50 chars before falling back to word boundary.
            window = text[:160]
            sent_end = max(window.rfind(". "), window.rfind("! "), window.rfind("? "))
            if sent_end >= 50:
                return window[: sent_end + 1].strip()
            cut = text[:159]
            if " " in cut:
                cut = cut.rsplit(" ", 1)[0]
            # Drop unclosed parenthetical tails and trailing dangling articles/conjunctions.
            if cut.count("(") > cut.count(")"):
                cut = cut.rsplit("(", 1)[0].rstrip()
            dangling = {"a", "an", "and", "as", "by", "for", "from", "in", "of", "on", "or", "that", "the", "to", "which", "with"}
            words = cut.rstrip(" ,;:-(").split()
            while len(words) > 4 and words[-1].lower().rstrip(" ,;:-") in dangling:
                words.pop()
            return (" ".join(words).rstrip(" ,;:-(") + "…") if words else cut.rstrip(" ,;:-(")

        def _is_block_line(s: str) -> bool:
            return (
                s.startswith(("#", "+", "|", ">", "!", "---", "import ", "export ", "{"))
                or bool(re.match(r"^[-*]\s+", s))
                or bool(re.match(r"^\d+[.)]\s+", s))
            )

        in_code = in_tag = False
        para: list[str] = []

        def _flush_para() -> str | None:
            if not para:
                return None
            cleaned = _clean(" ".join(para))
            para.clear()
            return _trim(cleaned) if len(cleaned) >= 20 else None

        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith(("```", "~~~")):
                if result := _flush_para():
                    return result
                in_code = not in_code
                continue
            if in_code:
                continue
            if not stripped:
                if result := _flush_para():
                    return result
                continue
            # A component or HTML tag over several lines (<img\n  src=...\n/>): skip its attributes.
            if in_tag:
                in_tag = ">" not in stripped
                continue
            if stripped.startswith("<") and ">" not in stripped:
                if result := _flush_para():
                    return result
                in_tag = True
                continue
            if _is_block_line(stripped):
                if result := _flush_para():
                    return result
                continue
            if stripped.startswith("<") and stripped.endswith(">") and not _clean(stripped):
                if result := _flush_para():
                    return result
                continue
            para.append(stripped)

        return _flush_para() or ""

    def _path_to_slug(self, file_path: Path) -> str:
        """Convert a file path to a URL slug."""
        rel_path = file_path.relative_to(self.docs_dir)

        # Remove extension
        slug_parts = list(rel_path.parts)
        if slug_parts:
            slug_parts[-1] = rel_path.stem

        # Index files (content.docs.indexFiles) name their folder
        if slug_parts and slug_parts[-1].lower() in self.index_stems():
            slug_parts = slug_parts[:-1]

        # Join and normalize
        slug = "/".join(slug_parts)

        # Remove a number prefix from each path segment ("01-intro" -> "intro").
        # Digits inside a name stay: "ui-reset-2026-11" keeps its slug.
        slug = re.sub(r"(^|/)\d+-", r"\1", slug).strip("/")

        return slug or "index"

    def index_stems(self) -> set[str]:
        """``index_files`` without extensions, lowercased (``{"index", "readme"}``)."""
        return {Path(name).stem.lower() for name in self.index_files}

    def _extract_frontmatter(self, content: str) -> dict:
        """Extract YAML frontmatter from content."""
        if not content.startswith("---"):
            return {}

        try:
            # Find closing ---
            end_idx = content.find("---", 3)
            if end_idx == -1:
                return {}

            frontmatter_str = content[3:end_idx].strip()

            # Lazy import yaml
            import yaml

            data = yaml.safe_load(frontmatter_str)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _extract_title(self, content: str) -> str | None:
        """Extract title from first heading in content."""
        # Skip frontmatter
        if content.startswith("---"):
            end_idx = content.find("---", 3)
            if end_idx != -1:
                content = content[end_idx + 3 :]

        # Find first heading
        match = re.search(r"^#\s+(.+)$", content.strip(), re.MULTILINE)
        if match:
            return match.group(1).strip()

        return None
