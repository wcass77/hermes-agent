from __future__ import annotations

import pytest

from plugins.agentmail_common import (
    AgentMailError,
    addresses,
    attachment_bucket,
    safe_attachment_name,
    unique_attachment_names,
)


def test_attachment_names_are_safe_stable_and_unique():
    attachments = [
        {"attachment_id": "one", "filename": "../image.png"},
        {"attachment_id": "two", "filename": "../image.png"},
        {"attachment_id": "three", "filename": "../image.png"},
    ]

    assert unique_attachment_names(attachments) == ["image.png", "image-2.png", "image-3.png"]
    assert safe_attachment_name(None) == "attachment"
    assert attachment_bucket("message", "one") != attachment_bucket("message", "two")


def test_addresses_are_normalized_and_reject_injection():
    assert addresses(["Willy <WILLY@example.com>", "willy@example.com"]) == ["willy@example.com"]
    with pytest.raises(AgentMailError):
        addresses("willy@example.com\nBcc: outsider@example.com")
