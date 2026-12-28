"""Pydantic schema models for the aiui.yaml site configuration."""

from __future__ import annotations

import re
from typing import Any, Literal, Optional, Union

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)


class ModeImages(BaseModel):
    """An image per colour mode (favicon, page background)."""

    light: Optional[str] = None
    dark: Optional[str] = None


_FONT_FAMILY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
_FONT_WEIGHT = re.compile(r"^[1-9]00( [1-9]00)?$")


class FontFace(BaseModel):
    """A font for docs text: a Google Fonts family, or a font file of the project
    (``source``: a path beside aiui.yaml, a site path or a URL)."""

    family: str
    source: Optional[str] = None
    weight: Optional[Union[int, str, list[int]]] = Field(
        default=None,
        description="400, a range '100 900' (a variable font) or, for Google Fonts, [400, 700]. "
        "Default: Google Fonts 400-700, a file 400",
    )
    format: Optional[Literal["woff2", "woff", "truetype", "opentype"]] = Field(
        default=None, description="Font file format (default: from the file extension)"
    )

    @field_validator("family")
    @classmethod
    def _family(cls, v: str) -> str:
        if not _FONT_FAMILY.match(v.strip()):
            raise ValueError("a font family is letters, digits, spaces, '.', '_' and '-'")
        return v.strip()

    @field_validator("weight")
    @classmethod
    def _weight(cls, v):
        weights = v if isinstance(v, list) else [v] if isinstance(v, int) else []
        if any(w not in range(100, 1000, 100) for w in weights) or (
            isinstance(v, str) and not _FONT_WEIGHT.match(v.strip())
        ):
            raise ValueError("a font weight is 100-900 in hundreds, or a range such as '100 900'")
        return v.strip() if isinstance(v, str) else v


FontSlot = Union[str, FontFace, list[FontFace]]


class FontsConfig(BaseModel):
    """Docs site fonts per role; a string is a Google Fonts family."""

    body: Optional[FontSlot] = None
    heading: Optional[FontSlot] = None
    code: Optional[FontSlot] = None

    @field_validator("body", "heading", "code")
    @classmethod
    def _family_name(cls, v):
        return FontFace(family=v).family if isinstance(v, str) else v


CODE_NAME = re.compile(r"^[a-z0-9][a-z0-9+#._-]*$")


def _code_name(v: str) -> str:
    v = v.strip().lower()
    if not CODE_NAME.match(v):
        raise ValueError("a code theme or language name is lowercase letters, digits and '+#._-'")
    return v


class CodeThemeConfig(BaseModel):
    """Code block theme per colour mode (a bundled Shiki theme name each)."""

    light: str = "github-light"
    dark: str = "github-dark"

    @field_validator("light", "dark")
    @classmethod
    def _names(cls, v):
        return _code_name(v)


class CodeLanguageConfig(BaseModel):
    """A TextMate grammar (JSON file beside aiui.yaml) that highlights fences of its language."""

    source: str
    name: Optional[str] = Field(default=None, description="Fence language (default: the grammar's name)")
    aliases: list[str] = Field(default_factory=list, description="More fence names for it")

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        return _code_name(v) if v is not None else v

    @field_validator("aliases")
    @classmethod
    def _aliases(cls, v):
        return [_code_name(a) for a in v]


class ThemeConfig(BaseModel):
    """Theme configuration."""

    # All official Tailwind color names
    preset: Literal[
        "zinc",
        "slate",
        "stone",
        "gray",
        "neutral",
        "red",
        "orange",
        "amber",
        "yellow",
        "lime",
        "green",
        "emerald",
        "teal",
        "cyan",
        "sky",
        "blue",
        "indigo",
        "violet",
        "purple",
        "fuchsia",
        "pink",
        "rose",
        "paper",
    ] = "zinc"
    radius: Literal["none", "sm", "md", "lg", "xl"] = "md"
    dark_mode: bool = Field(default=True, alias="darkMode")
    mode: Optional[Literal["light", "dark", "system"]] = Field(
        default=None,
        description=(
            "Colour mode before the viewer picks one; wins over darkMode. "
            "'system' follows the OS."
        ),
    )
    accent: Optional[str] = Field(
        default=None,
        description=(
            "Accent colour (any CSS colour) that overrides the preset's accent "
            "(docs site and the React app shell). Links and focus rings are "
            "derived from it with AA contrast."
        ),
    )
    accent_dark: Optional[str] = Field(
        default=None,
        alias="accentDark",
        description="Accent colour in dark mode (docs site; default: derived from accent).",
    )
    strict: bool = Field(
        default=False,
        description="Docs site: keep the configured mode and hide the light/dark toggle.",
    )
    toggle: Literal["switch", "menu"] = Field(
        default="switch",
        description=(
            "Theme toggle style in the header: 'switch' (default, 1-click flip to opposite mode) "
            "or 'menu' (3-option Light / Dark / System dropdown)."
        ),
    )
    background: Optional[Union[str, ModeImages]] = Field(
        default=None,
        description=(
            "Docs site page background: 'gradient', 'grid', an image path or URL, "
            "or {light, dark} images."
        ),
    )
    density: Optional[Literal["compact", "comfortable", "spacious"]] = Field(
        default=None,
        description="Control density of the React app shell (style 'app').",
    )
    fonts: Optional[Union[str, FontsConfig]] = Field(
        default=None,
        description=(
            "Docs site fonts: a Google Fonts family for all text, or {body, heading, code}, "
            "each a family or {family, source, weight, format} for a font file."
        ),
    )

    code: Optional[Union[str, CodeThemeConfig]] = Field(
        default=None,
        description=(
            "Docs site code blocks: a Shiki theme name for both modes, or {light, dark}. "
            "Default: github-light / github-dark on the site's own code background."
        ),
    )
    code_languages: list[Union[str, CodeLanguageConfig]] = Field(
        default_factory=list,
        alias="codeLanguages",
        description="Docs site: TextMate grammar files (JSON) for more fence languages, "
        "each a path or {source, name, aliases}.",
    )

    @field_validator("code")
    @classmethod
    def _code_theme(cls, v):
        return _code_name(v) if isinstance(v, str) else v

    @field_validator("fonts")
    @classmethod
    def _font_family(cls, v):
        return FontFace(family=v).family if isinstance(v, str) else v

    model_config = ConfigDict(populate_by_name=True)


class SiteComponentsConfig(BaseModel):
    """``site.components``: the site's own React components, used in pages as tags."""

    src: str = Field(description="An ES module beside aiui.yaml that registers the components")
    tags: list[str] = Field(
        default_factory=list,
        description="The tag names it registers (default: found in the module)",
    )

    @field_validator("tags")
    @classmethod
    def _tag_names(cls, v: list[str]) -> list[str]:
        bad = [t for t in v if not re.fullmatch(r"[A-Z][A-Za-z0-9]*", t) or not re.search("[a-z]", t)]
        if bad:
            raise ValueError(f"site.components.tags: {', '.join(bad)} is not a component name (Pricing, ApiStatus)")
        return v

    model_config = ConfigDict(populate_by_name=True)


