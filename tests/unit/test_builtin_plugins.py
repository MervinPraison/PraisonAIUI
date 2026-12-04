"""First-party plugins (``praisonaiui.builtin``).

The built-in pages are plugin records read through ``PluginRegistry``. These
tests pin the default output to a snapshot captured before the change, and
cover what the records add: a built-in can be switched off by policy.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import praisonaiui as aiui
import praisonaiui.config_store as config_store
import praisonaiui.server as srv
from praisonaiui.builtin import BUILTIN_PLUGINS, BuiltinPlugin, page, register_builtin_plugins
from praisonaiui.plugin_registry import (
    ExtensionPolicy,
    PageSpec,
    PluginRegistry,
    get_plugin_registry,
    set_extensions,
)

SNAPSHOT = json.loads(
    (Path(__file__).parent / "fixtures" / "builtin_pages_snapshot.json").read_text(encoding="utf-8")
)
BUILTIN_IDS = SNAPSHOT["insertion_order"]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """Fresh server state and a private data dir / config store per test."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AIUI_DATA_DIR", str(data))
    monkeypatch.delenv("AIUI_TEMPLATES_DIR", raising=False)
    monkeypatch.setattr(config_store, "_config_store", None)
    config_store.init_config_store(data / "config.yaml")
    srv.reset_state()
    # The snapshots here are the legacy dashboard's (app is the default
    # since 2026-11-22): _client() asks for it; a test about the app shell
    # sets style app itself.
    yield data
    srv.reset_state()


def _client(**cfg) -> TestClient:
    if srv.get_style() is None:  # also after a reset_state() inside a test
        srv.set_style("dashboard")
    return TestClient(srv.create_app(config=cfg or None))


def _wire(entries: list[dict]) -> list[str]:
    """Serialize like the JSON response does, so key order is compared too."""
    return [json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in entries]


def _api_pages(client: TestClient) -> list[dict]:
    return client.get("/api/pages").json()["pages"]


def _manifest_pages(client: TestClient) -> list[dict]:
    return client.get("/api/shell/manifest").json()["pages"]


#: Built-in pages whose shell ``layout`` comes from ``PageSpec.shell_layout``.
SHELL_ONLY_LAYOUT = {"code-studio", "runs", "work", "inbox", "replay"}


def _without_shell_presentation(entry: dict) -> dict:
    """A manifest row minus what only the app shell reads (navIcon, pageType, shell layout)."""
    out = {k: v for k, v in entry.items() if k not in ("navIcon", "pageType")}
    if out["id"] in SHELL_ONLY_LAYOUT:
        out.pop("layout", None)
    return out


def _builtin_only(pages: list[dict]) -> list[dict]:
    # Dashboard-plugin folders (bundled or in the user's home) add pages too;
    # theirs carry no api_endpoint.
    return [p for p in pages if p["id"] in BUILTIN_IDS and "api_endpoint" in p]


# ── the catalog ──────────────────────────────────────────────────────


def test_catalog_holds_the_38_pages_once_each():
    ids = [spec.id for plugin in BUILTIN_PLUGINS for spec in plugin.pages()]
    assert ids == BUILTIN_IDS
    assert len(ids) == len(set(ids)) == 38
    names = [p.name for p in BUILTIN_PLUGINS]
    assert len(names) == len(set(names))
    for plugin in BUILTIN_PLUGINS:
        for spec in plugin.pages():
            assert isinstance(spec, PageSpec)
            assert spec.source == "builtin"
            # Only the React chat is native; every other page is legacy-hosted.
            assert spec.kind == ("native" if spec.id == "chat" else "legacy"), spec.id


def test_records_are_trusted_first_party_and_separate_from_third_party():
    reg = get_plugin_registry()
    register_builtin_plugins(reg)
    register_builtin_plugins(reg)  # idempotent
    recs = reg.builtin_records()
    assert [r.name for r in recs] == [f"builtin.{p.name}" for p in BUILTIN_PLUGINS]
    assert {r.origin for r in recs} == {"builtin"}
    # A record that only serves layouts (``for_layouts``) is off until one of
    # them is on offer; opt-in records (``default_enabled=False``) stay off
    # until explicitly enabled. Every other record is on.
    assert {r.name: (r.status, r.reason) for r in recs} == {
        f"builtin.{p.name}": (
            ("disabled", "opt-in (enable via extensions.enabled)")
            if not p.default_enabled
            else ("disabled", "no layout needs it")
            if p.for_layouts
            else ("ok", None)
        )
        for p in BUILTIN_PLUGINS
    }
    assert any(p.for_layouts for p in BUILTIN_PLUGINS)
    assert not any(r.autoloaded for r in recs)  # trusted, like register_plugin()
    assert all(r.version == aiui.__version__ and r.dist == "praisonaiui" for r in recs)
    # Third-party-facing queries are unchanged: no built-in leaks into them.
    assert reg.discover() == [] and reg.active() == []
    assert reg.pages() == [] and reg.pages(restricted=True) == []
    assert reg.records_for_manifest(restricted=False) == []
    assert [s.id for s in reg.pages(origin="builtin")] == BUILTIN_IDS
    assert [s.id for s in reg.pages(origin="all")] == BUILTIN_IDS
    assert reg.records("all") == recs and reg.records("third-party") == []


