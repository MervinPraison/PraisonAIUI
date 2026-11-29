"""Plugin scaffolding and ``@aiui/sdk`` TypeScript declaration export helpers.

Powers ``aiui plugins init`` and ``aiui plugins types``. Kept in its own
module so ``cli.py`` stays thin and the helpers are directly reusable from
Python scripts and tests.
"""

from __future__ import annotations

import json
import keyword
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from praisonaiui.plugin_registry import sanitize_plugin_name

_PLUGIN_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


@dataclass(frozen=True)
class PluginIdentity:
    """Validated names derived from a user-supplied plugin name."""

    slug: str
    dist_name: str
    package_name: str
    title: str


def bundled_sdk_types_path() -> Path:
    """Return the path to the bundled ``aiui-sdk.d.ts`` declaration file."""
    override = os.environ.get("AIUI_TEMPLATES_DIR", "").strip()
    if override:
        candidate = Path(override) / "aiui-sdk.d.ts"
        if candidate.is_file():
            return candidate
    pkg_path = Path(__file__).resolve().parent / "templates" / "frontend" / "aiui-sdk.d.ts"
    if pkg_path.is_file():
        return pkg_path
    raise FileNotFoundError(
        "Bundled aiui-sdk.d.ts not found in templates/frontend/. "
        "Reinstall aiui or run `npm run build && npm run sync` in src/frontend."
    )


def read_sdk_types() -> str:
    """Return the contents of the bundled ``@aiui/sdk`` TypeScript declarations."""
    return bundled_sdk_types_path().read_text(encoding="utf-8")


def export_sdk_types(dest: Path, *, force: bool = False) -> Path:
    """Write the bundled ``aiui-sdk.d.ts`` to ``dest`` (file or directory).

    If ``dest`` is an existing directory (or has no ``.ts`` suffix and ends with
    a path separator), writes ``dest / "aiui-sdk.d.ts"``. Refuses to overwrite
    a different existing file unless ``force=True``.
    """
    target = dest / "aiui-sdk.d.ts" if dest.is_dir() else dest
    content = read_sdk_types()
    if target.exists():
        if target.is_dir():
            raise IsADirectoryError(f"Target path is a directory: {target}")
        if not force and target.read_text(encoding="utf-8") != content:
            raise FileExistsError(
                f"{target} already exists with different contents (pass --force to overwrite)"
            )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


def validate_plugin_identity(raw: str, *, title: Optional[str] = None) -> PluginIdentity:
    """Validate a plugin name and derive its entry-point slug, dist, and package name."""
    cleaned = raw.strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(
            f"Invalid plugin name {raw!r}: must match [a-z0-9][a-z0-9_-]* without path separators"
        )
    slug = sanitize_plugin_name(cleaned)
    if not slug or slug != cleaned or not _PLUGIN_SLUG_RE.match(slug):
        raise ValueError(
            f"Invalid plugin name {raw!r}: use lowercase letters, digits, '-' or '_' "
            "(starting with a letter or digit)"
        )

    dist_name = slug if slug.startswith("aiui-") else f"aiui-{slug}"
    pkg_base = dist_name.replace("-", "_")
    if not pkg_base.isidentifier() or keyword.iskeyword(pkg_base):
        pkg_base = f"aiui_plugin_{slug.replace('-', '_')}"
    if not pkg_base.isidentifier() or keyword.iskeyword(pkg_base):
        raise ValueError(f"Cannot derive a valid Python package name from {raw!r}")

    resolved_title = (
        title.strip()
        if title and title.strip()
        else " ".join(part.capitalize() for part in re.split(r"[-_]+", slug) if part)
    )
    return PluginIdentity(
        slug=slug,
        dist_name=dist_name,
        package_name=pkg_base,
        title=resolved_title,
    )