class SiteConfig(BaseModel):
    """Site-level configuration."""

    title: str
    description: Optional[str] = None
    route_base_docs: str = Field(default="/docs", alias="routeBaseDocs")
    base_path: Optional[str] = Field(
        default=None,
        alias="basePath",
        description="URL path a static build is published under (/docs, /my-repo), "
        "or 'auto' for a GitHub Pages project site. Default: the path of seo.siteUrl, else the root",
    )
    ui: Literal["shadcn", "mui", "chakra"] = "shadcn"
    theme: Optional[ThemeConfig] = None
    logo: Optional[str] = Field(
        default=None,
        description="Logo emoji or image path for sidebar branding",
    )
    custom_css: Optional[Union[str, list[str]]] = Field(
        default=None,
        alias="customCss",
        description="Custom CSS: inline CSS, or (docs build) .css files and URLs, one or a list",
    )
    custom_js: Optional[Union[str, list[str]]] = Field(
        default=None,
        alias="customJs",
        description="Docs build: .js files (beside aiui.yaml) or URLs that every page loads",
    )
    components: Optional[Union[str, SiteComponentsConfig]] = Field(
        default=None,
        description="Docs build: an ES module of your own React components, used in pages as "
        "tags (<Pricing plan=\"pro\" />); a path, or {src, tags}",
    )
    # The React docs app renders code (Shiki), mermaid, tabs, the TOC and the
    # header tabs itself; the other legacy plugins (mermaid, syntax-highlight,
    # code-copy, toc, mkdocs-compat, content-loader, homepage, topnav) skip
    # React docs pages, and the first two pulled ~40 files from two CDNs per
    # page. nav-intercept keeps in-article /docs links on SPA navigation.
    # fetch-retry retried the site manifests, which the app now fetches with
    # its own retry or reads from the page (compiler/boot_data.py).
    # A site can still list any of them here.
    plugins: list[str] = Field(
        default_factory=lambda: ["nav-intercept"],
        description="List of frontend plugin names to enable",
    )
    csp: Union[bool, Literal["report-only"], dict[str, Union[str, list[str], bool]], None] = Field(
        default=None,
        description="Content-Security-Policy of a docs build: true, false, report-only, or extra "
        "sources per directive (docs/features/content-security-policy.md). Default: on for docs",
    )

    @field_validator("csp")
    @classmethod
    def _csp(cls, v):
        """Directive names and source tokens only: the values end up in an HTTP header."""
        if not isinstance(v, dict):
            return v
        out: dict[str, Union[list[str], bool]] = {}
        for key, value in v.items():
            if key == "report-only":
                if not isinstance(value, bool):
                    raise ValueError("csp report-only is true or false")
                out[key] = value
                continue
            if not re.fullmatch(r"[a-z][a-z-]*", key) or isinstance(value, bool):
                raise ValueError(f"csp {key!r}: a directive name (script-src, connect-src, ...) with sources")
            tokens = value.split() if isinstance(value, str) else [str(t).strip() for t in value]
            if any(not t or re.search(r"[\s;,\x00-\x1f]", t) for t in tokens):
                raise ValueError(f"csp {key}: sources without spaces, ';' or ','")
            out[key] = tokens
        return out

    model_config = ConfigDict(populate_by_name=True)


class NavConfig(BaseModel):
    """Navigation configuration for content sources."""

    mode: Literal["auto", "manual"] = "auto"
    sort: Literal["filesystem", "alpha", "date"] = "filesystem"  # in a folder: name, title, `date` (newest first)
    collapsible: bool = True  # sidebar groups fold open and shut (false: always open)
    max_depth: int = Field(default=4, alias="maxDepth", ge=1, le=10)  # not read; validate warns
    directory: Optional[Literal["card", "accordion"]] = None  # list each folder's pages (navigation.md)

    model_config = ConfigDict(populate_by_name=True)


class EditLinkConfig(BaseModel):
    """"Edit this page" under each docs page."""

    pattern: str = Field(
        description="URL with :path for the page's source path, e.g. "
        "https://github.com/acme/site/edit/main/docs/:path",
    )
    text: str = "Edit this page"


class FeedbackConfig(BaseModel):
    """"Was this page helpful?" under each docs page. ``aiui serve`` and ``aiui dev``
    store the votes (``aiui docs feedback`` lists them); a static host posts them
    to ``endpoint``. ``content.docs.feedback: false`` turns it off."""

    issues: Optional[str] = Field(
        default=None,
        description="New-issue URL a \"No\" also offers, e.g. https://github.com/acme/site/issues/new",
    )
    endpoint: Union[Literal[False], str, None] = Field(
        default=None,
        description="Where votes are POSTed on a static host (an https:// URL); false sends none "
        "(only the aiui:docs-feedback browser event). Default: the aiui server stores them",
    )
    code: bool = Field(default=False, description="A thumbs-down on each code block, to flag a broken sample")

    @field_validator("endpoint")
    @classmethod
    def _endpoint_url(cls, v: Union[bool, str, None]) -> Union[bool, str, None]:
        if isinstance(v, str) and not re.match(r"^(https?://\S+|/\S*)$", v):
            raise ValueError("endpoint must be an http(s) URL or a path starting with /")
        return v


