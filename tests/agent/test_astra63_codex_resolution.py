"""Astra 6.3 on Codex OAuth: GPT-6.2 request contract, Codex window and native compaction."""

from types import SimpleNamespace

from agent.model_metadata import (
    _resolve_codex_oauth_context_length_with_source,
    get_model_context_length,
)
from agent.native_compaction import native_compaction_context_management
from agent.reasoning_effort import (
    CODEX_ASTRA_EFFORTS,
    GPT62_MODEL_IDS,
    codex_supported_efforts,
    is_astra_model,
    is_gpt62_model,
)
from agent.usage_pricing import _openai_served_tier_entry
from hermes_cli.codex_models import codex_model_requires_account_discovery

CODEX = "https://chatgpt.com/backend-api/codex"


def test_astra63_takes_gpt62_contract_without_gpt62_pricing():
    for model in ("gpt-6.3-astra", "openai/gpt-6.3-astra", "GPT-6.3-ASTRA"):
        assert is_gpt62_model(model)
        assert codex_supported_efforts(model) == CODEX_ASTRA_EFFORTS
    assert "none" not in codex_supported_efforts("gpt-6.3-astra")
    # Not the account-gated GPT-6 Astra preview, and no GPT-6.2 launch pricing.
    assert not is_astra_model("gpt-6.3-astra")
    assert "gpt-6.3-astra" not in GPT62_MODEL_IDS
    assert _openai_served_tier_entry("gpt-6.3-astra", "priority") is None
    assert codex_model_requires_account_discovery("gpt-6.3-astra")


def test_offline_astra63_window_and_native_request(monkeypatch):
    from agent import model_metadata as mm

    monkeypatch.setattr(mm, "_fetch_codex_oauth_context_lengths_with_source", lambda *a, **k: ({}, False))
    window, source = _resolve_codex_oauth_context_length_with_source("gpt-6.3-astra")
    assert (window, source) == (272_000, "fallback")
    assert get_model_context_length("gpt-6.3-astra", base_url=CODEX, provider="openai-codex") == window
    agent = SimpleNamespace(
        model="gpt-6.3-astra", provider="openai-codex", base_url=CODEX,
        codex_responses_native_compaction=True, compression_enabled=True,
        context_compressor=SimpleNamespace(threshold_tokens=int(window * 0.85)),
    )
    assert native_compaction_context_management(agent, is_codex_backend=True) == [
        {"type": "compaction", "compact_threshold": 223_008},
    ]
    agent.codex_responses_native_compaction = False
    assert native_compaction_context_management(agent, is_codex_backend=True) is None