def _render_pyproject(ident: PluginIdentity) -> str:
    return (
        "[build-system]\n"
        'requires = ["hatchling"]\n'
        'build-backend = "hatchling.build"\n\n'
        "[project]\n"
        f'name = "{ident.dist_name}"\n'
        'version = "0.1.0"\n'
        f'description = "{ident.title} plugin for PraisonAIUI"\n'
        'requires-python = ">=3.10"\n'
        'dependencies = ["aiui"]\n\n'
        "[project.optional-dependencies]\n"
        'dev = ["pytest>=8.0"]\n\n'
        '[project.entry-points."praisonaiui.plugins"]\n'
        f'{ident.slug} = "{ident.package_name}:plugin"\n\n'
        "[tool.hatch.build.targets.wheel]\n"
        f'packages = ["{ident.package_name}"]\n'
    )


def _render_plugin_init(ident: PluginIdentity) -> str:
    return f'''"""PraisonAIUI plugin: {ident.title}."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from praisonaiui import PageSpec


class Plugin:
    """First-class PraisonAIUI plugin implementing ``AiuiPlugin``."""

    name = "{ident.slug}"
    version = "0.1.0"
    sdk = 1

    def __init__(self) -> None:
        self._started = False

    def static_dir(self) -> Path:
        return Path(__file__).parent / "static"

    def pages(self) -> list[PageSpec]:
        return [
            PageSpec(
                id="{ident.slug}",
                title="{ident.title}",
                kind="react",
                module="index.js",
                group="Plugins",
                order=50,
                nav_icon="sparkles",
                description="{ident.title} workspace",
            )
        ]

    def routes(self) -> list[BaseRoute]:
        async def status(_request: Request) -> JSONResponse:
            return JSONResponse(
                {{
                    "plugin": self.name,
                    "version": self.version,
                    "started": self._started,
                    "blocks": [
                        {{
                            "type": "card",
                            "title": "{ident.title}",
                            "children": [
                                {{
                                    "type": "text",
                                    "content": (
                                        "Loaded live from /api/plugins/{ident.slug}/status "
                                        "and rendered with @aiui/sdk <BlockTree>."
                                    ),
                                }},
                                {{
                                    "type": "metric",
                                    "label": "Plugin Status",
                                    "value": "Ready",
                                }},
                            ],
                        }}
                    ],
                }}
            )

        return [Route("/status", status, methods=["GET"])]

    @asynccontextmanager
    async def lifespan(self, _app: Any) -> AsyncIterator[None]:
        self._started = True
        try:
            yield
        finally:
            self._started = False


plugin = Plugin()
'''


def _render_static_js(ident: PluginIdentity) -> str:
    return f"""// {ident.title} — browser ESM plugin module (no build step required).
// Imports share the shell's single React instance and @aiui/sdk via import maps.
// Type hints are provided by ../types/aiui-sdk.d.ts via jsconfig.json.
import {{ jsx, jsxs }} from 'react/jsx-runtime'
import {{ BlockTree, fetchJson, notify, useLiveData }} from '@aiui/sdk'

const STATUS_URL = '/api/plugins/{ident.slug}/status'

/** @param {{{{ page: import('@aiui/sdk').ShellPage }}}} props */
export default function PluginPage({{ page }}) {{
  const {{ data, loading, error, refresh }} = useLiveData(
    '{ident.slug}:status',
    (signal) => fetchJson(STATUS_URL, {{ signal }}),
  )

  const handleAction = async (req) => {{
    if (req.body?.action === 'refresh') {{
      await refresh()
      notify({{ title: '{ident.title}', description: 'Refreshed live plugin status.' }})
    }}
  }}

  const blocks = error
    ? [{{ type: 'alert', variant: 'error', title: 'Load failed', content: error.message }}]
    : loading && !data
      ? [{{ type: 'skeleton', lines: 3 }}]
      : [
          ...(data?.blocks ?? []),
          {{
            type: 'button_group',
            buttons: [{{ label: 'Refresh status', action: {{ action: 'refresh' }} }}],
          }},
        ]

  return jsxs('div', {{
    style: {{ display: 'flex', flexDirection: 'column', gap: '16px', maxWidth: '820px' }},
    children: [
      jsx('h1', {{
        style: {{ margin: 0, fontSize: '20px', fontWeight: 600, color: 'var(--foreground)' }},
        children: page.title,
      }}),
      jsx(BlockTree, {{ node: blocks, page, onAction: handleAction }}),
    ],
  }})
}}
"""