class AssistantConfig(BaseModel):
    """Ask AI over the docs (docs/features/ai-ready-docs.md#ask-ai). ``aiui serve`` and
    ``aiui dev`` answer with the site owner's model key from the environment and cite
    the sections they used; ``content.docs.assistant: false`` turns it off."""

    starters: list[str] = Field(default_factory=list, max_length=6,
                                description="Questions offered before the reader asks anything")
    model: Optional[str] = Field(default=None, description="The model (default: AIUI_ASSISTANT_MODEL, "
                                 "OPENAI_MODEL_NAME, else gpt-4o-mini); provider/model names use LiteLLM")
    instructions: Optional[str] = Field(default=None, max_length=4000,
                                        description="Extra rules for every answer (tone, product names, scope)")
    endpoint: Optional[str] = Field(default=None, description="On a static host: the ask URL of an aiui "
                                    "server, e.g. https://docs-api.example.com/api/docs/ask")

    @field_validator("starters")
    @classmethod
    def _short(cls, v: list[str]) -> list[str]:
        if any(not s.strip() or len(s) > 200 for s in v):
            raise ValueError("each starter is a question of 1-200 characters")
        return [s.strip() for s in v]

    @field_validator("endpoint")
    @classmethod
    def _endpoint_url(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not re.match(r"^https?://\S+$", v):
            raise ValueError("endpoint must be an http(s) URL")
        return v


#: The built-in page actions (docs/PageActions.tsx), in their default order:
#: the page itself, the assistants that take a prompt in the URL, the docs MCP server.
PageActionId = Literal[
    "copy", "view", "pdf", "listen",
    "chatgpt", "claude", "perplexity", "grok", "google", "copilot", "mistral", "cursor",
    "mcp",
]
PAGE_ACTIONS: tuple[str, ...] = PageActionId.__args__
#: What the menu shows when nothing is configured.
DEFAULT_PAGE_ACTIONS = ("copy", "view", "pdf", "listen", "chatgpt", "claude", "mcp")
_UNSAFE_HREF = re.compile(r"^\s*(javascript|data|vbscript|file):", re.I)


class PageActionLink(BaseModel):
    """A page action of your own: a link with ``{url}`` (the page), ``{md}`` (its
    Markdown), ``{title}`` and ``{prompt}`` (the "read this page" prompt) filled in,
    URL-encoded."""

    label: str = Field(min_length=1, max_length=60)
    href: str = Field(description="URL; {url}, {md}, {title} and {prompt} are filled in, URL-encoded")
    icon: Optional[str] = Field(default=None, description="A lucide icon name, an emoji or an image URL")
    description: Optional[str] = Field(default=None, max_length=80, description="The line under the label")

    @field_validator("href")
    @classmethod
    def _safe_href(cls, v: str) -> str:
        if not re.match(r"^([a-z][a-z0-9+.-]*:|/)", v.strip(), re.I) or _UNSAFE_HREF.match(v):
            raise ValueError("href must be a URL (https://…, a deep link such as vscode:…) or a path starting with /")
        return v.strip()


PageActionEntry = Union[PageActionId, PageActionLink]


def page_action_list(value: Any) -> Union[list, bool, None]:
    """A frontmatter or config ``pageActions`` value made safe for the browser: False,
    or the known ids and valid links in order (duplicates dropped); None when invalid."""
    if isinstance(value, bool):
        return value
    if not isinstance(value, list):
        return None
    out: list = []
    for entry in value:
        if isinstance(entry, str) and entry in PAGE_ACTIONS:
            if entry not in out:
                out.append(entry)
        elif isinstance(entry, dict):
            try:
                out.append(PageActionLink.model_validate(entry).model_dump(exclude_none=True))
            except ValueError:
                return None
        else:
            return None
    return out


class ReferenceConfig(BaseModel):
    """``content.docs.reference``: where ``::: package.module`` blocks find Python source."""

    paths: list[str] = Field(
        default_factory=lambda: ["src", "."],
        description="Folders, relative to the project folder, searched in order for the modules "
        "::: blocks name (docs/features/api-reference-python.md)",
    )


_ENV_REF = re.compile(r"^env:[A-Za-z_][A-Za-z0-9_]*$")


def _env_ref(value: Optional[str]) -> Optional[str]:
    if value is not None and not _ENV_REF.match(value.strip()):
        raise ValueError("write the password as env:NAME (the environment variable aiui serve reads it from), "
                         "so it never lands in the build")
    return value.strip() if value else value


class DocsUserConfig(BaseModel):
    """A named reader: their password and the groups front matter ``groups`` names."""

    password: str = Field(description="env:NAME: the environment variable that holds this reader's password")
    groups: list[str] = Field(default_factory=list, description="Groups this reader belongs to")

    _password = field_validator("password")(_env_ref)


class DocsAuthConfig(BaseModel):
    """Sign-in for the docs when ``aiui serve`` or ``aiui dev`` serves them (docs/features/docs-auth.md)."""

    password: Optional[str] = Field(default=None, description="env:NAME: one shared password for every reader")
    users: dict[str, Union[str, DocsUserConfig]] = Field(
        default_factory=dict, description="Named readers: {name: env:NAME} or {name: {password, groups}}")
    public: list[str] = Field(default_factory=list, description="Pages anyone may read: '/' (the home "
                              "page), page paths and patterns such as 'quickstart' or 'guides/*'")

    _password = field_validator("password")(_env_ref)

    @field_validator("users")
    @classmethod
    def _users(cls, v: dict) -> dict:
        for name in v:
            if not re.fullmatch(r"[\w.@-]{1,64}", name):
                raise ValueError(f"reader name {name!r}: letters, digits, . _ @ - (64 at most)")
        return {n: DocsUserConfig(password=u) if isinstance(u, str) else u for n, u in v.items()}

    @model_validator(mode="after")
    def _someone(self) -> DocsAuthConfig:
        if not self.password and not self.users:
            raise ValueError("set password (env:NAME) or users, or there is no way to sign in")
        return self

    def readers(self) -> list[tuple[str, str, list[str]]]:
        """Each way to sign in: (name, environment variable, groups); the shared password is ``reader``."""
        shared = [("reader", self.password[4:], [])] if self.password else []
        return shared + [(n, u.password[4:], u.groups) for n, u in self.users.items() if isinstance(u, DocsUserConfig)]


class TelemetryConfig(BaseModel):
    """Opt-in field telemetry of docs page loads (``aiui:docs-load`` records): the ones that went
    wrong and a sampled share of good timings, sent with ``navigator.sendBeacon`` when the page is
    hidden. No IP address, user id or query string is kept (docs/features/writing-docs.md#load-telemetry)."""

    endpoint: Optional[str] = Field(
        default=None,
        description="Where records are POSTed (an https:// URL or a /path); unset: the aiui serve / "
        "aiui dev endpoint, and a static host sends nothing",
    )
    sample_rate: float = Field(
        default=0.1, ge=0, le=1, alias="sampleRate",
        description="Share of successful loads also sent, for timings (0-1); problems are always sent",
    )

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("endpoint")
    @classmethod
    def _endpoint_url(cls, v: Optional[str]) -> Optional[str]:
        if isinstance(v, str) and not re.match(r"^(https?://\S+|/\S*)$", v):
            raise ValueError("endpoint must be an http(s) URL or a path starting with /")
        return v


class ContentSourceConfig(BaseModel):
    """Configuration for a single content source (docs, blog, etc.)."""

    dir: str
    include: list[str] = Field(default_factory=lambda: ["**/*.md", "**/*.mdx"])
    exclude: list[str] = Field(default_factory=list)
    index_files: list[str] = Field(
        default_factory=lambda: ["index.md", "README.md"], alias="indexFiles"
    )
    nav: Optional[NavConfig] = None
    edit_link: Optional[EditLinkConfig] = Field(default=None, alias="editLink")
    last_updated: bool = Field(default=False, alias="lastUpdated")
    feedback: Union[FeedbackConfig, bool, None] = None
    telemetry: Union[TelemetryConfig, bool] = Field(
        default=False,
        description="Send page-load problems and sampled timings home: true for the aiui serve endpoint "
        "(aiui docs telemetry lists them), or {endpoint, sampleRate}; off by default",
    )
    related: Union[bool, int] = Field(
        default=True,
        description="Related pages under each docs page: the number shown (default 3, at most 10), "
        "or false for none (docs/features/writing-docs.md#related-pages)",
    )
    mcp: bool = Field(
        default=True,
        description="Serve a read-only MCP server at /mcp from aiui serve and aiui dev "
        "(docs/features/ai-ready-docs.md#mcp-server)",
    )
    assistant: Union[AssistantConfig, bool] = Field(
        default=True,
        description="Ask AI over these docs from aiui serve and aiui dev, with cited answers "
        "(docs/features/ai-ready-docs.md#ask-ai); false turns it off",
    )
    page_actions: Union[bool, list[PageActionEntry]] = Field(
        default=True,
        alias="pageActions",
        description="The page actions menu above each docs page: the built-in actions and your own "
        "links, in order, or false for none (docs/features/writing-docs.md#page-actions)",
    )
    reference: ReferenceConfig = Field(
        default_factory=ReferenceConfig,
        description="Python API reference from docstrings: where ::: blocks find modules",
    )
    auth: Optional[DocsAuthConfig] = Field(
        default=None,
        description="Readers sign in with a password under aiui serve and aiui dev; public patterns, "
        "front matter public and groups open or limit pages (docs/features/docs-auth.md)",
    )

    model_config = ConfigDict(populate_by_name=True)


class ContentConfig(BaseModel):
    """Content sources configuration."""

    docs: Optional[ContentSourceConfig] = None
    blog: Optional[ContentSourceConfig] = None

    model_config = ConfigDict(extra="allow")


class SlotRef(BaseModel):
    """Reference to a component in a slot."""

    ref: Optional[str] = None
    type: Optional[str] = None


class WidgetConfig(BaseModel):
    """Widget configuration for zone-based layouts."""

    type: str
    props: dict[str, Any] = Field(default_factory=dict)


# Zone types for WordPress-style widget areas
ZoneWidgets = list[WidgetConfig]


class ZonesConfig(BaseModel):
    """Widget zones configuration - WordPress-style layout areas."""

    header: Optional[ZoneWidgets] = None
    top_nav: Optional[ZoneWidgets] = Field(default=None, alias="topNav")
    hero: Optional[ZoneWidgets] = None
    left_sidebar: Optional[ZoneWidgets] = Field(default=None, alias="leftSidebar")
    main: Optional[ZoneWidgets] = None
    right_sidebar: Optional[ZoneWidgets] = Field(default=None, alias="rightSidebar")
    bottom_nav: Optional[ZoneWidgets] = Field(default=None, alias="bottomNav")
    footer: Optional[ZoneWidgets] = None

    model_config = ConfigDict(populate_by_name=True)


class ComponentConfig(BaseModel):
    """Component definition."""

    type: str
    props: dict[str, Any] = Field(default_factory=dict)


class TemplateConfig(BaseModel):
    """Template definition with layout, slots (legacy), and zones (widget arrays)."""

    layout: str
    # Legacy slot-based assignment
    slots: dict[str, Optional[SlotRef]] = Field(default_factory=dict)
    # New zone-based widget assignment (WordPress-style)
    zones: Optional[ZonesConfig] = None


class RouteConfig(BaseModel):
    """Route rule mapping glob patterns to templates."""

    match: str
    template: str
    slots: Optional[dict[str, Optional[SlotRef]]] = None


class I18nConfig(BaseModel):
    """Internationalization configuration."""

    default_locale: str = Field(default="en", alias="defaultLocale")
    locales: list[str] = Field(default_factory=lambda: ["en"])
    rtl_locales: list[str] = Field(default_factory=list, alias="rtlLocales")
    fallback_locale: Optional[str] = Field(default=None, alias="fallbackLocale")
    translations_dir: str = Field(default="./translations", alias="translationsDir")


class A11yConfig(BaseModel):
    """Accessibility configuration."""

    skip_to_content: bool = Field(default=True, alias="skipToContent")
    focus_visible: bool = Field(default=True, alias="focusVisible")
    reduce_motion: bool = Field(default=False, alias="reduceMotion")
    aria_labels: dict[str, str] = Field(default_factory=dict, alias="ariaLabels")


class ContentSignalsConfig(BaseModel):
    """robots.txt ``Content-Signal`` (contentsignals.org): how crawlers may use the pages.
    Unset keys are left out of the line."""

    search: Optional[bool] = None
    ai_input: Optional[bool] = Field(default=None, alias="aiInput")
    ai_train: Optional[bool] = Field(default=None, alias="aiTrain")

    model_config = ConfigDict(populate_by_name=True)


#: A head tag name: ``seo.metatags`` / ``seo.paths`` keys (compiler/seo.py).
META_TAG_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}")


