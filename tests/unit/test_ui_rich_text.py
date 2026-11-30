"""Unit tests for ui.rich_text_input builder and form integration."""

from __future__ import annotations

import praisonaiui as aiui


def test_rich_text_input_defaults():
    block = aiui.rich_text_input("Page content", name="body")
    assert block["type"] == "rich_text_input"
    assert block["label"] == "Page content"
    assert block["name"] == "body"
    assert block["preserve_order"] is True
    assert block["value"] == {"type": "doc", "content": [{"type": "paragraph"}]}


def test_rich_text_input_custom_doc_and_preserved_types():
    doc = {
        "type": "doc",
        "content": [
            {"type": "heading", "attrs": {"level": 1}, "content": [{"type": "text", "text": "Title"}]},
            {"type": "preserved", "attrs": {"id": "0", "label": "Diagram"}},
        ],
    }
    block = aiui.rich_text_input(
        "Body",
        name="doc",
        value=doc,
        placeholder="Write here...",
        preserved_types=[
            {"type": "preserved", "label": "Special content", "hint": "View in preview"},
            "diagram_block",
        ],
        preserve_order=True,
        toolbar=["style", "bold", "italic", "link", "undo", "redo"],
        min_height=240,
        read_only=False,
        disabled=False,
        auto_submit=True,
    )
    assert block["value"] == doc
    assert block["placeholder"] == "Write here..."
    assert block["preserved_types"] == [
        {"type": "preserved", "label": "Special content", "hint": "View in preview"},
        "diagram_block",
    ]
    assert block["toolbar"] == ["style", "bold", "italic", "link", "undo", "redo"]
    assert block["min_height"] == 240
    assert block["auto_submit"] is True


def test_rich_text_input_inside_named_action_form():
    form = aiui.form(
        "editor",
        children=[
            aiui.text_input("Title", name="title", value="Intro"),
            aiui.rich_text_input("Content", name="doc"),
        ],
        baseline_key="rev-1",
        actions=[
            {"id": "save", "label": "Save draft", "variant": "default", "submit": True},
            {"id": "preview", "label": "Preview", "variant": "outline"},
        ],
    )
    assert form["type"] == "form_action"
    assert form["children"][1]["type"] == "rich_text_input"
    assert form["children"][1]["name"] == "doc"