def _render_jsconfig() -> str:
    return (
        json.dumps(
            {
                "compilerOptions": {
                    "checkJs": True,
                    "target": "ES2022",
                    "module": "ESNext",
                    "moduleResolution": "Bundler",
                },
                "include": ["types/**/*.d.ts", "**/static/**/*.js"],
            },
            indent=2,
        )
        + "\n"
    )


def _render_test(ident: PluginIdentity) -> str:
    return f'''"""Contract tests for the {ident.dist_name} PraisonAIUI plugin."""

from __future__ import annotations

from starlette.testclient import TestClient

import praisonaiui as aiui
from {ident.package_name} import Plugin


def test_{ident.package_name}_mounts_under_strict_csp():
    plugin = Plugin()
    app = aiui.create_shell_app(plugins=[plugin], csp="strict")
    with TestClient(app) as client:
        # 1. Shell manifest lists the plugin and its React page.
        manifest = client.get("/api/shell/manifest").json()
        assert any(p["id"] == "{ident.slug}" for p in manifest["pages"])
        assert any(p["name"] == "{ident.slug}" and p["status"] == "ok" for p in manifest["plugins"])

        # 2. Plugin page serves shell HTML with a strict hash-based CSP.
        page_resp = client.get("/{ident.slug}")
        assert page_resp.status_code == 200
        csp = page_resp.headers["content-security-policy"]
        assert "'sha256-" in csp
        assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]

        # 3. Plugin backend API and ESM asset are live, and lifespan ran.
        api_resp = client.get("/api/plugins/{ident.slug}/status")
        assert api_resp.status_code == 200
        assert api_resp.json()["started"] is True

        js_resp = client.get("/_plugins/{ident.slug}/index.js")
        assert js_resp.status_code == 200
        assert "@aiui/sdk" in js_resp.text

        # 4. Unmounted agent routes return 404 in shell-only mode.
        assert client.get("/sessions").status_code == 404
'''


def _render_readme(ident: PluginIdentity) -> str:
    return (
        f"# {ident.title} (`{ident.dist_name}`)\n\n"
        "A standalone PraisonAIUI plugin package.\n\n"
        "## Quick Start\n\n"
        "```bash\n"
        'pip install -e ".[dev]"\n'
        "aiui plugins doctor\n"
        "pytest\n"
        "```\n\n"
        "## Refresh `@aiui/sdk` Types\n\n"
        "```bash\n"
        "aiui plugins types --out types/aiui-sdk.d.ts --force\n"
        "```\n"
    )


def scaffold_plugin(
    name: str,
    directory: Optional[Path] = None,
    *,
    title: Optional[str] = None,
    force: bool = False,
) -> tuple[Path, list[Path]]:
    """Create a complete, typed, tested PraisonAIUI plugin package on disk.

    Returns ``(root_dir, created_files)``.
    """
    ident = validate_plugin_identity(name, title=title)
    root = (directory / ident.dist_name) if directory is not None else (Path.cwd() / ident.dist_name)

    if root.exists() and any(root.iterdir()) and not force:
        raise FileExistsError(
            f"Target directory {root} already exists and is not empty (pass --force to overwrite)"
        )

    files: dict[Path, str] = {
        root / "pyproject.toml": _render_pyproject(ident),
        root / ident.package_name / "__init__.py": _render_plugin_init(ident),
        root / ident.package_name / "static" / "index.js": _render_static_js(ident),
        root / "types" / "aiui-sdk.d.ts": read_sdk_types(),
        root / "jsconfig.json": _render_jsconfig(),
        root / "tests" / f"test_{ident.package_name}.py": _render_test(ident),
        root / "README.md": _render_readme(ident),
    }

    created: list[Path] = []
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        created.append(path)

    return root, created