class SEOPathConfig(BaseModel):
    """``seo.paths`` entry: head tags for every page under ``path`` (``/docs/v1``, ``v1`` or ``v1/*``)."""

    path: str
    metatags: dict[str, Union[str, int, float]] = Field(default_factory=dict)

    @field_validator("metatags")
    @classmethod
    def _check_metatags(cls, value: dict) -> dict:
        return _check_tag_names(value)


class SEOOrganizationConfig(BaseModel):
    """``seo.organization``: the JSON-LD Organization every page names as publisher."""

    name: Optional[str] = None
    url: Optional[str] = None
    description: Optional[str] = None
    logo: Optional[str] = None
    email: Optional[str] = None
    telephone: Optional[str] = None
    contact_url: Optional[str] = Field(default=None, alias="contactUrl")
    address: Optional[dict[str, str]] = None
    same_as: list[str] = Field(default_factory=list, alias="sameAs")

    model_config = ConfigDict(populate_by_name=True)


class SEOConfig(BaseModel):
    """SEO configuration."""

    title_template: str = Field(default="%s | %s", alias="titleTemplate")
    default_image: Optional[str] = Field(default=None, alias="defaultImage")
    twitter: Optional[dict[str, str]] = None
    site_url: Optional[str] = Field(default=None, alias="siteUrl")
    site_type: Optional[Literal["content", "business", "app", "store"]] = Field(
        default=None,
        alias="siteType",
        description="Declares <meta name='is-agentic-site-type'> for agent-readiness evaluators "
        "(defaults to 'content' on docs builds)",
    )
    robots: Optional[dict[str, bool]] = None
    indexing: Literal["navigable", "all"] = Field(
        default="navigable",
        description="navigable: hidden pages stay out of the sitemap, llms.txt and search; "
        "all: every page that is not noindex is indexed",
    )
    trailing_slash: bool = Field(default=False, alias="trailingSlash")
    og_images: bool = Field(
        default=True,
        alias="ogImages",
        description="Draw a 1200x630 social card per docs page as its og:image (needs Pillow); "
        "false keeps defaultImage",
    )
    content_signals: Optional[ContentSignalsConfig] = Field(default=None, alias="contentSignals")
    metatags: dict[str, Union[str, int, float]] = Field(
        default_factory=dict,
        description="Extra head tags on every page (google-site-verification, og:locale, ...); "
        "og:* keys are written as property=, the rest as name=",
    )
    paths: list[SEOPathConfig] = Field(
        default_factory=list, description="Head tags for the pages under a folder; the longest path wins"
    )
    organization: Optional[SEOOrganizationConfig] = Field(
        default=None, description="The JSON-LD Organization (default: the site title, URL and logo)"
    )

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("metatags")
    @classmethod
    def _check_metatags(cls, value: dict) -> dict:
        return _check_tag_names(value)


def _check_tag_names(tags: dict) -> dict:
    bad = [k for k in tags if not META_TAG_NAME.fullmatch(k)]
    if bad:
        raise ValueError(f"not a meta tag name: {', '.join(map(repr, bad))} (letters, digits, : . _ -)")
    return tags


class MarkdownConfig(BaseModel):
    """``markdown:`` — the agent-ready Markdown ``aiui build`` publishes (docs/features/ai-ready-docs.md)."""

    instructions: Optional[Union[str, list[str]]] = Field(
        default=None,
        description="Guidance for AI agents, prepended to every page's .md, llms.txt and llms-full.txt",
    )

    model_config = ConfigDict(populate_by_name=True)


class DependenciesConfig(BaseModel):
    """Component dependencies configuration."""

    shadcn: list[str] = Field(
        default_factory=list, description="List of shadcn/ui component names to install"
    )


# ──────────────────────────────────────────────────────────────
# Docs site models (logo, nav tabs, navbar, footer, search)
# ──────────────────────────────────────────────────────────────


class LogoConfig(BaseModel):
    """Logo configuration with light/dark variants."""

    light: Optional[str] = None
    dark: Optional[str] = None
    href: str = "/"


class OpenApiSourceConfig(BaseModel):
    """``{source, directory}`` form of an ``openapi`` entry."""

    source: str  # spec file (relative to the config) or http(s) URL
    directory: Optional[str] = None  # folder its endpoint pages go under (default api-reference)


# `openapi:` takes a path or URL, a {source, directory} object, or a list of either.
OpenApiRef = Union[str, OpenApiSourceConfig, list[Union[str, OpenApiSourceConfig]]]


class ApiParamsConfig(BaseModel):
    """``api.params``: how endpoint pages show parameters."""

    expanded: Literal["all", "closed"] = "closed"  # all: nested properties start open


class ApiExamplesConfig(BaseModel):
    """``api.examples``: request examples on endpoint pages."""

    # curl python javascript go java ruby php csharp rust swift (aliases: node, shell, c#, ...),
    # "all", or [] for the spec's own x-codeSamples only
    languages: Union[Literal["all"], list[str]] = ["curl", "python", "javascript"]

    @field_validator("languages")
    @classmethod
    def _known(cls, value: Union[str, list[str]]) -> list[str]:
        from praisonaiui.compiler.code_samples import LANGUAGES, language

        if value == "all":
            return list(LANGUAGES)
        unknown = [x for x in value if language(x) not in LANGUAGES]
        if unknown:
            raise ValueError(f"unknown language {', '.join(unknown)}; use any of {', '.join(LANGUAGES)}")
        return list(dict.fromkeys(map(language, value)))

    # Try-it inputs start filled from the spec's examples (x-default, example, default);
    # false leaves them empty with the example as the placeholder.
    prefill: bool = True


class ApiPlaygroundConfig(BaseModel):
    """``api.playground``: the Try-it panel on endpoint pages (front matter ``playground:`` per page)."""

    # interactive: endpoint bar with Try it; simple: the bar without it; none: method and path as text;
    # auth: Try it only for readers signed in to the aiui server serving the docs
    display: Literal["interactive", "simple", "none", "auth"] = "interactive"


class ApiAuthConfig(BaseModel):
    """``api.auth``: the credential Try it asks for on ``api:`` pages (a header input)."""

    method: Literal["bearer", "basic", "key", "none"] = "bearer"
    name: Optional[str] = None  # the header for `key` (default X-API-Key)


class ApiConfig(BaseModel):
    """``api:`` — API reference settings (OpenAPI specs; see docs/features/openapi.md)."""

    openapi: Optional[OpenApiRef] = None
    params: Optional[ApiParamsConfig] = None
    examples: Optional[ApiExamplesConfig] = None
    playground: Optional[ApiPlaygroundConfig] = None
    server: Optional[Union[str, list[str]]] = None  # base URL(s) of `api: "POST /v1/users"` pages (no spec)
    auth: Optional[ApiAuthConfig] = None


class NavLinkConfig(BaseModel):
    """A link in a nav group's ``pages`` (``{label, href}``): an external site opens in a new tab."""

    label: str
    href: str = Field(pattern=r"^(https?://|/|mailto:)")
    icon: Optional[str] = None
    tag: Optional[str] = Field(default=None, max_length=24)

    def page_slugs(self, trail: str = "") -> list[str]:
        return []  # a link is not a page


