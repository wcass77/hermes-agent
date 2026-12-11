"""Fork: Discord turns open with a "Working on it..." placeholder that streaming then replaces.

The consumer's replacement of the placeholder is covered in tests/gateway/test_stream_consumer.py
(test_initial_content_is_sent_then_replaced_by_streamed_text); this pins which platforms get it.
"""
from types import SimpleNamespace

import pytest

from gateway.config import Platform
from gateway.run_turn_stream_config import build_stream_consumer_config
from gateway.session import SessionSource


@pytest.mark.parametrize("platform, placeholder", [
    (Platform.DISCORD, "Working on it..."),
    (Platform.SLACK, ""),
])
def test_only_discord_streams_open_with_a_placeholder(platform, placeholder):
    scfg = SimpleNamespace(edit_interval=1.0, buffer_threshold=40, cursor=" ▉",
                           fresh_final_after_seconds=0.0, transport="edit")
    config, _ = build_stream_consumer_config(
        SessionSource(platform=platform, chat_id="c1"), scfg, SimpleNamespace(),
        on_missing_cursor="fallback",
    )
    assert config.initial_content == placeholder