def test_reset_clears_builtins_and_create_app_restores_them():
    reg = get_plugin_registry()
    register_builtin_plugins(reg)
    reg.reset()
    assert reg.builtin_records() == []
    _client()
    assert len(reg.builtin_records()) == len(BUILTIN_PLUGINS)


# ── default output is unchanged ──────────────────────────────────────


@pytest.mark.parametrize("style", ["dashboard", "app"])
def test_default_pages_match_the_pre_change_snapshot(style):
    srv.set_style(style)
    client = _client()
    assert list(srv._pages) == BUILTIN_IDS
    assert _wire(_builtin_only(_api_pages(client))) == _wire(SNAPSHOT["api_pages"])
    builtin = [p for p in _manifest_pages(client) if p["source"] == "builtin"]
    assert _wire([_without_shell_presentation(p) for p in builtin]) == _wire(
        SNAPSHOT["manifest_pages"]
    )
    # No plugin record shows up where only third-party plugins were listed.
    assert client.get("/api/shell/manifest").json()["plugins"] == []
    assert client.get("/api/plugins").content == b'{"plugins":[]}'


#: The lucide icon each built-in page had in the shell's former page-id map
#: (src/frontend/src/shell/icons.ts ICON_BY_PAGE_ID), by lucide name.
NAV_ICONS = {
    "chat": "message-square",
    "chat-canvas": "columns-2",
    "channels": "radio",
    "inbox": "inbox",
    "canvas": "panels-top-left",
    "agents": "bot",
    "skills": "zap",
    "marketplace": "store",
    "mcp": "plug",
    "memory": "brain",
    "knowledge": "book-open",
    "cron": "clock",
    "guardrails": "shield-check",
    "work": "layout-dashboard",
    "jobs-board": "columns-3",
    "kanban": "square-kanban",
    "overview": "gauge",
    "sessions": "messages-square",
    "replay": "rotate-ccw",
    "runs": "activity",
    "usage": "chart-column",
    "feedback": "message-square",
    "jobs": "list-checks",
    "approvals": "shield-check",
    "api": "braces",
    "nodes": "server",
    "eval": "clipboard-check",
    "training": "flask-conical",
    "code-studio": "code",
    "inspector": "bug",
    "config": "settings",
    "auth": "key-round",
    "security": "lock",
    "logs": "scroll-text",
    "debug": "bug",
    "telemetry": "activity",
    "traces": "activity",
    "theme-picker": "settings",
}


@pytest.mark.parametrize("style", ["dashboard", "app"])
def test_manifest_gives_every_builtin_its_nav_icon_and_api_pages_none(style):
    srv.set_style(style)
    client = _client()
    manifest = _manifest_pages(client)
    icons = {p["id"]: p.get("navIcon") for p in manifest if p["source"] == "builtin"}
    assert icons == NAV_ICONS
    for row in _api_pages(client):
        assert "navIcon" not in row and "nav_icon" not in row


def test_full_bleed_builtins_carry_the_layout_in_the_manifest_only():
    srv.set_style("app")
    client = _client()
    layouts = {p["id"]: p.get("layout") for p in _manifest_pages(client)}
    full_bleed = {i for i, v in layouts.items() if v == "full-bleed"}
    # The three-pane legacy views (runs, work, inbox, replay) fill the shell's
    # content area too; the dashboard sizes them itself, so /api/pages has no layout.
    assert full_bleed == {"chat", "chat-canvas", "code-studio", "runs", "work", "inbox", "replay"}
    api = {p["id"]: p for p in _api_pages(client)}
    for pid in ("code-studio", "runs", "work", "inbox", "replay"):
        assert "layout" not in api[pid], pid
    assert api["chat"]["layout"] == "full-bleed"


def test_app_page_under_a_builtin_id_keeps_its_own_icon_and_layout():
    aiui.register_page("code-studio", title="Mine", icon="🔥", group="Custom")
    client = _client()
    entry = next(p for p in _manifest_pages(client) if p["id"] == "code-studio")
    assert entry["source"] == "app" and entry["icon"] == "🔥"
    assert "navIcon" not in entry and "layout" not in entry


def test_manifest_nav_groups_default_and_override():
    from praisonaiui.builtin.catalog import NAV_GROUPS

    client = _client()
    assert client.get("/api/shell/manifest").json()["layout"]["groups"] == NAV_GROUPS
    srv.set_dashboard(groups={"folded": [], "order": ["Control", "Agent"]})
    groups = client.get("/api/shell/manifest").json()["layout"]["groups"]
    assert groups == {"order": ["Control", "Agent"], "last": "Settings", "folded": []}


def test_api_plugins_can_list_builtins_on_request():
    client = _client()
    listed = client.get("/api/plugins?origin=builtin").json()["plugins"]
    assert [p["name"] for p in listed] == [f"builtin.{p.name}" for p in BUILTIN_PLUGINS]
    assert {p["origin"] for p in listed} == {"builtin"}
    gated = {f"builtin.{p.name}" for p in BUILTIN_PLUGINS if p.for_layouts}
    opt_in = {f"builtin.{p.name}" for p in BUILTIN_PLUGINS if not p.default_enabled}
    assert {p["name"]: (p["status"], p.get("reason")) for p in listed} == {
        p["name"]: (
            ("disabled", "opt-in (enable via extensions.enabled)")
            if p["name"] in opt_in
            else ("disabled", "no layout needs it")
            if p["name"] in gated
            else ("ok", None)
        )
        for p in listed
    }
    assert client.get("/api/plugins?origin=all").json()["plugins"] == listed


