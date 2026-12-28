"""Sol 6.2 Codex compaction uses route metadata rather than the API window."""

from types import SimpleNamespace

from agent.auxiliary_client import _compression_threshold_for_model
from agent.model_metadata import (
    _resolve_codex_oauth_context_length_with_source,
    get_model_context_length,
    has_codex_context_variant,
)
from agent.compaction.native_compaction import native_compaction_context_management

CODEX = "https://chatgpt.com/backend-api/codex"


def test_offline_sol62_window_threshold_and_request(monkeypatch):
    from agent import model_metadata as mm

    monkeypatch.setattr(mm, "_fetch_codex_oauth_context_lengths_with_source", lambda *a, **k: ({}, False))
    window, source = _resolve_codex_oauth_context_length_with_source("gpt-6.2-sol")
    assert (window, source) == (500_000, "fallback")
    assert get_model_context_length("gpt-6.2-sol", base_url=CODEX, provider="openai-codex") == window
    threshold = _compression_threshold_for_model("gpt-6.2-sol", "openai-codex")
    assert threshold == 0.85
    agent = SimpleNamespace(
        model="gpt-6.2-sol", provider="openai-codex", base_url=CODEX,
        codex_responses_native_compaction=True, compression_enabled=True,
        context_compressor=SimpleNamespace(threshold_tokens=int(window * threshold)),
    )
    assert native_compaction_context_management(agent, is_codex_backend=True) == [
        {"type": "compaction", "compact_threshold": 416_808},
    ]
    # v1 verified 6.2-sol live at 860K (2026-12-04) and allowlists the picker-only -900k opt-in;
    # the default route above stays at the 500K fallback window.
    assert has_codex_context_variant("gpt-6.2-sol")
    assert _compression_threshold_for_model("gpt-6.2-sol", "openai") is None
    assert _compression_threshold_for_model("gpt-6.2-sol", "openai-codex", allow_codex_gpt55_autoraise=False) is None