class NavGroupConfig(BaseModel):
    """A navigation group within a tab.

    ``pages`` lists page slugs (``getting-started/quickstart``, ``index``); an
    entry may also be a nested group (``{group: Layouts, pages: [...]}``) or a
    link (``{label: GitHub, href: https://github.com/...}``). With
    ``content.docs.nav.mode: manual`` the sidebar is built from these lists, in
    this order; otherwise they only assign folders to tabs.
    """

    group: str
    icon: Optional[str] = None
    prefix: Optional[str] = None
    root: Optional[str] = None  # the group's own page: its sidebar label links there
    expanded: Optional[bool] = None  # false: starts folded (the active page's group always opens)
    tag: Optional[str] = Field(default=None, max_length=24)  # a small badge after the label ("New")
    directory: Optional[Literal["card", "accordion"]] = None  # list its pages on its (or a generated) page
    hidden: bool = False  # pages stay routable but leave the sidebar (and indexing, see seo.indexing)
    # Search ranking multiplier for the group's pages (a page's own `boost` wins).
    boost: Optional[float] = Field(default=None, ge=0.1, le=10)
    pages: list[Union[str, "NavGroupConfig", NavLinkConfig]] = Field(default_factory=list)
    openapi: Optional[OpenApiRef] = None

    def page_slugs(self, trail: str = "") -> list[str]:
        """Every page entry (the root, or a generated listing page, first), nested groups flattened, in order."""
        trail = f"{trail}/{re.sub(r'[^a-z0-9]+', '-', self.group.lower()).strip('-') or 'group'}".lstrip("/")
        out: list[str] = [self.root] if self.root else [trail] if self.directory else []
        for entry in self.pages:
            out.extend([entry] if isinstance(entry, str) else entry.page_slugs(trail))
        return out


NavGroupConfig.model_rebuild()


class NavDivisionConfig(BaseModel):
    """What tabs, tab menu items, anchors and dropdowns share: a link out (``href``),
    or a part of the docs with its own sidebar (``groups`` and/or ``pages``)."""

    model_config = ConfigDict(populate_by_name=True)

    icon: Optional[str] = None
    href: Optional[str] = Field(default=None, pattern=r"^(https?://|/|mailto:)")
    hidden: bool = False  # it and its pages leave the header and sidebar (pages stay routable)
    groups: list[NavGroupConfig] = Field(default_factory=list)
    pages: list[Union[str, NavGroupConfig, NavLinkConfig]] = Field(default_factory=list)

    @property
    def label(self) -> str:
        return next(getattr(self, k) for k in ("tab", "item", "anchor", "dropdown", "version", "language")
                    if hasattr(self, k))

    def children(self) -> list["NavDivisionConfig"]:
        return [*getattr(self, "menu", []), *getattr(self, "tabs", [])]

    def sidebar_groups(self) -> list[NavGroupConfig]:
        """Its groups, with its loose ``pages`` as a first untitled group."""
        return [NavGroupConfig(group="", pages=self.pages)] * bool(self.pages) + self.groups


class NavMenuItemConfig(NavDivisionConfig):
    """An item of a tab's dropdown menu."""

    item: str
    description: Optional[str] = None


class NavTabConfig(NavDivisionConfig):
    """A top-level navigation tab: its own sidebar, a link (``href``), or a ``menu`` of items."""

    tab: str
    url: Optional[str] = None  # older spelling of href
    menu: list[NavMenuItemConfig] = Field(default_factory=list)
    openapi: Optional[OpenApiRef] = None


class NavAnchorConfig(NavDivisionConfig):
    """A link pinned at the top of the sidebar on every page; with ``groups``/``pages`` it opens its own sidebar."""

    anchor: str


class NavDropdownConfig(NavDivisionConfig):
    """An entry of the switcher at the top of the sidebar (a product or a section), with its own sidebar or tabs."""

    dropdown: str = Field(alias="product")
    description: Optional[str] = None
    tabs: list[NavTabConfig] = Field(default_factory=list)


class NavVersionConfig(NavDivisionConfig):
    """A version of the docs (``navigation.versions``): the default one is served at the docs root,
    every other one from its folder (``docs/v1/`` at ``/docs/v1/...``), with a switcher above the sidebar."""

    version: str = Field(min_length=1, max_length=40)
    default: bool = False
    tag: Optional[str] = Field(default=None, max_length=24)  # a badge after the name ("Latest")
    index: Optional[bool] = None  # in the sitemap and llms.txt (default: only the default version)
    tabs: list[NavTabConfig] = Field(default_factory=list)