# ── disabling a built-in ─────────────────────────────────────────────


def _assert_gone(client: TestClient, *gone: str) -> None:
    api_ids = [p["id"] for p in _builtin_only(_api_pages(client))]
    manifest_ids = [p["id"] for p in _manifest_pages(client) if p["source"] == "builtin"]
    expected = sorted(i for i in BUILTIN_IDS if i not in gone)
    assert sorted(api_ids) == expected
    assert sorted(manifest_ids) == expected
    # Every remaining page is exactly what it was.
    kept = [e for e in SNAPSHOT["api_pages"] if e["id"] not in gone]
    assert _wire(_builtin_only(_api_pages(client))) == _wire(kept)


def test_set_extensions_disables_a_builtin_page():
    set_extensions(disabled=["builtin.training"])
    client = _client()
    _assert_gone(client, "training")
    status = {p["name"]: p["status"] for p in client.get("/api/plugins?origin=builtin").json()["plugins"]}
    assert status["builtin.training"] == "disabled" and status["builtin.logs"] == "ok"


def test_disabling_a_multi_page_builtin_removes_all_its_pages():
    set_extensions(disabled=["builtin.work"])
    client = _client()
    _assert_gone(client, "work", "jobs-board", "kanban")
    # The bundled dashboard-plugins/kanban folder belongs to builtin.work: it
    # must not put the Kanban page straight back, in any of the three places
    # the dashboard reads it from.
    assert "kanban" not in {p["id"] for p in _api_pages(client)}
    assert "kanban" not in {p["id"] for p in _manifest_pages(client)}
    folders = {p["name"] for p in client.get("/api/dashboard/plugins").json()["plugins"]}
    assert "kanban" not in folders and "sample-board" in folders
    assert client.get("/dashboard-plugins/kanban/index.js").status_code == 404


def test_bundled_folders_are_untouched_by_default_and_by_other_disables():
    assert "kanban" in {
        p["name"] for p in _client().get("/api/dashboard/plugins").json()["plugins"]
    }
    srv.reset_state()
    set_extensions(disabled=["builtin.logs"])
    client = _client()
    assert "kanban" in {p["name"] for p in client.get("/api/dashboard/plugins").json()["plugins"]}
    assert client.get("/dashboard-plugins/kanban/index.js").status_code == 200


def test_user_folder_named_like_a_bundled_one_survives_the_disable(tmp_path):
    mine = tmp_path / "plugins" / "kanban"
    mine.mkdir(parents=True)
    (mine / "manifest.json").write_text('{"name": "kanban", "label": "My Board"}', encoding="utf-8")
    (mine / "index.js").write_text("// mine", encoding="utf-8")
    import praisonaiui.dashboard_plugins as dp

    # Same search order as a home-dir install: the user's folder comes first.
    real = dp._plugin_search_dirs
    dp._plugin_search_dirs = lambda extra=None: [tmp_path / "plugins", *real(extra)]
    try:
        set_extensions(disabled=["builtin.work"])
        client = _client()
        listed = {p["name"]: p for p in client.get("/api/dashboard/plugins").json()["plugins"]}
        assert listed["kanban"]["label"] == "My Board"
        assert client.get("/dashboard-plugins/kanban/index.js").text == "// mine"
    finally:
        dp._plugin_search_dirs = real


def test_yaml_plugin_dir_folders_survive_a_builtin_disable(_isolated, tmp_path):
    # The shell manifest also reads folders from the YAML dashboard.pluginDirs;
    # dropping the owned bundled folder must not drop those.
    extra = tmp_path / "yaml-plugins"
    mine = extra / "my-board"
    mine.mkdir(parents=True)
    (mine / "manifest.json").write_text(
        '{"name": "my-board", "label": "My Board", "tab": {"path": "/my-board"}}', encoding="utf-8"
    )
    (mine / "index.js").write_text("// mine", encoding="utf-8")
    (_isolated / "config.yaml").write_text(
        f"dashboard:\n  pluginDirs:\n    - {extra}\n", encoding="utf-8"
    )
    config_store._config_store = None
    srv.set_style("app")
    set_extensions(disabled=["builtin.work"])
    ids = {p["id"] for p in _manifest_pages(_client())}
    assert "my-board" in ids and "kanban" not in ids


@pytest.mark.parametrize("spelling",["builtin.logs", "builtin-logs", "builtin:logs", "Builtin.Logs"])
def test_yaml_config_disables_a_builtin(spelling):
    _assert_gone(_client(extensions={"disabled": [spelling]}), "logs")


def test_data_dir_config_yaml_disables_a_builtin(_isolated):
    (_isolated / "config.yaml").write_text(
        "extensions:\n  disabled:\n    - builtin.code-studio\n", encoding="utf-8"
    )
    config_store._config_store = None
    _assert_gone(_client(), "code-studio")


