"""Tests for `aiui plugins init` and `aiui plugins types` scaffolding helpers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from praisonaiui.cli import app
from praisonaiui.plugin_scaffold import (
    bundled_sdk_types_path,
    export_sdk_types,
    read_sdk_types,
    scaffold_plugin,
    validate_plugin_identity,
)

runner = CliRunner()


def test_validate_plugin_identity_valid_and_invalid():
    ident = validate_plugin_identity("sales-ops")
    assert ident.slug == "sales-ops"
    assert ident.dist_name == "aiui-sales-ops"
    assert ident.package_name == "aiui_sales_ops"
    assert ident.title == "Sales Ops"

    prefixed = validate_plugin_identity("aiui-code", title="PraisonAI Code")
    assert prefixed.slug == "aiui-code"
    assert prefixed.dist_name == "aiui-code"
    assert prefixed.package_name == "aiui_code"
    assert prefixed.title == "PraisonAI Code"

    for bad in ("", "../escape", "a/b", "UpperCase", "bad space", "-leading-dash"):
        with pytest.raises(ValueError):
            validate_plugin_identity(bad)


def test_export_sdk_types_file_dir_overwrite_and_cli(tmp_path: Path):
    expected = read_sdk_types()
    assert "declare module '@aiui/sdk'" in expected
    assert bundled_sdk_types_path().is_file()

    # Export to a directory writes aiui-sdk.d.ts inside it.
    written = export_sdk_types(tmp_path)
    assert written == tmp_path / "aiui-sdk.d.ts"
    assert written.read_text(encoding="utf-8") == expected

    # Idempotent when identical.
    assert export_sdk_types(written) == written

    # Refuses to overwrite modified file unless force=True.
    written.write_text("// custom\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        export_sdk_types(written)
    export_sdk_types(written, force=True)
    assert written.read_text(encoding="utf-8") == expected

    # CLI --stdout and --out
    res_stdout = runner.invoke(app, ["plugins", "types", "--stdout"])
    assert res_stdout.exit_code == 0
    assert res_stdout.stdout == expected

    out_file = tmp_path / "nested" / "sdk.d.ts"
    res_out = runner.invoke(app, ["plugins", "types", "--out", str(out_file)])
    assert res_out.exit_code == 0
    assert out_file.read_text(encoding="utf-8") == expected


def test_scaffold_plugin_cli_and_generated_pytest_passes(tmp_path: Path):
    res = runner.invoke(
        app,
        ["plugins", "init", "pulse-ops", "--dir", str(tmp_path), "--title", "Pulse Ops"],
    )
    assert res.exit_code == 0, res.output

    root = tmp_path / "aiui-pulse-ops"
    assert (root / "pyproject.toml").is_file()
    assert (root / "aiui_pulse_ops" / "__init__.py").is_file()
    assert (root / "aiui_pulse_ops" / "static" / "index.js").is_file()
    assert (root / "types" / "aiui-sdk.d.ts").read_text(encoding="utf-8") == read_sdk_types()
    assert (root / "tests" / "test_aiui_pulse_ops.py").is_file()
    assert (root / "README.md").is_file()

    # The page module matches the real SDK contracts: ActionButton reads a
    # string `action`, and notify() takes (message, options).
    index_js = (root / "aiui_pulse_ops" / "static" / "index.js").read_text(encoding="utf-8")
    assert "action: 'refresh'" in index_js
    assert "notify('Pulse Ops', {" in index_js

    jsconfig = json.loads((root / "jsconfig.json").read_text(encoding="utf-8"))
    assert "types/**/*.d.ts" in jsconfig["include"]

    # Refuses non-empty directory without --force.
    res_dup = runner.invoke(app, ["plugins", "init", "pulse-ops", "--dir", str(tmp_path)])
    assert res_dup.exit_code == 1

    # Succeeds with --force.
    root2, files2 = scaffold_plugin("pulse-ops", directory=tmp_path, force=True)
    assert root2 == root
    assert len(files2) == 7

    # Run the scaffolded plugin's own pytest suite out of the box!
    src_dir = str(Path(__file__).resolve().parents[2] / "src")
    env = {
        **os.environ,
        "PYTHONPATH": f"{root}{os.pathsep}{src_dir}",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", str(root / "tests"), "-v"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(root),
    )
    assert proc.returncode == 0, f"Scaffolded test failed:\n{proc.stdout}\n{proc.stderr}"
