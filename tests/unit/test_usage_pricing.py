"""Tests for model pricing and cost lookup in features/usage.py."""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from praisonaiui.features import usage
from praisonaiui.features.agents import AVAILABLE_MODELS


@pytest.fixture(autouse=True)
def _reset_cost_table(monkeypatch):
    """Keep custom set_cost_table edits isolated per test."""
    monkeypatch.setattr(usage, "_cost_table", usage.DEFAULT_COST_TABLE.copy())


def test_every_available_model_has_explicit_price():
    """Every model offered in AVAILABLE_MODELS must be priced explicitly."""
    missing = [m for m in AVAILABLE_MODELS if m not in usage.DEFAULT_COST_TABLE]
    assert missing == []


@pytest.mark.parametrize(
    "legacy_model",
    [
        "gpt-6-luna",
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4-turbo",
        "gpt-4",
        "gpt-3.5-turbo",
        "o1",
        "o1-mini",
        "o1-preview",
        "o3-mini",
        "claude-3-5-sonnet",
        "claude-3-5-haiku",
        "claude-3-opus",
        "claude-3-sonnet",
        "claude-3-haiku",
        "gemini-2.0-flash",
        "gemini-1.5-pro",
        "gemini-1.5-flash",
        "llama-3.3-70b",
        "llama-3.1-8b",
        "mixtral-8x7b",
        "default",
    ],
)
def test_legacy_model_prices_preserved(legacy_model):
    """Existing model entries must never be removed."""
    assert legacy_model in usage.DEFAULT_COST_TABLE


@pytest.mark.parametrize(
    "model, expected_input, expected_output",
    [
        # OpenAI GPT-6 / GPT-5 / GPT-4.1 / o-series
        ("gpt-6-luna", 0.0001, 0.0005),
        ("gpt-6.1-terra", 0.001, 0.005),
        ("gpt-6-sol", 0.002, 0.01),
        ("gpt-6.1-sol", 0.002, 0.01),
        ("gpt-6.2-sol", 0.002, 0.01),
        ("gpt-6-astra", 0.01, 0.05),
        ("gpt-6.2-astra", 0.008, 0.04),
        ("gpt-6.3-astra", 0.008, 0.04),
        ("gpt-5.6", 0.004, 0.02),
        ("gpt-5.6-luna", 0.0002, 0.0012),
        ("gpt-5.6-terra", 0.002, 0.012),
        ("gpt-5.6-sol", 0.005, 0.03),
        ("gpt-5.5", 0.005, 0.03),
        ("gpt-5.5-pro", 0.03, 0.18),
        ("gpt-5.4", 0.0025, 0.015),
        ("gpt-5.4-mini", 0.00075, 0.0045),
        ("gpt-5.4-nano", 0.0002, 0.00125),
        ("gpt-5.4-pro", 0.03, 0.18),
        ("gpt-5.3", 0.00175, 0.014),
        ("gpt-5.2", 0.00175, 0.014),
        ("gpt-5.2-pro", 0.021, 0.168),
        ("gpt-5.1", 0.00125, 0.01),
        ("gpt-5.1-codex-mini", 0.00025, 0.002),
        ("gpt-5", 0.00125, 0.01),
        ("gpt-5-mini", 0.00025, 0.002),
        ("gpt-5-nano", 0.00005, 0.0004),
        ("gpt-5-pro", 0.015, 0.12),
        ("gpt-4.1", 0.002, 0.008),
        ("gpt-4.1-mini", 0.0004, 0.0016),
        ("gpt-4.1-nano", 0.0001, 0.0004),
        ("o1-mini", 0.0011, 0.0044),
        ("o1-pro", 0.15, 0.6),
        ("o3", 0.002, 0.008),
        ("o3-pro", 0.02, 0.08),
        ("o4-mini", 0.0011, 0.0044),
        # Anthropic Claude 5 / 4 / 3.7
        ("claude-opus-5-6", 0.004, 0.02),
        ("claude-opus-5-5", 0.004, 0.02),
        ("claude-opus-5", 0.005, 0.025),
        ("claude-sonnet-5-5", 0.002, 0.01),
        ("claude-sonnet-5", 0.002, 0.01),
        ("claude-haiku-5-5", 0.0001, 0.0005),
        ("claude-fable-5", 0.01, 0.05),
        ("claude-fable-5-2", 0.008, 0.04),
        ("claude-opus-4-6", 0.005, 0.025),
        ("claude-opus-4", 0.005, 0.025),
        ("claude-opus-4-0", 0.015, 0.075),
        ("claude-opus-4-1", 0.015, 0.075),
        ("claude-opus-4-20250514", 0.015, 0.075),
        ("claude-sonnet-4-6", 0.003, 0.015),
        ("claude-sonnet-4", 0.003, 0.015),
        ("claude-haiku-4-5", 0.001, 0.005),
        ("claude-haiku-4", 0.001, 0.005),
        ("claude-3-7-sonnet", 0.003, 0.015),
        # Google Gemini 4 / 3 / 2.5
        ("gemini-4-carbon", 0.004, 0.02),
        ("gemini-4-neon", 0.003, 0.015),
        ("gemini-4-hydrogen", 0.0015, 0.0075),
        ("gemini-3.8-flash", 0.0015, 0.0075),
        ("gemini-3.5-flash-lite", 0.0003, 0.0025),
        ("gemini-3.1-pro", 0.002, 0.012),
        ("gemini-2.5-pro", 0.00125, 0.01),
        ("gemini-2.5-flash", 0.0003, 0.0025),
        ("gemini-2.5-flash-lite", 0.0001, 0.0004),
        # DeepSeek
        ("deepseek-chat", 0.00014, 0.00028),
        ("deepseek-reasoner", 0.00055, 0.00219),
        ("deepseek-flash", 0.0003, 0.0012),
    ],
)
def test_newer_model_exact_prices(model, expected_input, expected_output):
    rates = usage._get_model_cost(model)
    assert rates == {"input": expected_input, "output": expected_output}
    assert usage._calculate_cost(model, 1000, 1000) == round(expected_input + expected_output, 6)