def test_bare_page_id_does_not_disable_a_builtin():
    # "logs" is a third-party plugin name; built-ins need the builtin. prefix.
    _assert_gone(_client(extensions={"disabled": ["logs"]}))


def test_enabled_allowlist_only_restricts_third_party_plugins():
    set_extensions(enabled=["some-plugin"])
    _assert_gone(_client())
    assert ExtensionPolicy(enabled=["x"]).allows_builtin("builtin.chat")
    assert not ExtensionPolicy(disabled=["builtin.chat"]).allows_builtin("builtin.chat")


def test_unknown_builtin_name_warns(caplog):
    with caplog.at_level(logging.WARNING, logger="praisonaiui.server"):
        _assert_gone(_client(extensions={"disabled": ["builtin.nope", "builtin.logs"]}), "logs")
    messages = [r.getMessage() for r in caplog.records]
    assert any("builtin.nope" in m for m in messages)
    assert not any("builtin.logs" in m for m in messages)


def test_policy_change_between_apps_drops_the_stale_page():
    client = _client()
    assert "training" in {p["id"] for p in _api_pages(client)}
    get_plugin_registry().set_policy(ExtensionPolicy(disabled=["builtin.training"]))
    _assert_gone(_client(), "training")
    get_plugin_registry().set_policy(ExtensionPolicy())
    _assert_gone(_client())


def test_disabled_builtin_does_not_build_its_pages():
    calls = []

    def _pages():
        calls.append(1)
        return (page("lazy-page", "Lazy", "L", "Control", "built on demand", 5),)

    reg = get_plugin_registry()
    reg.register_builtin(BuiltinPlugin("lazy", "test", _pages))
    set_extensions(disabled=["builtin.lazy"])
    client = _client()
    assert calls == []
    assert "lazy-page" not in {p["id"] for p in _api_pages(client)}


# ── existing page APIs keep working on top ───────────────────────────


def test_app_page_survives_disabling_the_builtin_with_the_same_id():
    aiui.register_page("training", title="My Training", icon="T", group="Custom")
    set_extensions(disabled=["builtin.training"])
    client = _client()
    mine = next(p for p in _api_pages(client) if p["id"] == "training")
    assert mine["title"] == "My Training"
    entry = next(p for p in _manifest_pages(client) if p["id"] == "training")
    assert entry["source"] == "app"


def test_register_page_still_overrides_a_builtin():
    aiui.register_page("logs", title="My Logs", icon="L", group="Custom")
    client = _client()
    assert next(p for p in _api_pages(client) if p["id"] == "logs")["title"] == "My Logs"
    sources = {p["id"]: p["source"] for p in _manifest_pages(client)}
    assert sources["logs"] == "app"
    # the built-in row is replaced, the rest untouched
    assert sorted(i for i, s in sources.items() if s == "builtin") == sorted(
        i for i in BUILTIN_IDS if i != "logs"
    )


def test_set_pages_whitelist_and_policy_compose():
    aiui.set_pages(["chat", "training", "logs"])
    set_extensions(disabled=["builtin.training"])
    client = _client()
    assert sorted(p["id"] for p in _builtin_only(_api_pages(client))) == ["chat", "logs"]


def test_set_pages_hides_one_page_of_a_multi_page_builtin():
    aiui.set_pages([i for i in BUILTIN_IDS if i != "jobs-board"])
    _assert_gone(_client(), "jobs-board")  # only the one page, not all of builtin.work


def test_remove_page_and_custom_js_still_work(tmp_path):
    js = tmp_path / "custom.js"
    js.write_text("window.__mine = 1;", encoding="utf-8")
    aiui.set_custom_js(js)
    client = _client()
    srv.remove_page("debug")
    assert "debug" not in {p["id"] for p in _api_pages(client)}
    assert client.get("/custom.js").text == "window.__mine = 1;"


def test_third_party_page_takes_the_id_of_a_disabled_builtin():
    class Mine:
        name = "mine"

        def pages(self):
            return [PageSpec(id="training", title="Plugin Training", kind="blocks")]

    get_plugin_registry().register(Mine())
    client = _client()
    by_id = {p["id"]: p for p in _manifest_pages(client)}
    assert by_id["training"]["source"] == "builtin"  # built-in wins while enabled

    srv.reset_state()
    get_plugin_registry().register(Mine())
    set_extensions(disabled=["builtin.training"])
    by_id = {p["id"]: p for p in _manifest_pages(_client())}
    assert by_id["training"]["source"] == "plugin:mine"
    assert by_id["training"]["title"] == "Plugin Training"


# ── registry unit behaviour ──────────────────────────────────────────


def test_register_builtin_replaces_same_name_and_rejects_bad_names():
    reg = PluginRegistry()
    first = BuiltinPlugin("demo", "one", (page("demo", "Demo", "D", "Control", "", 1),))
    second = BuiltinPlugin("demo", "two", (page("demo2", "Demo 2", "D", "Control", "", 1),))
    reg.register_builtin(first)
    reg.register_builtin(second)
    assert [r.name for r in reg.builtin_records()] == ["builtin.demo"]
    assert [s.id for s in reg.pages(origin="builtin")] == ["demo2"]
    with pytest.raises(ValueError):
        reg.register_builtin(BuiltinPlugin("???"))


