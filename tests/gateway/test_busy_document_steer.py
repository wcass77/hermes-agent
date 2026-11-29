"""Fork: ``busy_input_mode: steer`` and a document follow-up (contact card, PDF, text file).

The document reaches the running turn as the same path-pointing context note a normal turn prepends,
plus the caption, instead of waiting for the next turn. Images keep their admitted-steer route; any
image, audio file or video beside the document keeps the whole message queued.
"""
import pytest

from gateway.config import GatewayConfig, Platform
from gateway.platforms.event import MessageEvent, MessageType
from gateway.run import GatewayRunner
from gateway.session import SessionSource


class Receiver:
    def __init__(self, accept=True):
        self.payload, self.accept = None, accept

    def steer(self, text):
        self.payload = text
        return self.accept


def _event(tmp_path, text, files):
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="c", user_id="u", chat_type="dm")
    urls, types, names = [], [], []
    for name, mime in files:
        path = tmp_path / f"doc_abc123_{name}"
        path.write_bytes(b"BEGIN:VCARD\nEND:VCARD\n")
        urls.append(str(path)), types.append(mime), names.append(name)
    return MessageEvent(text=text, source=source, message_id="m", message_type=MessageType.DOCUMENT,
                        media_urls=urls, media_types=types, media_filenames=names)


async def _resolve(event, receiver):
    runner = GatewayRunner(config=GatewayConfig())
    runner._session_state("key").turn.agent = receiver
    return await runner._resolve_busy_steer_or_redirect(event, "key", "steer", receiver)


@pytest.mark.asyncio
async def test_a_contact_card_with_a_caption_steers_into_the_running_turn(tmp_path):
    event = _event(tmp_path, "Email this to me too", [("McCall, Jonathan.vcf", "text/vcard")])
    receiver = Receiver()
    outcome = await _resolve(event, receiver)
    assert outcome.steered and outcome.effective_mode == "steer"
    assert "[The user sent a text document: 'McCall_ Jonathan.vcf'. It is saved at:" in receiver.payload
    assert receiver.payload.endswith("Email this to me too")


@pytest.mark.asyncio
async def test_a_caption_less_pdf_still_steers_as_its_note(tmp_path):
    event = _event(tmp_path, "", [("scan.pdf", "application/pdf")])
    receiver = Receiver()
    outcome = await _resolve(event, receiver)
    assert outcome.steered
    assert "[The user sent a document: 'scan.pdf'." in receiver.payload


@pytest.mark.asyncio
@pytest.mark.parametrize("other", [("clip.mp4", "video/mp4"), ("photo.png", "image/png"), ("song.mp3", "audio/mpeg")])
async def test_a_document_beside_other_media_keeps_the_message_queued(tmp_path, other):
    event = _event(tmp_path, "both", [("card.vcf", "text/vcard"), other])
    receiver = Receiver()
    outcome = await _resolve(event, receiver)
    assert not outcome.steered and outcome.effective_mode == "queue"
    assert receiver.payload is None


@pytest.mark.asyncio
async def test_a_refused_document_steer_falls_back_to_queue_with_the_file_kept(tmp_path):
    event = _event(tmp_path, "Email this", [("card.vcf", "text/vcard")])
    urls = list(event.media_urls)
    outcome = await _resolve(event, Receiver(accept=False))
    assert not outcome.steered and outcome.effective_mode == "queue"
    assert event.media_urls == urls and event.text == "Email this"