@pytest.mark.parametrize(
    "model, expected_input, expected_output",
    [
        # Provider prefixes
        ("openai/gpt-5.4", 0.0025, 0.015),
        ("OPENAI/GPT-6.2-SOL", 0.002, 0.01),
        ("openai/gpt-4o-mini", 0.00015, 0.0006),
        ("openai/gpt-4o-mini-2024-07-18", 0.00015, 0.0006),
        ("anthropic/claude-sonnet-4-6", 0.003, 0.015),
        ("anthropic/claude-opus-4-6", 0.005, 0.025),
        ("anthropic/claude-haiku-4-5-20251001", 0.001, 0.005),
        ("openrouter/anthropic/claude-sonnet-5-5", 0.002, 0.01),
        ("us.anthropic.claude-opus-5-v1:0", 0.005, 0.025),
        ("gemini/gemini-2.5-flash", 0.0003, 0.0025),
        ("google/gemini-3.8-flash", 0.0015, 0.0075),
        ("gemini/gemini-3.1-pro-preview", 0.002, 0.012),
        ("deepseek/deepseek-reasoner", 0.00055, 0.00219),
        # Dated & variant suffixes
        ("gpt-5-2025-08-07", 0.00125, 0.01),
        ("gpt-5-mini-2025-08-07", 0.00025, 0.002),
        ("gpt-5-codex", 0.00125, 0.01),
        ("gpt-5.3-codex", 0.00175, 0.014),
        ("gpt-5@2025-08-07", 0.00125, 0.01),
        ("claude-opus-4-1-20250805", 0.015, 0.075),
        ("claude-sonnet-4-5-20250929", 0.003, 0.015),
        ("gemini-2.5-flash-native-audio-latest", 0.0003, 0.0025),
        # OpenRouter dot-versioned Claude names
        ("anthropic/claude-sonnet-4.6", 0.003, 0.015),
        ("anthropic/claude-opus-4.6", 0.005, 0.025),
        ("anthropic/claude-opus-4.1", 0.015, 0.075),
        ("anthropic/claude-haiku-4.5", 0.001, 0.005),
    ],
)
def test_prefixed_dated_and_variant_model_matching(model, expected_input, expected_output):
    assert usage._get_model_cost(model) == {"input": expected_input, "output": expected_output}


def test_boundary_prevents_sibling_mispricing():
    """Shorter names must not cross minor-version dots or match arbitrary substrings."""
    default = usage.DEFAULT_COST_TABLE["default"]
    # Unknown minor versions fall back to default rather than matching gpt-4 / gpt-5
    assert usage._get_model_cost("gpt-4.9") == default
    assert usage._get_model_cost("gpt-5.99") == default
    # Single-letter or unknown model names must not match substring of another model
    assert usage._get_model_cost("m") == default
    assert usage._get_model_cost("unknown-custom-model") == default
    assert usage._get_model_cost("") == default
    # Exact o3 must not match o3-mini
    assert usage._get_model_cost("o3") == {"input": 0.002, "output": 0.008}
    assert usage._get_model_cost("o3-mini") == {"input": 0.0011, "output": 0.0044}


@pytest.mark.parametrize(
    "local_model",
    ["ollama/llama3.2", "ollama/llama-3.1-8b", "lm-studio/qwen2.5", "lmstudio/gemma-3"],
)
def test_local_models_cost_zero(local_model):
    assert usage._get_model_cost(local_model) == {"input": 0.0, "output": 0.0}
    assert usage._calculate_cost(local_model, 10000, 5000) == 0.0


def test_set_cost_table_override_applies():
    usage.set_cost_table({"ollama/custom-billed": {"input": 0.002, "output": 0.004}})
    assert usage._get_model_cost("ollama/custom-billed") == {"input": 0.002, "output": 0.004}


def test_costs_endpoint_exposes_newer_models():
    client = TestClient(Starlette(routes=usage.UsageFeature().routes()))
    r = client.get("/api/usage/costs")
    assert r.status_code == 200
    table = r.json()["cost_table"]
    for model in ("gpt-5.4", "gpt-6.2-sol", "claude-sonnet-5-5", "claude-opus-4-6", "gemini-2.5-flash", "gemini-3.8-flash"):
        assert model in table