def test_host_supplied_builtin_is_not_overwritten_by_the_catalog():
    reg = PluginRegistry()
    mine = BuiltinPlugin("logs", "replacement", (page("logs", "Audit", "A", "Settings", "", 20),))
    reg.register_builtin(mine)
    register_builtin_plugins(reg)
    logs = next(r for r in reg.builtin_records() if r.name == "builtin.logs")
    assert logs.plugin is mine
    assert len(reg.builtin_records()) == len(BUILTIN_PLUGINS)


def test_builtin_page_failures_are_isolated(caplog):
    class Broken:
        name = "broken"

        def pages(self):
            raise RuntimeError("boom")

    reg = PluginRegistry()
    reg.register_builtin(Broken())
    reg.register_builtin(BuiltinPlugin("ok", "", (page("ok", "OK", "O", "Control", "", 1),)))
    with caplog.at_level(logging.WARNING):
        assert [s.id for s in reg.pages(origin="builtin")] == ["ok"]


def test_third_party_pages_cannot_carry_inline_svg():
    class Mine:
        name = "mine"

        def pages(self):
            return [PageSpec(id="mine", title="Mine", icon_svg="<svg onload=alert(1)/>")]

    reg = PluginRegistry()
    reg.register(Mine())
    (spec,) = reg.pages()
    assert spec.icon_svg is None and "iconSvg" not in spec.to_dict()


# ── G2: built-in features come from the same records ─────────────────

# The feature names create_app() registered before features moved into the
# plugin records (captured from feat/ui-reset).
DEFAULT_FEATURES = [
    "agents_crud", "agui", "approvals", "attachments", "auth", "browser_automation",
    "channels", "chat", "code_execution", "config_hot_reload", "config_runtime",
    "connect", "device_pairing", "eval", "guardrails", "hooks", "i18n", "jobs", "kanban",
    "knowledge", "logs", "marketplace", "media_analysis", "memory", "model_fallback",
    "nodes", "notifications", "openai_api", "openapi", "protocol", "pwa", "realtime", "replay", "schedules",
    "security", "sessions_ext", "skills", "subagents", "surfaces", "telemetry", "theme",
    "tracing", "training", "tts", "usage", "workflows",
]  # fmt: skip
REQUIRED_FEATURES = {"auth", "theme", "chat", "usage", "config_runtime", "sessions_ext"}
# Feature classes that exist but were never registered by default.
NOT_DEFAULT = {"AudioFeature", "LifecycleFeature", "WindowMessageFeature"}
# Feature classes whose records gate on a layout (ADR 0003 ``for_layouts``):
# off unless a layout that needs them is available, so not in the default
# set (their records: tests/unit/test_run_ledger.py).
LAYOUT_GATED = {"ArtifactsFeature", "RunLedgerFeature"}
# Experimental opt-in built-ins (``default_enabled=False``): off unless named
# explicitly in ``extensions.enabled``.
OPT_IN_FEATURES = {"VideoFeature"}
FEATURES_DIR = Path(srv.__file__).parent / "features"


def _feature_names() -> list[str]:
    from praisonaiui.features import get_features

    return sorted(get_features())


def test_default_feature_set_is_unchanged():
    _client()
    assert _feature_names() == DEFAULT_FEATURES


def test_every_feature_class_belongs_to_exactly_one_builtin():
    import re

    declared = [
        (r.module, r.cls)
        for p in BUILTIN_PLUGINS
        for r in p.feature_refs
        if r.cls not in LAYOUT_GATED and r.cls not in OPT_IN_FEATURES
    ]
    assert len(declared) == len(set(declared)) == len(DEFAULT_FEATURES)
    # Each layout-gated class belongs to exactly one record, and it gates.
    gated = [(r.cls, p) for p in BUILTIN_PLUGINS for r in p.feature_refs if r.cls in LAYOUT_GATED]
    assert sorted(c for c, _ in gated) == sorted(LAYOUT_GATED)
    assert all(p.for_layouts for _, p in gated)
    in_package = set()
    for path in FEATURES_DIR.glob("*.py"):
        for cls in re.findall(r"^class (\w+)\(BaseFeatureProtocol\)", path.read_text("utf-8"), re.M):
            in_package.add((f".{path.stem}", cls))
    # A new feature module must be given to a built-in record (or listed here).
    assert set(declared) == {
        (m, c) for m, c in in_package if c not in NOT_DEFAULT | LAYOUT_GATED | OPT_IN_FEATURES
    }


def test_required_features_are_the_ones_the_host_needs():
    required = {
        r.load().feature_name for p in BUILTIN_PLUGINS for r in p.feature_refs if r.required
    }
    assert required == REQUIRED_FEATURES
    reg = get_plugin_registry()
    register_builtin_plugins(reg)
    flagged = {r.name for r in reg.builtin_records() if r.required}
    assert flagged == {
        "builtin.auth", "builtin.chat", "builtin.config",
        "builtin.sessions", "builtin.theme-picker", "builtin.usage",
    }  # fmt: skip
    listed = {p["name"]: p for p in _client().get("/api/plugins?origin=builtin").json()["plugins"]}
    assert listed["builtin.auth"]["required"] is True and "required" not in listed["builtin.logs"]


