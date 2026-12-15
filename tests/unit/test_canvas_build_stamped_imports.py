"""Canvas/chat-canvas views load sibling plugins with build stamp (# stale ESM cache)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CANVAS = ROOT / "src/praisonaiui/templates/frontend/plugins/views/canvas.js"
CHAT = ROOT / "src/praisonaiui/templates/frontend/plugins/views/chat-canvas.js"
BUST = ROOT / "src/praisonaiui/templates/frontend/plugins/plugin-bust.js"


def test_canvas_view_dynamic_import_stamps_surface_utils():
    text = CANVAS.read_text(encoding="utf-8")
    assert "loadSurfaceUtils" in text
    assert "surface-utils.js?v=" in text
    assert "from '../surface-utils.js'" not in text


def test_chat_canvas_view_dynamic_import_stamps_surface_utils():
    text = CHAT.read_text(encoding="utf-8")
    assert "loadSurfaceUtils" in text
    assert "surface-utils.js?v=" in text
    assert "from '../surface-utils.js'" not in text


def test_plugin_bust_helper_exists():
    text = BUST.read_text(encoding="utf-8")
    assert "pluginModuleUrl" in text
    assert "pluginBuildStamp" in text
