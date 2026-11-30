"""Tests for ui.form named actions / baseline_key and ui.preview_frame builder."""

from __future__ import annotations

import praisonaiui as aiui


def test_form_named_actions_and_baseline_key():
    comp = aiui.form(
        "editor",
        children=[aiui.textarea_input("Body", name="markdown", value="# Draft")],
        actions=[
            {"id": "save", "label": "Save draft", "variant": "default", "submit": True},
            {"id": "preview", "label": "Preview", "variant": "outline"},
        ],
        baseline_key="rev-1",
    )
    assert comp["type"] == "form_action"
    assert comp["action"] == "editor"
    assert comp["baseline_key"] == "rev-1"
    assert [a["id"] for a in comp["actions"]] == ["save", "preview"]

    # Legacy single-submit form omits actions & baseline_key.
    legacy = aiui.form("search", children=[aiui.text_input("Search", name="q")])
    assert "actions" not in legacy
    assert "baseline_key" not in legacy


def test_preview_frame_builder_and_lazy_export():
    comp = aiui.preview_frame(
        "http://127.0.0.1:4173/docs/intro",
        allowed_origins=["http://127.0.0.1:4173"],
        title="Staging preview",
        height="560px",
        viewport="tablet",
    )
    assert comp == {
        "type": "preview_frame",
        "url": "http://127.0.0.1:4173/docs/intro",
        "allowed_origins": ["http://127.0.0.1:4173"],
        "title": "Staging preview",
        "height": "560px",
        "viewport": "tablet",
        "open_in_new_tab": True,
        "viewport_controls": True,
    }