def test_disabling_a_builtin_unmounts_its_feature_routes():
    client = _client()
    assert client.get("/api/training/status").status_code == 200
    srv.reset_state()
    set_extensions(disabled=["builtin.training"])
    client = _client()
    assert "training" not in _feature_names()
    assert set(_feature_names()) == set(DEFAULT_FEATURES) - {"training"}
    for path in ("/api/training/status", "/api/training/sessions"):
        assert client.get(path).status_code == 404
    _assert_gone(client, "training")
    assert "training" not in {f["name"] for f in client.get("/api/features").json()["features"]}


def test_feature_only_builtin_can_be_disabled():
    def _paths(app) -> set[str]:
        return {getattr(r, "path", "") for r in app.routes}

    # builtin.video is opt-in (default_enabled=False): off by default.
    app = srv.create_app()
    client = TestClient(app)
    assert "video" not in _feature_names()
    assert not any(p.startswith("/api/video") for p in _paths(app))
    assert client.get("/api/video/projects").status_code == 404
    assert "video-studio" not in {p["id"] for p in _manifest_pages(client)}
    assert client.get("/dashboard-plugins/video-studio/index.js").status_code == 404
    _assert_gone(client)  # no built-in page belongs to builtin.video

    # Opting in mounts /api/video/* and the bundled video-studio folder.
    srv.reset_state()
    set_extensions(enabled=["builtin.video"])
    app = srv.create_app()
    assert "/api/video/projects" in _paths(app)
    assert "video-studio" in {p["id"] for p in _manifest_pages(TestClient(app))}

    # Explicit disable still beats enabled.
    srv.reset_state()
    set_extensions(enabled=["builtin.video"], disabled=["builtin.video"])
    app = srv.create_app()
    assert "video" not in _feature_names()
    assert not any(p.startswith("/api/video") for p in _paths(app))


def test_required_feature_stays_on_with_a_warning(caplog):
    set_extensions(disabled=["builtin.auth", "builtin.chat"])
    with caplog.at_level(logging.WARNING, logger="praisonaiui.features"):
        client = _client()
    assert {"auth", "chat"} <= set(_feature_names())
    # chat's optional feature goes, its required one stays
    assert "attachments" not in _feature_names()
    assert client.get("/api/auth/status").status_code != 404
    _assert_gone(client, "auth", "chat", "chat-canvas")
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "builtin.auth is disabled, but the server needs its auth feature" in messages
    assert "builtin.chat is disabled, but the server needs its chat feature" in messages


def test_policy_change_between_apps_unmounts_and_restores_features():
    _client()
    assert "training" in _feature_names()
    get_plugin_registry().set_policy(ExtensionPolicy(disabled=["builtin.training"]))
    client = _client()
    assert "training" not in _feature_names()
    assert client.get("/api/training/status").status_code == 404
    get_plugin_registry().set_policy(ExtensionPolicy())
    client = _client()
    assert _feature_names() == DEFAULT_FEATURES
    assert client.get("/api/training/status").status_code == 200


def test_disabled_builtin_does_not_import_its_feature_module():
    import importlib
    from unittest import mock

    from praisonaiui.features import auto_register_defaults

    seen: list[str] = []
    real = importlib.import_module

    def _spy(name, package=None):
        seen.append(name)
        return real(name, package=package)

    set_extensions(disabled=["builtin.training"])
    with mock.patch("importlib.import_module", side_effect=_spy):
        auto_register_defaults()
    assert ".training" not in seen and ".chat" in seen


def test_register_feature_still_replaces_a_builtin_and_survives_a_disable():
    from praisonaiui.features import auto_register_defaults, get_feature, register_feature
    from praisonaiui.features.training import TrainingFeature

    class MyTraining(TrainingFeature):
        pass

    mine = MyTraining()
    register_feature(mine)
    try:
        auto_register_defaults()
        assert get_feature("training") is mine
        set_extensions(disabled=["builtin.training"])
        auto_register_defaults()
        assert get_feature("training") is mine  # the app's own feature is not unregistered
    finally:
        from praisonaiui.features import _features

        _features.pop("training", None)
        srv.reset_state()
        auto_register_defaults()


def test_auto_register_defaults_works_without_create_app():
    from praisonaiui.features import _features, auto_register_defaults

    get_plugin_registry().reset()
    _features.clear()
    auto_register_defaults()
    assert _feature_names() == DEFAULT_FEATURES
    assert len(get_plugin_registry().builtin_records()) == len(BUILTIN_PLUGINS)


def test_a_broken_builtin_features_hook_does_not_block_the_rest(caplog):
    from praisonaiui.features import auto_register_defaults

    class Broken:
        name = "broken"

        def features(self):
            raise RuntimeError("boom")

    get_plugin_registry().register_builtin(Broken())
    with caplog.at_level(logging.WARNING, logger="praisonaiui.features"):
        auto_register_defaults()
    assert _feature_names() == DEFAULT_FEATURES
    assert any("builtin.broken" in r.getMessage() for r in caplog.records)


