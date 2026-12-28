"""An MCP server for a built docs site (docs/features/ai-ready-docs.md#mcp-server).

``aiui serve`` and ``aiui dev`` answer the Model Context Protocol's Streamable
HTTP transport at ``/mcp``: JSON-RPC 2.0 over ``POST`` (``initialize``,
``ping``, ``tools/list``, ``tools/call``), stateless, no session id and no
server-to-client stream. Three read-only tools: ``search_docs`` (the build's
``search-index.json``, ranked as the search dialog ranks it,
``src/frontend/src/docs/searchIndex.ts``), ``read_page`` (a page's agent-ready
``.md``) and ``list_pages`` (``llms.txt``); and ``submit_feedback``, which
stores a page vote like the reader's (docs_feedback.py, ``source: agent``)
unless feedback is off or posted to an ``endpoint``.

Discovery: a server card at ``/.well-known/mcp`` (also ``mcp.json`` and
``mcp/server-card.json``), an "MCP server" section appended to ``llms.txt`` and
an ``mcp`` entry added to ``ui-config.json``, which shows the page menu's MCP
items. ``content.docs.mcp: false`` turns it all off (the build writes
``"mcp": false``). A static host serves none of it: it needs the server.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from praisonaiui.__version__ import __version__
from praisonaiui.docs_feedback import MAX_COMMENT, DocsFeedback

#: Newest first; ``initialize`` answers the client's version when it is here.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
ENDPOINT = "/mcp"
CARD_PATHS = ("/.well-known/mcp", "/.well-known/mcp.json", "/.well-known/mcp/server-card.json")
AI_CATALOG_PATH = "/.well-known/ai-catalog.json"
SERVER_JSON_PATH = "/server.json"
LLMS_PATHS = ("/llms.txt", "/.well-known/llms.txt")
MAX_BODY_BYTES = 64 * 1024
MAX_RESULTS = 50

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


def _tool(name: str, title: str, description: str, properties: dict, required: list[str]) -> dict:
    schema = {"type": "object", "properties": properties, **({"required": required} if required else {})}
    return {"name": name, "title": title, "description": description, "inputSchema": schema,
            "annotations": _READ_ONLY}


TOOLS: list[dict[str, Any]] = [
    _tool("search_docs", "Search the docs", "Search these docs. Returns the best matching pages and "
          "sections, each with the path read_page takes, its URL and a snippet.", {
              "query": {"type": "string", "description": "What to look for, in a few words"},
              "limit": {"type": "integer", "minimum": 1, "maximum": MAX_RESULTS, "default": 10,
                        "description": "Most results (default 10)"},
          }, ["query"]),
    _tool("read_page", "Read a docs page", "One page of these docs as Markdown (front matter, "
          "components and links resolved for agents).", {
              "path": {"type": "string", "description": "A page path from search_docs or list_pages "
                       "(/docs/guide/install), or the page's URL"},
          }, ["path"]),
    _tool("list_pages", "List the docs pages", "Every page of these docs by section, with its "
          "description and Markdown URL (llms.txt).", {}, []),
]
#: Listed only when the site stores its own feedback (DocsFeedback.local).
FEEDBACK_TOOL: dict[str, Any] = {
    **_tool("submit_feedback", "Report a docs problem", "Tell the docs owners how a page worked for "
            "you: helpful false when it is wrong, outdated, unclear or missing what you needed (say what "
            "in comment), helpful true when it answered the question.", {
                "path": {"type": "string", "description": "The page's path from search_docs or list_pages "
                         "(/docs/guide/install), or its URL"},
                "helpful": {"type": "boolean", "description": "Whether the page helped"},
                "comment": {"type": "string", "maxLength": MAX_COMMENT,
                            "description": "What is wrong or missing (optional, plain text)"},
            }, ["path", "helpful"]),
    "annotations": {"destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
}

# -- search: a port of docs/searchRank.ts and docs/searchIndex.ts -------------

_STOP = frozenset("a an and are can do does for how i in is it of on or the to what when where why with".split())
_WORD = re.compile(r"[^\W_]+")
K1, B, HEADING_WEIGHT = 1.2, 0.75, 2


def tokenize(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def query_terms(query: str) -> list[str]:
    words = tokenize(query)
    return [w for w in words if w not in _STOP] or words


def stem(word: str) -> str:
    w = word
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 5 and w.endswith("ing"):
        w = w[:-3]
    elif len(w) > 4 and w.endswith("ed"):
        w = w[:-2]
    elif len(w) > 4 and re.search(r"(?:s|x|z|ch|sh)es$", w):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    return w[:-1] if len(w) > 3 and w.endswith("e") else w


def _one_edit(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < len(a) and i < len(b) and a[i] == b[i]:
        i += 1
    if i == len(a) == len(b):
        return True
    if len(a) == len(b):
        swap = i + 1 < len(a) and a[i] == b[i + 1] and a[i + 1] == b[i] and a[i + 2 :] == b[i + 2 :]
        return a[i + 1 :] == b[i + 1 :] or swap
    return a[i + 1 :] == b[i:] if len(a) > len(b) else a[i:] == b[i + 1 :]


def term_match(term: str, word: str) -> float:
    """1 for the same stem, 0.7 for a prefix, 0.5 for one typo (5+ letters), else 0."""
    if term == word or stem(term) == stem(word):
        return 1.0
    if len(term) >= 2 and word.startswith(term):
        return 0.7
    if len(term) >= 5 and len(word) >= 4 and _one_edit(term, word):
        return 0.5
    return 0.0


def _best(term: str, words: list[str]) -> float:
    return max((term_match(term, w) for w in words), default=0.0)


def _title_score(title: str, terms: list[str], keywords: list[str]) -> float:
    t, title_words = title.lower(), tokenize(title)
    keyword_words = [w for k in keywords for w in tokenize(k)]
    total = 0.0
    for w in terms:
        if t.startswith(w):
            total += 1
        elif re.search(rf"(?:^|[\W_]){re.escape(w)}", t):
            total += 0.8
        elif w in t or _best(w, keyword_words) >= 0.7:
            total += 0.6
        elif m := _best(w, title_words):
            total += 0.5 * m
        else:
            return 0.0
    return total / len(terms)


def prepare(index: dict) -> tuple[list, dict, float]:
    """Every section as a BM25 document, and the inverted index (word -> section -> count)."""
    docs: list[tuple[dict, dict, int, list[str]]] = []
    postings: dict[str, dict[int, int]] = {}
    total = 0
    for page in index.get("pages", []):
        for sec in page.get("s", []):
            head = tokenize(sec.get("h", ""))
            words = head * HEADING_WEIGHT + tokenize(sec.get("x", ""))
            for w in words:
                counts = postings.setdefault(w, {})
                counts[len(docs)] = counts.get(len(docs), 0) + 1
            docs.append((page, sec, len(words), head))
            total += len(words)
    return docs, postings, (total / max(1, len(docs))) or 1


def _bm25(prepared: tuple[list, dict, float], terms: list[str]) -> dict[int, float]:
    """Sections that match every term, with their summed score (best matching word per term)."""
    docs, postings, avg = prepared
    per_term = []
    for term in terms:
        out: dict[int, float] = {}
        for word, counts in postings.items():
            match = term_match(term, word)
            if not match:
                continue
            idf = math.log(1 + (len(docs) - len(counts) + 0.5) / (len(counts) + 0.5))
            for i, tf in counts.items():
                score = match * idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * docs[i][2] / avg))
                out[i] = max(out.get(i, 0.0), score)
        per_term.append(out)
    first, *rest = per_term
    return {i: s + sum(r[i] for r in rest) for i, s in first.items() if all(i in r for r in rest)}


def _snippet(text: str, terms: list[str], width: int = 200) -> str:
    if len(text) <= width:
        return text
    hits = (m.start() for m in _WORD.finditer(text) if any(term_match(t, m.group().lower()) for t in terms))
    start = max(0, next(hits, 0) - width // 3)
    if start > 0:
        start = text.find(" ", start) + 1 or start
    end = min(len(text), start + width)
    if end < len(text) and (space := text.rfind(" ", 0, end + 1)) > start:
        end = space
    return ("… " if start else "") + text[start:end] + (" …" if end < len(text) else "")


def search(index: dict, query: str, limit: int = 10, prepared: Optional[tuple] = None,
           keep: Optional[Callable[[str], bool]] = None) -> list[dict]:
    """Pages whose title matches first, then sections whose heading holds every word, then text.
    ``keep(route)``: only the pages a signed-in reader may read (docs_auth.py)."""
    terms = query_terms(query)
    if not terms:
        return []
    inner = lambda x: x / (x + 1)  # noqa: E731 - a score inside its tier, below 1
    out, titled = [], set()
    for page in index.get("pages", []):
        s = _title_score(page["t"], terms, page.get("k", []))
        if s > 0:
            titled.add(page["p"])
            out.append({"title": page["t"], "heading": "", "anchor": "", "path": page["p"],
                        "snippet": page.get("d", ""), "score": 3 + inner(2 * s * page.get("b", 1))})
    prepared = prepared or prepare(index)
    for i, score in _bm25(prepared, terms).items():
        page, sec, _, head = prepared[0][i]
        in_heading = bool(sec["h"]) and all(_best(t, head) > 0 for t in terms)
        if not in_heading and not sec["h"] and page["p"] in titled:
            continue
        out.append({"title": page["t"], "heading": sec["h"], "anchor": sec["a"], "path": page["p"],
                    "snippet": _snippet(sec["x"], terms),
                    "score": (2 if in_heading else 1) + inner(score * page.get("b", 1))})
    out.sort(key=lambda r: -r["score"])
    out = [r for r in out if keep(r["path"])] if keep else out
    results, seen = [], set()
    for r in out:
        if (r["path"], r["anchor"]) not in seen:
            seen.add((r["path"], r["anchor"]))
            results.append(r)
    return results[:limit]


# -- the server ---------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "docs"


def _result(rid: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


class DocsMcp:
    """The MCP endpoint, server card and discovery entries of one built site (``root``)."""

    def __init__(self, root: Path, base: str = "", origins: Optional[list[str]] = None,
                 feedback: Optional[DocsFeedback] = None):
        self.root, self.base, self.origins = root.resolve(), base, list(origins or [])
        self._cache: dict[str, tuple[int, Any]] = {}
        # The site's feedback endpoint: the tool shares its store, rate limit and caps.
        self.feedback = feedback if feedback and feedback.local else None
        self.tools = TOOLS + [FEEDBACK_TOOL] if self.feedback else TOOLS
        #: Other entries the served ui-config.json carries (Ask AI, docs_assistant.py).
        self.extra_config: dict[str, Any] = {}

    @classmethod
    def for_site(cls, root: Path, base: str = "", origins: Optional[list[str]] = None,
                 feedback: Optional[DocsFeedback] = None) -> Optional[DocsMcp]:
        """The server for a docs build (it has ``docs-nav.json``), unless ``content.docs.mcp: false``.
        With the site's ``feedback`` endpoint it also lists ``submit_feedback``."""
        try:
            config = json.loads((root / "ui-config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            config = {}
        if not (root / "docs-nav.json").is_file() or (isinstance(config, dict) and config.get("mcp") is False):
            return None
        return cls(root, base, origins, feedback)

    def _load(self, name: str) -> Any:
        """A file of the build (JSON parsed), re-read when it changes (``aiui serve --watch``)."""
        path = self.root / name
        try:
            stamp = path.stat().st_mtime_ns
            hit = self._cache.get(name)
            if hit and hit[0] == stamp:
                return hit[1]
            data: Any = path.read_text(encoding="utf-8")
            if name.endswith(".json"):
                data = json.loads(data)
        except (OSError, ValueError):
            return None
        if name == "search-index.json":
            data = (data, prepare(data)) if isinstance(data, dict) else None
        self._cache[name] = (stamp, data)
        return data

    def server_info(self) -> dict:
        site = (self._load("ui-config.json") or {}).get("site") or {}
        title = site.get("title") or "Docs"
        return {"name": _slug(title), "title": title, "version": __version__}

    def instructions(self) -> str:
        text = (f"{'Access' if self.feedback else 'Read-only access'} to the {self.server_info()['title']} "
                "documentation. search_docs finds pages and sections, read_page returns one page as Markdown, "
                "list_pages lists every page.")
        return text + (" submit_feedback tells the docs owners a page is wrong, outdated, unclear or missing "
                       "something." if self.feedback else "")

    def card(self, site_url: str) -> dict:
        """The server card ``/.well-known/mcp`` and ``/.well-known/mcp/server-card.json`` serve."""
        from praisonaiui.compiler.access import ACCESS_FILE

        info = self.server_info()
        endpoint_url = site_url + ENDPOINT
        auth_required = (self.root / ACCESS_FILE).is_file()
        return {
            "$schema": "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json",
            **info,
            "description": f"Search and read the {info['title']} documentation.",
            "websiteUrl": site_url + "/",
            "protocolVersion": PROTOCOL_VERSIONS[0],
            "serverInfo": info,
            "transport": {"type": "streamable-http", "url": endpoint_url},
            "remotes": [
                {
                    "type": "streamable-http",
                    "url": endpoint_url,
                    "supportedProtocolVersions": list(PROTOCOL_VERSIONS),
                }
            ],
            "capabilities": {"tools": {"listChanged": False}},
            "authentication": {"required": auth_required},
            "instructions": self.instructions(),
            "tools": self.tools,
        }

    def ai_catalog(self, site_url: str) -> dict:
        """Domain-level AI catalog ``/.well-known/ai-catalog.json`` (specVersion 1.0)."""
        info = self.server_info()
        host = urlsplit(site_url).netloc or "localhost"
        return {
            "specVersion": "1.0",
            "entries": [
                {
                    "identifier": f"urn:air:{host}:mcp:{info['name']}",
                    "type": "application/mcp-server-card+json",
                    "url": site_url + "/.well-known/mcp/server-card.json",
                }
            ],
        }

    def registry_server(self, site_url: str) -> dict:
        """MCP registry metadata served at ``/server.json``."""
        info = self.server_info()
        host = urlsplit(site_url).netloc or "localhost"
        return {
            "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
            "name": f"{host}/{info['name']}",
            "title": f"{info['title']} Docs MCP",
            "description": f"Search and read the {info['title']} documentation.",
            "version": info["version"],
            "websiteUrl": site_url + "/",
            "remotes": [{"type": "streamable-http", "url": site_url + ENDPOINT}],
        }

    def _page(self, path: str) -> Optional[tuple[str, Path]]:
        """A page's route (``/docs/guide/install``) and agent-ready ``.md`` file, from its path or URL."""
        from praisonaiui.compiler.agent_markdown import page_md_path

        rel = urlsplit(path.strip()).path
        if self.base and (rel == self.base or rel.startswith(self.base + "/")):
            rel = rel[len(self.base) :]
        rel = rel.strip("/").removesuffix(".md").removesuffix(".source").removesuffix(".html").strip("/")
        docs = ((self._load("ui-config.json") or {}).get("site") or {}).get("routeBaseDocs") or "/docs"
        for candidate in (page_md_path("/" + rel, docs), f"/{rel}/index.md"):
            file = (self.root / candidate.lstrip("/")).resolve()
            if file.is_relative_to(self.root) and file.suffix == ".md" and file.is_file():
                return "/" + rel, file
        return None

    def page_markdown(self, path: str) -> Optional[str]:
        """A page's agent-ready Markdown, from its path or URL (``None`` when there is no such page)."""
        page = self._page(path)
        return page[1].read_text(encoding="utf-8") if page else None

    def _submit_feedback(self, args: dict, client: str, view: Any = None) -> tuple[str, bool]:
        path, helpful = args.get("path"), args.get("helpful")
        if not isinstance(path, str) or not path.strip():
            return "submit_feedback needs the page's path, e.g. /docs/guide/install.", True
        if not isinstance(helpful, bool):
            return "helpful must be true or false.", True
        page = self._page(path)
        if not page or (view and not view.can(page[0])):
            return f"No page at {path}; search_docs or list_pages give page paths.", True
        assert self.feedback
        saved = self.feedback.submit({"path": page[0], "value": 1 if helpful else -1,
                                      "comment": args.get("comment")}, client)
        if isinstance(saved, str):
            return saved, True
        return f"Thanks: your feedback on {page[0]} is saved for the docs owners.", False

    def call_tool(self, name: str, args: dict, site_url: str, client: str = "?",
                  view: Any = None) -> tuple[str, bool]:
        """Run a tool: its text and whether it is an error the model should see.
        ``view``: on a site with sign-in, the pages this reader may read (docs_auth.View)."""
        if name == "submit_feedback":
            return self._submit_feedback(args, client, view)
        if name == "list_pages":
            text = self._load("llms.txt")
            text = view.llms(text) if view and text else text
            return (text, False) if text else ("This site publishes no page list.", True)
        if name == "read_page":
            path = args.get("path")
            if not isinstance(path, str) or not path.strip():
                return "read_page needs a path, e.g. /docs/guide/install.", True
            page = self._page(path)
            text = page[1].read_text(encoding="utf-8") if page and (not view or view.can(page[0])) else None
            return (text, False) if text is not None else (f"No page at {path}; search_docs or list_pages give page paths.", True)
        query, limit = args.get("query"), args.get("limit", 10)
        if not isinstance(query, str) or not query.strip():
            return "search_docs needs a query.", True
        if not isinstance(limit, int) or isinstance(limit, bool):
            return "limit must be a whole number.", True
        loaded = self._load("search-index.json")
        if not loaded:
            return "This site has no search index; list_pages lists every page.", True
        hits = search(loaded[0], query, min(max(limit, 1), MAX_RESULTS), loaded[1], view.can if view else None)
        if not hits:
            return f"No pages match {query!r}. Try other words, or list_pages.", False
        lines = []
        for n, r in enumerate(hits, 1):
            link = r["path"] + (f"#{r['anchor']}" if r["anchor"] else "")
            lines.append(f"{n}. {r['title']}" + (f" > {r['heading']}" if r["heading"] else ""))
            lines.append(f"   path: {link}\n   url: {site_url}{link}")
            lines += [f"   {r['snippet']}"] if r["snippet"] else []
        return "\n".join(lines) + "\n\nread_page(path) returns a page as Markdown.", False

    def answer(self, msg: Any, site_url: str, client: str = "?", view: Any = None) -> Optional[dict]:
        """The JSON-RPC reply to one message; ``None`` for a notification or a response."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _error(None, -32600, "Invalid Request: one JSON-RPC 2.0 message per POST")
        if "method" not in msg or "id" not in msg:
            return None
        rid, method, params = msg["id"], msg["method"], msg.get("params") or {}
        if not isinstance(params, dict):
            return _error(rid, -32602, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            return _result(rid, {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": self.server_info(),
                "instructions": self.instructions(),
            })
        if method == "ping":
            return _result(rid, {})
        if method == "tools/list":
            return _result(rid, {"tools": self.tools})
        if method == "tools/call":
            name, args = params.get("name"), params.get("arguments") or {}
            if name not in {t["name"] for t in self.tools}:
                return _error(rid, -32602, f"Unknown tool: {name}")
            text, failed = self.call_tool(name, args if isinstance(args, dict) else {}, site_url, client, view)
            return _result(rid, {"content": [{"type": "text", "text": text}], "isError": failed})
        return _error(rid, -32601, f"Method not found: {method}")

    # -- HTTP -------------------------------------------------------------

    def _site_url(self, scope: dict) -> str:
        from praisonaiui.http_guard import header

        host = header(scope, b"host") or "localhost"
        return f"{scope.get('scheme', 'http')}://{host}{self.base}"

    async def serve(self, scope: dict, receive, send) -> bool:
        """Answer the MCP and discovery paths; ``False`` for any other request."""
        from starlette.responses import JSONResponse, PlainTextResponse, Response

        from praisonaiui import http_guard as hg

        path, method = scope.get("path", "/"), scope.get("method", "GET")
        if path not in (ENDPOINT, *CARD_PATHS, AI_CATALOG_PATH, SERVER_JSON_PATH, *LLMS_PATHS, "/ui-config.json"):
            return False
        no_cache = {"Cache-Control": "no-cache"}
        response: Response

        def _problem(status: int, code: str, title: str, detail: str, resolution: str, extra: dict | None = None) -> Response:
            return JSONResponse(
                {"type": f"https://httpstatuses.io/{status}", "title": title, "status": status,
                 "code": code, "detail": detail, "resolution": resolution},
                status_code=status,
                media_type="application/problem+json; charset=utf-8",
                headers={**no_cache, **(extra or {})},
            )

        if not hg.host_allowed(scope, hg.configured_hosts()):  # DNS rebinding
            response = _problem(400, "host_not_allowed", "Bad Request", "Host not allowed.", "Send a valid Host header.")
        elif path == ENDPOINT:
            if method != "POST":
                response = _problem(405, "method_not_allowed", "Method Not Allowed", "MCP endpoint requires POST.", "Send a JSON-RPC 2.0 POST request to /mcp.", {"Allow": "POST"})
            elif not hg.origin_allowed(scope, hg.configured_origins() + self.origins):
                response = _problem(403, "origin_not_allowed", "Forbidden", "Origin not allowed.", "Use an allowed Origin header or omit Origin for non-browser clients.")
            elif hg.header(scope, b"mcp-protocol-version") not in ("", *PROTOCOL_VERSIONS):
                response = _problem(400, "unsupported_protocol_version", "Bad Request", "Unsupported MCP-Protocol-Version.", f"Use one of: {', '.join(PROTOCOL_VERSIONS)}.")
            elif not hg.header(scope, b"content-type").lower().startswith("application/json"):
                response = _problem(415, "unsupported_media_type", "Unsupported Media Type", "Send application/json.", "Set Content-Type: application/json.")
            else:
                body = b""
                while True:
                    message = await receive()
                    body += message.get("body", b"")
                    if message["type"] == "http.disconnect" or not message.get("more_body") or len(body) > MAX_BODY_BYTES:
                        break
                if len(body) > MAX_BODY_BYTES:
                    response = _problem(413, "payload_too_large", "Payload Too Large", "Request exceeds maximum allowed size.", f"Keep JSON-RPC payloads under {MAX_BODY_BYTES} bytes.")
                else:
                    try:
                        msg = json.loads(body)
                    except ValueError:
                        response = JSONResponse(_error(None, -32700, "Parse error"), status_code=400)
                    else:
                        client = (scope.get("client") or ("?",))[0]
                        from praisonaiui.docs_auth import view

                        reply = self.answer(msg, self._site_url(scope), client, view(scope))
                        response = JSONResponse(reply) if reply else Response(status_code=202)
        elif method not in ("GET", "HEAD"):
            return False
        elif path in CARD_PATHS:
            media = "application/mcp-server-card+json; charset=utf-8" if path.endswith("server-card.json") else "application/json"
            response = JSONResponse(self.card(self._site_url(scope)), headers=no_cache, media_type=media)
        elif path == AI_CATALOG_PATH:
            response = JSONResponse(self.ai_catalog(self._site_url(scope)), headers=no_cache)
        elif path == SERVER_JSON_PATH:
            response = JSONResponse(self.registry_server(self._site_url(scope)), headers=no_cache)
        elif path == "/ui-config.json":
            config = self._load("ui-config.json")
            if not isinstance(config, dict):
                return False
            mcp = {"url": ENDPOINT, "name": self.server_info()["name"]}
            response = JSONResponse({**config, "mcp": mcp, **self.extra_config}, headers=no_cache)
        else:
            text = self._load(path.lstrip("/"))
            if text is None:
                return False
            url = self._site_url(scope) + ENDPOINT
            title = self.server_info()["title"]
            text = (f"{text.rstrip()}\n\n## MCP server\n\n- [{title} MCP server]({url}): search and read "
                    f"these docs from an AI tool (Streamable HTTP{'' if self.feedback else ', read-only'})\n")
            response = PlainTextResponse(text, headers=no_cache)
        await response(scope, receive, send)
        return True