class NavLanguageConfig(NavDivisionConfig):
    """A content language (``navigation.languages``): the default one is served at the docs root, every
    other one from its folder (``docs/fr/`` at ``/docs/fr/...``; inside a version, ``docs/v1/fr/``)."""

    language: str = Field(pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")  # a BCP 47 tag: en, fr, pt-BR
    name: Optional[str] = Field(default=None, max_length=40, alias="label")  # default: the language's own name
    default: bool = False
    index: Optional[bool] = None  # in llms.txt (default: only the default language; each has llms-<code>.txt)


class NavGlobalConfig(BaseModel):
    """``navigation.global``: links shown on every page, whatever tab or dropdown is open."""

    anchors: list[NavAnchorConfig] = Field(default_factory=list)


class NavigationConfig(BaseModel):
    """Top-level navigation: header tabs, sidebar anchors and a dropdown switcher, or a sidebar listed at the root."""

    model_config = ConfigDict(populate_by_name=True)

    tabs: list[NavTabConfig] = Field(default_factory=list)
    anchors: list[NavAnchorConfig] = Field(default_factory=list)
    dropdowns: list[NavDropdownConfig] = Field(default_factory=list, alias="products")
    versions: list[NavVersionConfig] = Field(default_factory=list)
    languages: list[NavLanguageConfig] = Field(default_factory=list)
    # false: a first visit to the docs home stays in the default language (no browser-language redirect)
    language_redirect: bool = Field(default=True, alias="languageRedirect")
    global_: Optional[NavGlobalConfig] = Field(default=None, alias="global")
    pages: list[Union[str, NavGroupConfig, NavLinkConfig]] = Field(default_factory=list)
    groups: list[NavGroupConfig] = Field(default_factory=list)

    def divisions(self) -> list[tuple[NavDivisionConfig, bool]]:
        """Every tab, menu item, anchor, dropdown and version (nested ones after their parent), with whether it is hidden."""
        out: list[tuple[NavDivisionConfig, bool]] = []

        def walk(d: NavDivisionConfig, hidden: bool) -> None:
            out.append((d, hidden or d.hidden))
            for c in d.children():
                walk(c, hidden or d.hidden)

        for d in [*self.tabs, *self.anchors, *self.dropdowns, *self.versions, *self.languages,
                  *(self.global_.anchors if self.global_ else [])]:
            walk(d, False)
        return out


class InteractionConfig(BaseModel):
    """``interaction:`` — how the docs sidebar responds."""

    drilldown: bool = False  # clicking a group's label opens its first page


class StylingConfig(BaseModel):
    """``styling:`` — page chrome."""

    eyebrows: Literal["section", "breadcrumbs"] = "section"  # above a docs page title: its group, or all


class NavbarLinkConfig(BaseModel):
    """A link in the top navbar. ``type: github|discord`` draws that mark and
    names the link (``label`` optional); ``icon`` is any icon value."""

    label: Optional[str] = None
    href: str
    icon: Optional[str] = None
    type: Optional[Literal["github", "discord"]] = None

    @model_validator(mode="after")
    def _named(self) -> "NavbarLinkConfig":
        if not (self.label or self.type):
            raise ValueError("a navbar link needs a label (or type: github|discord)")
        return self


class NavbarPrimaryConfig(BaseModel):
    """Primary navbar action button (``github`` also shows the repo's stars)."""

    type: Literal["button", "github", "discord"] = "button"
    label: Optional[str] = None
    href: str
    icon: Optional[str] = None


class NavbarConfig(BaseModel):
    """Top navbar configuration."""

    primary: Optional[NavbarPrimaryConfig] = None
    links: list[NavbarLinkConfig] = Field(default_factory=list)


class FooterLinkItemConfig(BaseModel):
    """A single link in a footer column."""

    label: str
    href: str


class FooterLinkColumnConfig(BaseModel):
    """A column of links in the footer."""

    header: Optional[str] = None
    items: list[FooterLinkItemConfig] = Field(default_factory=list)


class FooterConfig(BaseModel):
    """Footer configuration with socials and link columns."""

    socials: dict[str, str] = Field(default_factory=dict)
    links: list[FooterLinkColumnConfig] = Field(default_factory=list)


class BannerConfig(BaseModel):
    """``banner:`` a strip above the docs header. ``content`` is Markdown;
    ``banner: "text"`` is the short form."""

    content: str
    dismissible: bool = False
    type: Literal["info", "warning", "success"] = "info"


class SearchConfig(BaseModel):
    """Search configuration."""

    model_config = ConfigDict(populate_by_name=True)

    enabled: bool = True
    # Accepted for old configs; the built-in index is always used (validate warns).
    provider: Literal["fusejs", "lunrjs", "pagefind"] = "fusejs"
    prompt: Optional[str] = None  # the search field's placeholder ("Search docs")
    max_results: Optional[int] = Field(default=None, alias="maxResults", ge=1, le=100)


class RedirectConfig(BaseModel):
    """One redirect (docs/features/redirects.md): ``source`` and ``destination``
    are site paths; ``:name`` matches one path segment and a final ``:name*``
    the rest of the path, and ``destination`` reuses them."""

    source: str
    destination: str
    permanent: bool = Field(default=True, description="301 (default); false for a temporary 302")

    @field_validator("source")
    @classmethod
    def _check_source(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("a redirect source is a site path starting with '/'")
        if re.search(r":\w+\*.", value.rstrip("/")):
            raise ValueError("':name*' matches the rest of the path, so it must come last")
        return value


class NotFoundConfig(BaseModel):
    """The page a URL with no page shows (``errors: {404: …}``)."""

    title: Optional[str] = Field(default=None, description="Heading, default 'Page not found'")
    description: Optional[str] = Field(default=None, description="Markdown under the heading")
    redirect: bool = Field(default=False, description="Send readers to the home page instead")


class ErrorsConfig(BaseModel):
    """Error pages; ``404`` (or ``notFound``) is the page-not-found view."""

    not_found: Optional[NotFoundConfig] = Field(default=None, alias="404")

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):  # YAML reads `404:` as an int key
            data = {("404" if k in (404, "notFound") else k): v for k, v in data.items()}
        return data


# ── integrations: analytics, support chat, cookie consent (docs/features/analytics.md) ──

_HTTPS_ORIGIN = r"^https://[A-Za-z0-9.-]+(:\d{1,5})?/?$"
_HTTPS_URL = r"^https://[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~%/-]*)?$"
_UUID = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


class _Integration(BaseModel):
    """One provider. ``ga4: G-XXXX`` (a bare value) sets its first field, the main id."""

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _bare_id(cls, data: Any) -> Any:
        if isinstance(data, (str, int)):
            name, info = next(iter(cls.model_fields.items()))
            return {info.alias or name: data}
        return data


class Ga4Integration(_Integration):
    measurement_id: str = Field(alias="measurementId", pattern=r"^G-[A-Z0-9]{4,16}$")


class GtmIntegration(_Integration):
    tag_id: str = Field(alias="tagId", pattern=r"^GTM-[A-Z0-9]{4,12}$")


class PostHogIntegration(_Integration):
    api_key: str = Field(alias="apiKey", pattern=r"^phc_[A-Za-z0-9_-]{8,80}$")
    api_host: str = Field(default="https://us.i.posthog.com", alias="apiHost", pattern=_HTTPS_ORIGIN)
    session_recording: bool = Field(default=False, alias="sessionRecording")


class PlausibleIntegration(_Integration):
    domain: str = Field(pattern=r"^[A-Za-z0-9.-]+(,[A-Za-z0-9.-]+)*$")
    server: str = Field(default="https://plausible.io", pattern=_HTTPS_ORIGIN)


class FathomIntegration(_Integration):
    site_id: str = Field(alias="siteId", pattern=r"^[A-Z0-9]{4,16}$")


class UmamiIntegration(_Integration):
    website_id: str = Field(alias="websiteId", pattern=_UUID)
    src: str = Field(default="https://cloud.umami.is/script.js", pattern=_HTTPS_URL)


class SegmentIntegration(_Integration):
    key: str = Field(pattern=r"^[A-Za-z0-9]{8,64}$")


class MixpanelIntegration(_Integration):
    project_token: str = Field(alias="projectToken", pattern=r"^[A-Za-z0-9]{16,64}$")
    region: Literal["us", "eu", "in"] = "us"


class IntercomIntegration(_Integration):
    app_id: str = Field(alias="appId", pattern=r"^[a-z0-9]{4,16}$")


class CrispIntegration(_Integration):
    website_id: str = Field(alias="websiteId", pattern=_UUID)


class FrontIntegration(_Integration):
    chat_id: str = Field(alias="chatId", pattern=r"^[a-f0-9]{16,64}$")


class ConsentConfig(BaseModel):
    """``integrations.consent``: load nothing until the reader accepts."""

    required: bool = True
    banner: bool = Field(default=True, description="false: your own consent tool sends the aiui:consent event")
    text: str = Field(default="We use cookies to measure how these docs are used.", max_length=500)
    accept: str = Field(default="Accept", max_length=40)
    decline: str = Field(default="Decline", max_length=40)
    policy: Optional[str] = Field(default=None, pattern=r"^(https?://|/)[^\s\"'<>]*$")
    policy_label: str = Field(default="Privacy policy", alias="policyLabel", max_length=60)

    model_config = ConfigDict(populate_by_name=True)


class IntegrationsConfig(BaseModel):
    """Analytics and support chat on every built page, gated by cookie consent."""

    ga4: Optional[Ga4Integration] = None
    gtm: Optional[GtmIntegration] = None
    posthog: Optional[PostHogIntegration] = None
    plausible: Optional[PlausibleIntegration] = None
    fathom: Optional[FathomIntegration] = None
    umami: Optional[UmamiIntegration] = None
    segment: Optional[SegmentIntegration] = None
    mixpanel: Optional[MixpanelIntegration] = None
    intercom: Optional[IntercomIntegration] = None
    crisp: Optional[CrispIntegration] = None
    front: Optional[FrontIntegration] = None
    scripts: list[str] = Field(
        default_factory=list, description="Other tracker scripts (https URLs), loaded under the same consent"
    )
    consent: Optional[ConsentConfig] = None
    respect_do_not_track: bool = Field(
        default=True, alias="respectDoNotTrack",
        description="Skip analytics for readers who send Global Privacy Control or Do Not Track",
    )
    dev: bool = Field(default=False, description="Also load them in `aiui dev` (off: previews do not count)")

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("consent", mode="before")
    @classmethod
    def _consent_flag(cls, value: Any) -> Any:
        """``consent: true`` asks first with the default banner; ``false`` does not ask."""
        return {"required": value} if isinstance(value, bool) else value

    @field_validator("scripts", mode="before")
    @classmethod
    def _script_urls(cls, value: Any) -> Any:
        items = [value] if isinstance(value, str) else value or []
        for url in items:
            if not isinstance(url, str) or not re.match(r"^https://[^\s\"'<>]+$", url):
                raise ValueError(f"integrations.scripts: {url!r} is not an https URL")
        return items


class ChatProfileConfig(BaseModel):
    """Chat profile configuration for agent selection."""

    name: str
    description: Optional[str] = None
    agent: Optional[str] = None
    icon: Optional[str] = None
    default: bool = False


class ChatStarterConfig(BaseModel):
    """Chat starter message configuration."""

    label: str
    message: str
    icon: Optional[str] = None


class ChatFeaturesConfig(BaseModel):
    """Chat features configuration."""

    streaming: bool = True
    file_upload: bool = Field(default=True, alias="fileUpload")
    audio: bool = False
    reasoning: bool = True
    tools: bool = True
    multimedia: bool = True
    history: bool = True
    feedback: bool = False
    code_execution: bool = Field(default=False, alias="codeExecution")

    model_config = ConfigDict(populate_by_name=True)


class ChatInputConfig(BaseModel):
    """Chat input configuration."""

    multimodal: bool = True
    audio: bool = False
    file_upload: bool = Field(default=True, alias="fileUpload")
    placeholder: str = "Type a message..."

    model_config = ConfigDict(populate_by_name=True)


class ChatPreviewConfig(BaseModel):
    """A2UI live canvas preview panel settings for chat."""

    enabled: bool = False
    surface_id: str = Field(default="main", alias="surfaceId")
    width: str = "38%"

    model_config = ConfigDict(populate_by_name=True)


class ChatConfig(BaseModel):
    """Chat configuration for AI chat interfaces."""

    enabled: bool = False
    name: Optional[str] = None
    starters: list[ChatStarterConfig] = Field(default_factory=list)
    profiles: list[ChatProfileConfig] = Field(default_factory=list)
    features: Optional[ChatFeaturesConfig] = None
    input: Optional[ChatInputConfig] = None
    preview: Optional[ChatPreviewConfig] = None

    model_config = ConfigDict(populate_by_name=True)


class DashboardConfig(BaseModel):
    """Dashboard layout configuration."""

    sidebar: bool = Field(default=True, description="Show the left sidebar navigation")
    page_header: bool = Field(
        default=True, alias="pageHeader", description="Show page title/description header"
    )
    modules: list[str] = Field(
        default_factory=list,
        description="Optional dashboard JS modules to load (jobs, auth, api)",
    )
    plugin_dirs: list[str] = Field(
        default_factory=list,
        alias="pluginDirs",
        description="Extra directories to scan for dashboard-plugins manifests",
    )

    model_config = ConfigDict(populate_by_name=True)


class LayoutConfig(BaseModel):
    """Layout configuration: chat positioning (``mode``, ``width``, ``height``)
    and, for ``style: app``, the selectable shell layouts (ADR 0003).

    - ``default``: the layout a viewer starts with; ``classic`` is the
      shell's own frame. ``AIUI_LAYOUT`` and ``aiui.set_layout()`` win.
    - ``available``: the layouts offered, in picker order (default: every
      layout the enabled plugins declare).
    - ``user_choice``: a viewer's own pick may override ``default``.
    - ``primary``: page ids of the primary nav, for every layout.
    - ``options``: per-layout settings, keyed by layout id.

    A bare string is shorthand: ``layout: command`` is ``{default: command}``.
    A malformed selection entry (a bad id, a string where a list goes) never
    fails the config: it is dropped, as the server drops it, and listed in
    ``rejected`` for ``aiui validate`` (warning 5103).
    """

    mode: Literal[
        "fullscreen",
        "sidebar",
        "bottom-right",
        "bottom-left",
        "top-right",
        "top-left",
        "embedded",
        "custom",
    ] = "fullscreen"
    width: Optional[str] = None
    height: Optional[str] = None
    default: Optional[str] = None
    available: Optional[list[str]] = None
    user_choice: bool = Field(default=True, alias="userChoice")
    primary: Optional[list[str]] = None
    options: dict[str, dict[str, Any]] = Field(default_factory=dict)

    model_config = ConfigDict(populate_by_name=True)

    #: Selection entries dropped as malformed: key → reason.
    _rejected: dict[str, str] = PrivateAttr(default_factory=dict)

    @property
    def rejected(self) -> dict[str, str]:
        return dict(self._rejected)

    @model_validator(mode="wrap")
    @classmethod
    def _selection(cls, data: Any, handler: Any) -> "LayoutConfig":
        if isinstance(data, str):
            data = {"default": data}
        rejected: dict[str, str] = {}
        if isinstance(data, dict):
            from praisonaiui.layouts import split_selection

            valid, rejected = split_selection(data)
            data = {k: v for k, v in data.items() if k not in rejected} | valid
        model = handler(data)
        model._rejected = rejected
        return model


class AuthProviderConfig(BaseModel):
    """OAuth provider configuration."""

    name: str
    client_id: Optional[str] = Field(default=None, alias="clientId")
    client_secret: Optional[str] = Field(default=None, alias="clientSecret")

    model_config = ConfigDict(populate_by_name=True)


class SessionCookieConfig(BaseModel):
    """The httpOnly session cookie set by sign-in (``auth.cookie``)."""

    name: str = "aiui_session"
    same_site: Literal["lax", "strict", "none"] = Field(default="lax", alias="sameSite")
    path: Optional[str] = None  # default: the app's root path
    secure: Optional[bool] = None  # default: when the request came over https

    model_config = ConfigDict(populate_by_name=True)


class AuthConfig(BaseModel):
    """Authentication configuration."""

    enabled: bool = False
    providers: list[Literal["password", "google", "github", "azure", "auth0", "url_token"]] = Field(
        default_factory=lambda: ["password"]
    )
    oauth: list[AuthProviderConfig] = Field(default_factory=list)
    require_auth: bool = Field(default=False, alias="requireAuth")
    # With requireAuth, POST /register is open only for the first user unless this is set.
    allow_signup: bool = Field(default=False, alias="allowSignup")
    url_token: Optional[str] = Field(default=None, alias="urlToken")
    url_token_env: Optional[str] = Field(
        default="AIUI_URL_TOKEN", alias="urlTokenEnv"
    )
    # How long a sign-in lasts while unused ("14d", "12h", 3600); sliding.
    session_lifetime: Optional[Union[int, str]] = Field(default=None, alias="sessionLifetime")
    cookie: Optional[SessionCookieConfig] = None

    model_config = ConfigDict(populate_by_name=True)


class InputWidgetConfig(BaseModel):
    """Input widget configuration for settings panels."""

    type: Literal["slider", "select", "switch", "text", "number", "color"]
    name: str
    label: Optional[str] = None
    default: Optional[Any] = None
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    options: list[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


class MessageElement(BaseModel):
    """Base class for message elements (images, PDFs, videos, etc.)."""

    type: Literal["image", "pdf", "video", "audio", "file", "code"]
    name: Optional[str] = None
    display: Literal["inline", "side", "page"] = "inline"

    model_config = ConfigDict(populate_by_name=True)

    def __getitem__(self, key: str) -> Any:
        """Provide dict-style access for backward compatibility."""
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        """Provide dict-style get method for backward compatibility.

        Treats both missing attributes and None values as 'not set'
        to match legacy dict-format behaviour where None fields were absent.
        """
        value = getattr(self, key, None)
        return default if value is None else value

    async def send(self, content: str = "") -> Any:
        """Send this element as a standalone message.

        Args:
            content: Optional message content to accompany the element

        Returns:
            The Message object that was sent
        """
        # Import here to avoid circular imports
        from praisonaiui.message import Message

        msg = Message(content=content, elements=[self])
        await msg.send()
        return msg


class ImageElement(MessageElement):
    """Image element for messages."""

    type: Literal["image"] = "image"
    url: str
    alt: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None


class PdfElement(MessageElement):
    """PDF element for messages."""

    type: Literal["pdf"] = "pdf"
    url: str


class VideoElement(MessageElement):
    """Video element for messages."""

    type: Literal["video"] = "video"
    url: str
    autoplay: bool = False
    controls: bool = True
    loop: bool = False


class AudioElement(MessageElement):
    """Audio element for messages."""

    type: Literal["audio"] = "audio"
    url: str
    autoplay: bool = False
    controls: bool = True
    loop: bool = False


class FileElement(MessageElement):
    """File download element for messages."""

    type: Literal["file"] = "file"
    url: str
    size: Optional[int] = None
    mime_type: Optional[str] = Field(default=None, alias="mimeType")

    model_config = ConfigDict(populate_by_name=True)


class CodeElement(MessageElement):
    """Code block element for messages."""

    type: Literal["code"] = "code"
    content: str
    language: Optional[str] = None


# Union type for all element types
MessageElementUnion = (
    ImageElement | PdfElement | VideoElement | AudioElement | FileElement | CodeElement
)


class ExtensionsConfig(BaseModel):
    """Entry-point plugin policy (group ``praisonaiui.plugins``), YAML ``extensions:``.

    - ``enabled`` omitted: every installed plugin is imported (``pip install``
      means trust). A list makes it a strict allowlist of *third-party*
      plugins only; it never switches a built-in or a plugin passed to
      ``aiui.register_plugin()`` off.
    - ``disabled`` always wins, and a disabled plugin is never imported. It
      also takes built-in record names, ``builtin.<name>`` (for example
      ``builtin.training``), which removes that built-in's pages and its
      optional features. A feature the host itself needs (a record listed as
      ``required``) keeps running. A bare name such as ``training`` means a
      third-party plugin of that name, never the built-in.
    - A bare list (``extensions: [a, b]``) is shorthand for ``enabled``.

    Plugin *browser* surfaces (pages, blocks, tool renderers and the static
    ``/_plugins/<name>/`` dir) are default-deny when the server requires auth or
    is reached from a non-loopback address: they are only served for plugins
    named in ``enabled``.

    Distinct from ``site.plugins`` (docs JS plugins) and ``dashboard.plugins``
    (legacy dashboard-plugin allowlist).
    """

    enabled: Optional[list[str]] = None
    disabled: list[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _bare_list_means_enabled(cls, data: Any) -> Any:
        if isinstance(data, (list, tuple)):
            return {"enabled": list(data)}
        return data


McpTransportName = Literal["streamable-http", "sse", "stdio"]


class McpServerConfig(BaseModel):
    """One MCP server the app connects to at startup (docs/features/mcp.md).

    ``${NAME}`` in ``url``, ``args``, ``env`` and ``headers`` reads the
    environment variable, so a token never has to live in the YAML file.
    """

    url: Optional[str] = Field(default=None, description="Streamable HTTP or SSE endpoint")
    command: Optional[str] = Field(default=None, description="stdio: the executable to run")
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict, description="stdio: extra environment (never sent to browsers)")
    headers: dict[str, str] = Field(default_factory=dict, description="HTTP headers (never sent to browsers)")
    oauth: Union[bool, dict[str, Any]] = Field(
        default=False,
        description="Enable OAuth 2.1 for remote HTTP servers (true or {client_id, client_secret})",
    )
    transport: Optional[McpTransportName] = Field(
        default=None,
        validation_alias=AliasChoices("transport", "type"),
        description="Default: stdio for command; Streamable HTTP for url (SSE when the path ends in /sse, or as a fallback)",
    )

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    @field_validator("transport", mode="before")
    @classmethod
    def _http_alias(cls, value: Any) -> Any:
        return "streamable-http" if value in ("http", "streamable_http") else value

    @model_validator(mode="after")
    def _one_target(self) -> "McpServerConfig":
        if bool(self.url) == bool(self.command):
            raise ValueError("give exactly one of 'url' or 'command'")
        if self.transport == "stdio" and not self.command:
            raise ValueError("transport 'stdio' needs a 'command'")
        if self.transport in ("sse", "streamable-http") and not self.url:
            raise ValueError(f"transport '{self.transport}' needs a 'url'")
        return self


class McpAllowConfig(BaseModel):
    """What users may add from the UI. Servers in ``mcp.servers`` are always allowed."""

    urls: list[str] = Field(
        default_factory=list,
        description="URL or host patterns, e.g. https://mcp.example.com/, *.example.com, or * for any public host",
    )
    commands: list[str] = Field(
        default_factory=list,
        description="stdio executables, matched exactly (npx does not allow /tmp/npx); * allows any",
    )
    catalog: bool = Field(
        default=False,
        description="Allow connecting built-in official remote MCP connectors from the UI",
    )


class McpConfig(BaseModel):
    """``mcp:``: Model Context Protocol servers (docs/features/mcp.md)."""

    enabled: bool = Field(default=True, description="false turns MCP off: no startup connections, no connect route")
    servers: dict[str, McpServerConfig] = Field(default_factory=dict)
    allow: McpAllowConfig = Field(default_factory=McpAllowConfig)

    @field_validator("servers", mode="before")
    @classmethod
    def _list_of_named(cls, value: Any) -> Any:
        """``servers: [{name: x, ...}]`` works too; names must be unique."""
        if not isinstance(value, list):
            return value
        out: dict[str, Any] = {}
        for item in value:
            if not isinstance(item, dict) or not item.get("name"):
                raise ValueError("each server in a list needs a 'name'")
            item = dict(item)
            name = str(item.pop("name"))
            if name in out:
                raise ValueError(f"duplicate MCP server name {name!r}")
            out[name] = item
        return out


class Config(BaseModel):
    """Root configuration model for aiui.yaml."""

    schema_version: int = Field(default=1, alias="schemaVersion")
    site: SiteConfig
    style: Literal["docs", "chat", "agents", "playground", "dashboard", "custom", "app"] = "docs"
    layout: Optional[LayoutConfig] = None
    content: Optional[ContentConfig] = None
    components: dict[str, ComponentConfig] = Field(default_factory=dict)
    templates: dict[str, TemplateConfig] = Field(default_factory=dict)
    routes: list[RouteConfig] = Field(default_factory=list)
    chat: Optional[ChatConfig] = None
    auth: Optional[AuthConfig] = None
    widgets: list[InputWidgetConfig] = Field(default_factory=list)
    dashboard: Optional[DashboardConfig] = None
    pages: list[Union[str, dict[str, Any]]] = Field(
        default_factory=list,
        description="Visible built-in page ids and/or declarative block-page definitions",
    )
    extensions: Optional[ExtensionsConfig] = None
    mcp: Optional[McpConfig] = Field(default=None, description="MCP servers and what users may add (docs/features/mcp.md)")
    seo: Optional[SEOConfig] = None
    markdown: Optional[MarkdownConfig] = None
    i18n: Optional[I18nConfig] = None
    a11y: Optional[A11yConfig] = None
    dependencies: Optional[DependenciesConfig] = None
    # Docs site fields
    logo: Optional[LogoConfig] = None
    favicon: Optional[ModeImages] = None
    navigation: Optional[NavigationConfig] = None
    navbar: Optional[NavbarConfig] = None
    footer: Optional[FooterConfig] = None
    banner: Optional[BannerConfig] = None
    search: Optional[SearchConfig] = None
    api: Optional[ApiConfig] = None
    interaction: Optional[InteractionConfig] = None
    styling: Optional[StylingConfig] = None
    redirects: list[RedirectConfig] = Field(
        default_factory=list, description="Moved pages (docs/features/redirects.md)"
    )
    errors: Optional[ErrorsConfig] = None
    integrations: Optional[IntegrationsConfig] = Field(
        default=None, description="Analytics, support chat and cookie consent (docs/features/analytics.md)"
    )
    variables: dict[str, Union[str, int, float, bool]] = Field(
        default_factory=dict,
        description="Values for {{name}} in docs pages (docs/features/writing-docs.md#reusable-snippets-and-variables)",
    )

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("logo", "favicon", mode="before")
    @classmethod
    def _one_image(cls, value: Any) -> Any:
        """``logo: logo.svg`` / ``favicon: icon.svg``: one image for both modes."""
        return {"light": value} if isinstance(value, str) else value

    @field_validator("banner", mode="before")
    @classmethod
    def _banner_text(cls, value: Any) -> Any:
        """``banner: "text"``: the content alone."""
        return {"content": value} if isinstance(value, str) else value


# ── Ask* message family models (issue #16) ──────────────────────────


class Action(BaseModel):
    """Action button model for AskActionMessage."""

    name: str
    label: str
    icon: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class FileResponse(BaseModel):
    """Response model for file uploads."""

    path: str
    mime: str
    size: int
    name: Optional[str] = None

    model_config = ConfigDict(populate_by_name=True)


class ActionResponse(BaseModel):
    """Response model for action selection."""

    action: Action

    model_config = ConfigDict(populate_by_name=True)


class ElementResponse(BaseModel):
    """Response model for element interactions."""

    payload: dict[str, Any]
    return_type: str

    model_config = ConfigDict(populate_by_name=True)