def test_plugin_feature_takes_the_name_of_a_disabled_builtin():
    from praisonaiui.features import get_feature
    from praisonaiui.features.training import TrainingFeature

    class PluginTraining(TrainingFeature):
        pass

    class Mine:
        name = "mine"

        def features(self):
            return [PluginTraining()]

    get_plugin_registry().register(Mine())
    _client()
    assert type(get_feature("training")) is TrainingFeature  # built-in wins while enabled

    from praisonaiui.features import _features

    _features.pop("training", None)
    srv.reset_state()
    get_plugin_registry().register(Mine())
    set_extensions(disabled=["builtin.training"])
    _client()
    assert type(get_feature("training")) is PluginTraining
    _features.pop("training", None)


def test_reenabled_builtin_wins_over_a_plugin_feature_that_took_its_name():
    from praisonaiui.features import get_feature
    from praisonaiui.features.training import TrainingFeature

    class PluginTraining(TrainingFeature):
        pass

    class Mine:
        name = "mine"

        def features(self):
            return [PluginTraining()]

    get_plugin_registry().register(Mine())
    set_extensions(disabled=["builtin.training"])
    _client()
    assert type(get_feature("training")) is PluginTraining
    set_extensions(disabled=[])
    client = _client()
    assert type(get_feature("training")) is TrainingFeature  # an enabled built-in wins
    assert client.get("/api/training/status").status_code == 200


def test_no_builtin_feature_route_is_shadowed():
    """Built-in features register in record order, which is not the order of
    the old hardcoded list. That is only safe while no route of one feature
    can match a path that another feature serves (either way round)."""
    import re

    from starlette.routing import WebSocketRoute

    from praisonaiui.features import auto_register_defaults, get_features

    auto_register_defaults()
    routes = [
        (name, r)
        for name, feat in get_features().items()
        for r in feat.routes()
        if hasattr(r, "path_regex")
    ]
    assert len(routes) > 200  # sanity: the scan really sees the feature routes
    # Host-owned built-in routes (builtin.mcp, builtin.debug, builtin.logs)
    # are mounted from the same records, so they must not clash either.
    host = [
        (f"host:{p.name}", r)
        for p in BUILTIN_PLUGINS
        if p.host_routes
        for r in p.host_routes()
    ]
    assert len(host) >= 5
    routes += host

    def concrete(path: str) -> str:
        return re.sub(r"\{[^}]+\}", "x", path)

    clashes = []
    for i, (n1, r1) in enumerate(routes):
        for n2, r2 in routes[i + 1 :]:
            if n1 == n2 or isinstance(r1, WebSocketRoute) != isinstance(r2, WebSocketRoute):
                continue
            methods = (getattr(r1, "methods", None) or {"WS"}) & (
                getattr(r2, "methods", None) or {"WS"}
            )
            if methods and (
                r1.path_regex.match(concrete(r2.path)) or r2.path_regex.match(concrete(r1.path))
            ):
                clashes.append((n1, r1.path, n2, r2.path))
    assert clashes == []


# ── config.yaml pages.enabled / pages.disabled (page-level hide) ─────


def _write_data_config(data_dir, text: str) -> None:
    (data_dir / "config.yaml").write_text(text, encoding="utf-8")
    config_store._config_store = None


def test_config_yaml_pages_disabled_hides_the_page_but_keeps_its_api(_isolated):
    _write_data_config(_isolated, "pages:\n  disabled: [usage]\n")
    client = _client()
    assert "usage" not in {p["id"] for p in _api_pages(client)}
    assert "usage" not in {p["id"] for p in _manifest_pages(client)}
    assert "chat" in {p["id"] for p in _api_pages(client)}
    assert client.get("/api/usage").status_code == 200  # page-level hide only


def test_config_yaml_pages_enabled_lists_only_those_builtins(_isolated):
    _write_data_config(_isolated, "pages:\n  enabled: [chat, logs]\n")
    client = _client()
    assert sorted(p["id"] for p in _builtin_only(_api_pages(client))) == ["chat", "logs"]


def test_set_pages_wins_over_config_yaml_pages(_isolated):
    _write_data_config(_isolated, "pages:\n  enabled: [chat, logs]\n")
    aiui.set_pages(["chat", "usage"])
    client = _client()
    assert sorted(p["id"] for p in _builtin_only(_api_pages(client))) == ["chat", "usage"]


def test_config_yaml_pages_does_not_outlive_its_config(_isolated):
    _write_data_config(_isolated, "pages:\n  disabled: [usage]\n")
    assert "usage" not in {p["id"] for p in _api_pages(_client())}
    _write_data_config(_isolated, "server:\n  port: 8000\n")
    assert "usage" in {p["id"] for p in _api_pages(_client())}


def test_bad_config_yaml_pages_section_is_ignored_with_a_warning(_isolated, monkeypatch, caplog):
    real = config_store.YAMLConfigStore.get_section

    def boom(self, key):
        if key == "pages":
            raise RuntimeError("corrupt section")
        return real(self, key)

    # create_app() may build a fresh store, so patch the class, not one instance.
    monkeypatch.setattr(config_store.YAMLConfigStore, "get_section", boom)
    with caplog.at_level("WARNING"):
        ids = {p["id"] for p in _builtin_only(_api_pages(_client()))}
    assert "chat" in ids  # server still starts with every page
    assert "config.yaml pages: could not be read" in caplog.text


# ── host-owned built-in routes (overview, feedback, jobs, mcp, debug, logs)

PAGE_API_ROUTES = {
    ("/api/overview", frozenset({"GET", "HEAD"})),
    ("/api/feedback", frozenset({"GET", "HEAD"})),
}
HOST_ROUTES = PAGE_API_ROUTES | {
    ("/api/mcp/servers", frozenset({"GET", "HEAD"})),
    ("/api/mcp/connect", frozenset({"POST"})),
    ("/api/mcp/disconnect/{server_id}", frozenset({"POST"})),
    ("/api/debug", frozenset({"GET", "HEAD"})),
    ("/api/logs", frozenset({"GET", "HEAD"})),
}


def _route_rows(app) -> list[tuple[str, frozenset]]:
    return [
        (r.path, frozenset(r.methods or ()))
        for r in app.routes
        if type(r).__name__ == "Route"
    ]


def test_host_routes_are_mounted_once_by_default():
    rows = _route_rows(srv.create_app())
    for row in HOST_ROUTES:
        assert rows.count(row) == 1, row
    client = _client()
    assert client.get("/api/mcp/servers").status_code == 200
    assert client.get("/api/debug").status_code == 200
    assert client.get("/api/logs").status_code == 200
    # They are host routes, not features: /api/features is unchanged.
    assert _feature_names() == DEFAULT_FEATURES


def test_disabled_builtins_unmount_their_host_routes():
    set_extensions(disabled=["builtin.mcp", "builtin.debug", "builtin.logs"])
    app = srv.create_app()
    rows = set(_route_rows(app))
    assert not (rows & (HOST_ROUTES - PAGE_API_ROUTES))
    assert PAGE_API_ROUTES <= rows  # other built-ins keep theirs
    client = TestClient(app)
    assert client.get("/api/mcp/servers").status_code == 404
    # POSTs reach only the GET-only SPA catch-all now: never the handler.
    assert client.post("/api/mcp/connect", json={"command": "true"}).status_code in (404, 405)
    assert client.post("/api/mcp/disconnect/x").status_code in (404, 405)
    assert client.get("/api/debug").status_code == 404
    assert client.get("/api/logs").status_code == 404
    _assert_gone(client, "mcp", "debug", "logs")


def test_host_routes_come_back_when_the_policy_changes():
    set_extensions(disabled=["builtin.mcp"])
    assert TestClient(srv.create_app()).get("/api/mcp/servers").status_code == 404
    get_plugin_registry().set_policy(ExtensionPolicy())
    assert TestClient(srv.create_app()).get("/api/mcp/servers").status_code == 200


def test_host_route_handlers_still_import_from_the_server():
    from praisonaiui.server import (  # noqa: F401
        api_debug,
        api_feedback_list,
        api_logs,
        api_mcp_connect,
        api_overview,
    )


def test_disabling_overview_and_feedback_unmounts_their_page_apis():
    """G6: GET /api/overview and GET /api/feedback were written in create_app,
    so disabling builtin.overview / builtin.feedback left them mounted."""
    set_extensions(disabled=["builtin.overview", "builtin.feedback"])
    app = srv.create_app()
    assert not (set(_route_rows(app)) & PAGE_API_ROUTES)
    client = TestClient(app)
    assert client.get("/api/overview").status_code == 404
    # only the chat's POST is left on that path
    assert client.get("/api/feedback").status_code == 404
    ok = client.post("/api/feedback", json={"session_id": "s", "message_id": "m", "value": 1})
    assert ok.status_code == 200
    # host-owned: the CLI's /api/status alias of the overview handler
    assert client.get("/api/status").json()["status"] == "ok"
    _assert_gone(client, "overview", "feedback")


def test_overview_and_feedback_apis_answer_by_default():
    client = _client()
    assert client.get("/api/overview").json()["status"] == "ok"
    assert "summary" in client.get("/api/feedback").json()


@pytest.fixture
def _jobs_proxy():
    srv.set_jobs_proxy("http://127.0.0.1:9")
    yield
    srv.set_jobs_proxy(None)


def _proxy_index(app) -> int | None:
    from praisonaiui.jobs_proxy import _proxy_jobs

    return next(
        (i for i, r in enumerate(app.routes) if getattr(r, "endpoint", None) is _proxy_jobs),
        None,
    )


def test_jobs_proxy_belongs_to_builtin_jobs(_jobs_proxy):
    app = srv.create_app()
    at = _proxy_index(app)
    assert at is not None
    # still mounted ahead of JobsFeature's own /api/jobs routes
    later = [getattr(r, "path", "") for r in app.routes[at + 2 :]]
    assert "/api/jobs" in later
    set_extensions(disabled=["builtin.jobs"])
    assert _proxy_index(srv.create_app()) is None


def test_api_debug_reports_ui_version_without_praisonaiui_dist(monkeypatch):
    """#747: PyPI ships the "aiui" distribution, so metadata has no "praisonaiui"."""
    import importlib.metadata as md

    from praisonaiui.__version__ import __version__

    real = md.version

    def fake_version(name):
        if name == "praisonaiui":
            raise md.PackageNotFoundError(name)
        return real(name)

    monkeypatch.setattr(md, "version", fake_version)
    packages = _client().get("/api/debug").json()["packages"]
    assert packages["praisonaiui"] == __version__
    assert _client().get("/api/overview").json()["version"] == __version__  # was "dev"
