from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import importlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from hermes_cli.plugins import PluginManager


plugin = importlib.import_module("plugins.zhaan_orchestration")
store_mod = importlib.import_module("plugins.zhaan_orchestration.store")
webhook = importlib.import_module("plugins.zhaan_orchestration.webhook")
shared_update = importlib.import_module("plugins.zhaan_orchestration.shared_update")
processor = importlib.import_module("plugins.zhaan_orchestration.processor")
worker_mod = importlib.import_module("plugins.zhaan_orchestration.worker")
document_return = importlib.import_module("plugins.zhaan_orchestration.document_return")


def test_email_child_does_not_inherit_gateway_identity(monkeypatch):
    monkeypatch.setenv("_HERMES_GATEWAY", "1")
    monkeypatch.setenv("ZHAAN_TEST_VALUE", "kept")
    environment = processor.child_environment()
    assert "_HERMES_GATEWAY" not in environment
    assert environment["ZHAAN_TEST_VALUE"] == "kept"


def test_processor_resolves_host_local_hermes_command(tmp_path, monkeypatch):
    air_hermes = tmp_path / "bin/hermes"
    air_hermes.parent.mkdir()
    air_hermes.write_text("#!/bin/sh\n")
    air_hermes.chmod(0o700)
    monkeypatch.delenv("ZHAAN_HERMES_COMMAND", raising=False)
    monkeypatch.setattr(processor.shutil, "which", lambda command: str(air_hermes))

    service = processor.Processor(object(), tmp_path)

    assert service.hermes_command == str(air_hermes)


def test_disabled_by_default_registers_no_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    manager = PluginManager()
    manager.discover_and_load()
    loaded = manager._plugins["zhaan_orchestration"]
    assert not loaded.enabled
    assert loaded.tools_registered == []


def test_signature_timestamp_and_replay_queue(tmp_path):
    secret_raw = b"test secret"
    secret = "whsec_" + base64.b64encode(secret_raw).decode()
    now = dt.datetime.now(dt.UTC)
    timestamp = str(int(now.timestamp()))
    body = json.dumps({"event_id": "evt", "message": {"message_id": "msg", "thread_id": "thr", "inbox_id": "in"}}).encode()
    webhook_id = "wh_1"
    digest = base64.b64encode(hmac.new(secret_raw, f"{webhook_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()).decode()
    headers = {"svix-id": webhook_id, "svix-timestamp": timestamp, "svix-signature": f"v1,{digest}"}
    assert webhook.verify_svix(body, headers, secret, now=now) == webhook_id
    with pytest.raises(ValueError):
        webhook.verify_svix(body + b"x", headers, secret, now=now)
    with pytest.raises(ValueError):
        webhook.verify_svix(body, headers, secret, now=now + dt.timedelta(minutes=6))

    store = store_mod.Store(tmp_path / "queue.sqlite")
    payload = {"event_id": "evt", "message": {"message_id": "msg", "thread_id": "thr", "inbox_id": "in"}}
    assert store.enqueue(webhook_id, payload, "person@example.com") == "queued"
    assert store.enqueue(webhook_id, payload, "person@example.com") == "duplicate"
    assert store.counts() == {"queued": 1}


def test_stable_email_sessions(tmp_path):
    store = store_mod.Store(tmp_path / "state.sqlite")
    assert store.session_for_email_thread("a") == store.session_for_email_thread("a")


def test_existing_orchestration_database_migrates_for_content_dedup(tmp_path):
    path = tmp_path / "state.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript(store_mod.SCHEMA)

    store_mod.Store(path)

    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(ingress_events)")}
        indexes = {row[1] for row in db.execute("PRAGMA index_list(ingress_events)")}
    assert {"content_fingerprint", "duplicate_of_event_id"} <= columns
    assert "ingress_events_content_fingerprint" in indexes


def test_queue_claim_retry_recovery_and_completion(tmp_path):
    store = store_mod.Store(tmp_path / "state.sqlite")
    payload = {"event_id": "evt", "message": {"message_id": "msg", "thread_id": "thr", "inbox_id": "in"}}
    store.enqueue("wh", payload, "person@example.com")
    item = store.claim_next("worker")
    assert item["event_id"] == "evt"
    assert store.claim_next("other") is None
    assert store.recover_processing() == 1
    item = store.claim_next("worker")
    assert item["attempts"] == 2
    assert store.fail("evt", "temporary", delay_seconds=0) == "retry"
    assert store.claim_next("worker") is not None
    store.complete("evt")
    assert store.counts() == {"complete": 1}


def test_content_claim_waits_then_marks_cross_forward_duplicate(tmp_path):
    store = store_mod.Store(tmp_path / "state.sqlite")
    for number in (1, 2):
        payload = {
            "event_id": f"evt{number}",
            "message": {"message_id": f"msg{number}", "thread_id": f"thr{number}", "inbox_id": "in"},
        }
        store.enqueue(f"wh{number}", payload, f"person{number}@example.com")

    assert store.claim_content("evt1", "same") == ("owner", "evt1")
    assert store.claim_content("evt2", "same") == ("wait", "evt1")
    store.complete("evt1")
    assert store.claim_content("evt2", "same") == ("duplicate", "evt1")


def test_failed_content_owner_releases_fingerprint(tmp_path):
    store = store_mod.Store(tmp_path / "state.sqlite")
    for number in (1, 2):
        payload = {
            "event_id": f"evt{number}",
            "message": {"message_id": f"msg{number}", "thread_id": f"thr{number}", "inbox_id": "in"},
        }
        store.enqueue(f"wh{number}", payload, "person@example.com")
    store.claim_content("evt1", "same")
    for _ in range(5):
        store.claim_next("worker")
        status = store.fail("evt1", "broken", delay_seconds=0)
    assert status == "failed"
    assert store.claim_content("evt2", "same") == ("owner", "evt2")


def test_worker_processes_canonical_email_once_and_replies_to_duplicate(tmp_path):
    store = store_mod.Store(tmp_path / "state.sqlite")
    for number in (1, 2):
        payload = {
            "event_id": f"evt{number}",
            "message": {"message_id": f"msg{number}", "thread_id": f"thr{number}", "inbox_id": "in"},
        }
        store.enqueue(f"wh{number}", payload, f"person{number}@example.com")

    class Processor:
        def __init__(self):
            self.processed = []
            self.duplicates = []

        def prepare(self, _item):
            return SimpleNamespace(fingerprint="same")

        def process(self, item, _session_id, _prepared):
            self.processed.append(item["event_id"])

        def reply_duplicate(self, item, owner_id):
            self.duplicates.append((item["event_id"], owner_id))

    processor_service = Processor()
    worker = worker_mod.Worker(store, processor_service)
    assert worker.run_once()
    assert worker.run_once()
    assert processor_service.processed == ["evt1"]
    assert processor_service.duplicates == [("evt2", "evt1")]
    assert store.counts() == {"complete": 2}


def test_discord_unknown_user_is_dropped(tmp_path, monkeypatch):
    people = tmp_path / "people.yaml"
    people.write_text(yaml.safe_dump({"people": [{"id": "willy", "participant": True, "channels": {"discord_user_id": "42"}}]}))
    monkeypatch.setenv("ZHAAN_PEOPLE_REGISTRY", str(people))
    monkeypatch.setenv("ZHAAN_DISCORD_COORDINATION_CHANNEL_ID", "main")
    source = type("Source", (), {
        "platform": "discord", "user_id": "99", "chat_type": "group",
        "chat_id": "main",
    })()
    event = type("Event", (), {"source": source})()
    assert plugin.pre_gateway_dispatch(event)["action"] == "skip"
    source.user_id = "42"
    assert plugin.pre_gateway_dispatch(event)["action"] == "allow"
    source.chat_type = "thread"
    source.chat_id = "old-thread"
    assert plugin.pre_gateway_dispatch(event) == {
        "action": "skip", "reason": "discord-main-channel-only",
    }


def test_register_derives_adapter_discord_allowlist_from_people(tmp_path, monkeypatch):
    people = tmp_path / "people.yaml"
    people.write_text(yaml.safe_dump({"people": [
        {"id": "willy", "participant": True, "channels": {"discord_user_id": "42"}},
        {"id": "other", "participant": True, "channels": {"discord_user_id": "7"}},
        {"id": "child", "participant": False},
    ]}))
    monkeypatch.setenv("ZHAAN_PEOPLE_REGISTRY", str(people))
    monkeypatch.delenv("DISCORD_ALLOWED_USERS", raising=False)
    monkeypatch.setattr(plugin, "_start_server", lambda: None)
    hooks = []
    tools = []
    platforms = []
    context = type("Context", (), {
        "register_hook": lambda self, name, hook: hooks.append((name, hook)),
        "register_tool": lambda self, **kwargs: tools.append(kwargs),
        "register_platform": lambda self, **kwargs: platforms.append(kwargs),
    })()

    plugin.register(context)

    assert "DISCORD_ALLOWED_USERS" not in os.environ
    from gateway.config import PlatformConfig
    adapter = platforms[0]["adapter_factory"](PlatformConfig(token="synthetic-discord"))
    assert adapter._get_allowed_users() == {"42", "7"}
    assert adapter.config.extra["allow_from"] == ["42", "7"]
    assert adapter._is_sender_authorized("outsider", "group", "main") is False
    assert hooks == [("pre_gateway_dispatch", plugin.pre_gateway_dispatch)]
    assert [item["name"] for item in tools] == ["post_shared_update", "return_archived_document"]
    schema = tools[0]["schema"]["parameters"]
    assert schema["required"] == ["message"]
    assert set(schema["properties"]) == {"message"}
    document_schema = tools[1]["schema"]["parameters"]
    assert document_schema["required"] == ["document_id"]
    assert set(document_schema["properties"]) == {"document_id"}


def test_register_starts_ingress_only_in_gateway(tmp_path, monkeypatch):
    people = tmp_path / "people.yaml"
    people.write_text(yaml.safe_dump({"people": [
        {"id": "willy", "participant": True, "channels": {"discord_user_id": "42"}},
    ]}))
    monkeypatch.setenv("ZHAAN_PEOPLE_REGISTRY", str(people))
    starts = []
    monkeypatch.setattr(plugin, "_start_server", lambda: starts.append(True))
    context = type("Context", (), {
        "register_hook": lambda self, *_: None,
        "register_tool": lambda self, **_: None,
        "register_platform": lambda self, **_: None,
    })()

    monkeypatch.delenv("_HERMES_GATEWAY", raising=False)
    monkeypatch.setattr(plugin.sys, "argv", ["hermes", "--profile", "zhaan", "chat", "-q", "hello"])
    plugin.register(context)
    assert starts == []

    monkeypatch.setattr(plugin.sys, "argv", ["hermes", "--profile", "zhaan", "gateway", "run"])
    plugin.register(context)
    assert starts == [True]

    starts.clear()
    monkeypatch.setattr(plugin.sys, "argv", ["hermes", "--profile", "zhaan", "chat", "-q", "hello"])
    monkeypatch.setenv("_HERMES_GATEWAY", "1")
    plugin.register(context)
    assert starts == [True]


def cataloged_document(tmp_path, *, contents=b"photo", archive_path=None, digest=None):
    actual_digest = hashlib.sha256(contents).hexdigest()
    relative = archive_path or f"documents/archive/sha256/{actual_digest[:2]}/{actual_digest}/Image.jpeg"
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    catalog = tmp_path / "documents" / "CATALOG.md"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text(
        "# Document Catalog\n\n## doc-20260804-photo — Image.jpeg\n\n"
        f"- Archive path: `{relative}`\n- SHA-256: `{digest or actual_digest}`\n",
        encoding="utf-8",
    )
    return path, actual_digest


def test_document_resolution_enforces_catalog_path_and_hash(tmp_path):
    path, digest = cataloged_document(tmp_path)
    assert document_return.resolve_document(tmp_path, "doc-20260804-photo") == (path, digest)
    with pytest.raises(ValueError, match="invalid document ID"):
        document_return.resolve_document(tmp_path, "../../secret")

    cataloged_document(tmp_path, contents=b"changed", digest="0" * 64)
    with pytest.raises(ValueError, match="integrity"):
        document_return.resolve_document(tmp_path, "doc-20260804-photo")

    outside = tmp_path / "outside.jpeg"
    outside.write_bytes(b"outside")
    cataloged_document(
        tmp_path, contents=b"outside", archive_path="outside.jpeg",
        digest=hashlib.sha256(b"outside").hexdigest(),
    )
    with pytest.raises(ValueError, match="outside"):
        document_return.resolve_document(tmp_path, "doc-20260804-photo")


def test_document_return_prepares_agentmail_manifest(tmp_path, monkeypatch):
    path, digest = cataloged_document(tmp_path)
    manifest = tmp_path / "state" / "attachment.json"
    monkeypatch.setenv("ZHAAN_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZHAAN_AGENTMAIL_SESSION_ID", "email-session")
    monkeypatch.setenv("ZHAAN_AGENTMAIL_ATTACHMENT_MANIFEST", str(manifest))
    result = json.loads(document_return.return_archived_document_tool(
        {"document_id": "doc-20260804-photo"}, session_id="email-session",
    ))
    assert result == {
        "success": True, "channel": "agentmail", "attachment_prepared": True,
        "document_id": "doc-20260804-photo",
    }
    assert json.loads(manifest.read_text()) == {
        "document_id": "doc-20260804-photo", "path": str(path), "sha256": digest,
    }


def test_document_return_uploads_to_discord_main_channel(tmp_path, monkeypatch):
    cataloged_document(tmp_path)
    monkeypatch.setenv("ZHAAN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ZHAAN_AGENTMAIL_ATTACHMENT_MANIFEST", raising=False)
    monkeypatch.setattr(document_return, "SessionDB", lambda: type("DB", (), {
        "get_session": lambda self, _session_id: {
            "source": "discord", "chat_id": "channel", "thread_id": "thread",
        }
    })())
    from plugins.zhaan_orchestration.shared_update import SharedUpdateService
    monkeypatch.setattr(SharedUpdateService, "_token", staticmethod(lambda: "token"))
    monkeypatch.setattr(
        shared_update,
        "configured_service",
        lambda: type("Service", (), {"channel_id": "main-channel"})(),
    )
    captured = {}
    response = type("Response", (), {
        "status_code": 200, "json": lambda self: {"id": "message"},
    })()
    def post(url, **kwargs):
        captured.update(url=url, **kwargs)
        return response
    monkeypatch.setattr(document_return.requests, "post", post)
    result = json.loads(document_return.return_archived_document_tool(
        {"document_id": "doc-20260804-photo"}, session_id="discord-session",
    ))
    assert result["success"] and result["message_id"] == "message"
    assert captured["url"].endswith("/channels/main-channel/messages")
    assert captured["headers"] == {"Authorization": "Bot token"}
    assert captured["files"]["files[0]"][0] == "Image.jpeg"


def test_staging_cleanup_requires_identical_archived_copy(tmp_path):
    service = processor.Processor(object(), tmp_path)
    staging = tmp_path / "inbox" / "agentmail" / "message" / "Image.jpeg"
    staging.parent.mkdir(parents=True)
    staging.write_bytes(b"photo")
    relative = str(staging.relative_to(tmp_path))
    with pytest.raises(RuntimeError, match="not archived"):
        service._remove_archived_staging_attachments([relative])
    assert staging.exists()

    digest = hashlib.sha256(b"photo").hexdigest()
    archived = tmp_path / "documents" / "archive" / "sha256" / digest[:2] / digest / "Image.jpeg"
    archived.parent.mkdir(parents=True)
    shutil.copyfile(staging, archived)
    service._remove_archived_staging_attachments([relative])
    assert not staging.exists()
    assert not staging.parent.exists()


def test_attachment_staging_disambiguates_duplicate_filenames(tmp_path, monkeypatch):
    class Client:
        def attachment_url(self, _inbox_id, _message_id, attachment_id):
            return "https://attachments.example/" + attachment_id

    contents = {
        "https://attachments.example/first": b"first image",
        "https://attachments.example/second": b"second image",
    }
    monkeypatch.setattr(processor, "download_signed_attachment", lambda url, **_kwargs: contents[url])
    service = processor.Processor(Client(), tmp_path)
    message = {
        "inbox_id": "familyassistant@example.com",
        "message_id": "message",
        "attachments": [
            {"attachment_id": "first", "filename": "image.png"},
            {"attachment_id": "second", "filename": "image.png"},
        ],
    }

    attachments = service._download_attachments(message)

    assert attachments == [
        "inbox/agentmail/message/image.png",
        "inbox/agentmail/message/image-2.png",
    ]
    assert (tmp_path / attachments[0]).read_bytes() == b"first image"
    assert (tmp_path / attachments[1]).read_bytes() == b"second image"

    for relative in attachments:
        staged = tmp_path / relative
        digest = hashlib.sha256(staged.read_bytes()).hexdigest()
        archived = (
            tmp_path / "documents" / "archive" / "sha256" / digest[:2]
            / digest / staged.name
        )
        archived.parent.mkdir(parents=True)
        shutil.copyfile(staged, archived)

    service._remove_archived_staging_attachments(attachments)
    assert not (tmp_path / "inbox" / "agentmail" / "message").exists()

class FakeSessionDB:
    def __init__(self, *, fail_append=False):
        self.sessions = []
        self.peers = []
        self.messages = []
        self.current = None
        self.promoted = []
        self.fail_append = fail_append

    def create_session(self, session_id, source, **kwargs):
        self.sessions.append((session_id, source, kwargs))
        week_start = dt.date.fromisoformat(session_id.removeprefix("zhaan-week-"))
        self.current = {
            "id": session_id,
            "started_at": dt.datetime(
                week_start.year, week_start.month, week_start.day, 21, 30,
                tzinfo=dt.UTC,
            ).timestamp(),
        }

    def find_latest_gateway_session_for_peer(self, **_kwargs):
        return self.current

    def promote_to_session_reset(self, session_id, reason):
        self.promoted.append((session_id, reason))
        if self.current and self.current["id"] == session_id:
            self.current = None
        return True

    def reopen_session(self, _session_id):
        return None

    def record_gateway_session_peer(self, session_id, **kwargs):
        self.peers.append((session_id, kwargs))

    def append_message(self, **kwargs):
        if self.fail_append:
            raise RuntimeError("state unavailable")
        self.messages.append({"id": len(self.messages) + 1, **kwargs})

    def get_messages(self, session_id, *, latest=False, limit=None, after_id=None, **_kwargs):
        rows = [m for m in self.messages if m.get("session_id") == session_id]
        if after_id is not None:
            rows = [m for m in rows if m["id"] > after_id]
        if latest and limit:
            rows = rows[-limit:]
        return rows

    def close(self):
        return None


def test_shared_update_uses_one_main_channel_weekly_session_and_mirrors(tmp_path):
    store = store_mod.Store(tmp_path / "orchestration.sqlite")
    sent = []
    db = FakeSessionDB()

    def send(target, message):
        sent.append((target, message))
        return {"success": True, "message_id": "789"}

    service = shared_update.SharedUpdateService(
        store, tmp_path, channel_id="123", send_message=send,
        session_db_factory=lambda: db,
    )
    instant = dt.datetime(2026, 8, 4, 16, tzinfo=dt.UTC)
    first = service.post("School closes at 2 PM.", now=instant)
    second = service.post("Pickup is at the west door.", now=instant)

    assert first["success"] and first["context_mirrored"]
    assert second["success"] and second["context_mirrored"]
    assert sent == [
        ("discord:123", "School closes at 2 PM."),
        ("discord:123", "Pickup is at the west door."),
    ]
    assert [item["content"] for item in db.messages] == [
        "School closes at 2 PM.", "Pickup is at the west door.",
    ]
    assert [item[0] for item in db.sessions] == ["zhaan-week-2026-08-02"]
    assert first["week_start"] == "2026-08-02"
    assert first["channel_id"] == "123"


def test_shared_update_rotates_at_sunday_evening_review_boundary(tmp_path):
    store = store_mod.Store(tmp_path / "orchestration.sqlite")
    db = FakeSessionDB()
    service = shared_update.SharedUpdateService(
        store, tmp_path, channel_id="123",
        send_message=lambda *_: {"success": True, "message_id": "789"},
        session_db_factory=lambda: db,
    )
    eastern = shared_update.ZoneInfo("America/New_York")

    before = service.post(
        "Before", now=dt.datetime(2026, 8, 9, 17, 29, tzinfo=eastern)
    )
    after = service.post(
        "Review", now=dt.datetime(2026, 8, 9, 17, 30, tzinfo=eastern)
    )

    assert before["session_id"] == "zhaan-week-2026-08-02"
    assert after["session_id"] == "zhaan-week-2026-08-09"
    assert db.promoted == [("zhaan-week-2026-08-02", "weekly_reset")]


def test_shared_update_reports_visible_but_unmirrored_partial_failure(tmp_path):
    store = store_mod.Store(tmp_path / "orchestration.sqlite")
    db = FakeSessionDB(fail_append=True)

    service = shared_update.SharedUpdateService(
        store, tmp_path, channel_id="123",
        send_message=lambda *_: {"success": True, "message_id": "789"},
        session_db_factory=lambda: db,
    )
    result = service.post(
        "Update", now=dt.datetime(2026, 8, 4, 16, tzinfo=dt.UTC)
    )
    assert not result["success"]
    assert result["discord_sent"]
    assert not result["context_mirrored"]
    assert result["message_id"] == "789"


@pytest.mark.parametrize("native_mirrored,landed_in", [
    (False, None),
    (True, "current"),
    (True, "zhaan-week-2026-10-18"),  # Nov 21: origin mirror chose an ended week
])
def test_shared_update_native_sender_preserves_single_weekly_mirror(tmp_path, monkeypatch, native_mirrored, landed_in):
    from gateway.outbound import send

    monkeypatch.setitem(sys.modules, "tools.send_message_tool", None)  # the pre-move path must not be used
    assert Path(send.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2])
    assert Path(shared_update.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2])
    calls = []
    def native_send(args):
        calls.append(args)
        if landed_in:
            target = db.current["id"] if landed_in == "current" else landed_in
            db.append_message(session_id=target, role="assistant", content=args["message"])
        return json.dumps({"success": True, "message_id": "789", "mirrored": native_mirrored})

    monkeypatch.setattr(send, "send_message_tool", native_send)
    db = FakeSessionDB()
    service = shared_update.SharedUpdateService(
        store_mod.Store(tmp_path / "orchestration.sqlite"), tmp_path,
        channel_id="123", session_db_factory=lambda: db,
    )
    result = service.post("Prepared brief", now=dt.datetime(2026, 11, 19, 12, tzinfo=dt.UTC))
    assert result["success"] and result["discord_sent"] and result["context_mirrored"]
    assert result["message_id"] == "789"
    assert calls == [{"action": "send", "target": "discord:123", "message": "Prepared brief"}]
    current = [m["content"] for m in db.messages if m["session_id"] == result["session_id"]]
    assert current == ["Prepared brief"]  # exactly once in the resolved week, however the mirror went


def test_shared_update_does_not_trust_mirror_it_cannot_verify(tmp_path):
    db = FakeSessionDB()
    db.get_messages = None  # state reads unavailable: append rather than claim an unverified mirror
    service = shared_update.SharedUpdateService(
        store_mod.Store(tmp_path / "orchestration.sqlite"), tmp_path, channel_id="123",
        send_message=lambda *_: {"success": True, "message_id": "789", "mirrored": True},
        session_db_factory=lambda: db,
    )
    result = service.post("Update", now=dt.datetime(2026, 11, 21, 12, tzinfo=dt.UTC))
    assert result["success"] and result["context_mirrored"]
    assert [m["content"] for m in db.messages] == ["Update"]


def test_shared_update_native_sender_failure_does_not_retry_or_mirror(tmp_path, monkeypatch):
    from gateway.outbound import send

    monkeypatch.setitem(sys.modules, "tools.send_message_tool", None)  # the pre-move path must not be used
    assert Path(send.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2])
    assert Path(shared_update.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2])
    calls = []
    def native_send(args):
        calls.append(args)
        return json.dumps({"success": False, "error": "transport unavailable"})

    monkeypatch.setattr(send, "send_message_tool", native_send)
    db = FakeSessionDB()
    service = shared_update.SharedUpdateService(
        store_mod.Store(tmp_path / "orchestration.sqlite"), tmp_path,
        channel_id="123", session_db_factory=lambda: db,
    )
    result = service.post("Prepared brief", now=dt.datetime(2026, 11, 19, 12, tzinfo=dt.UTC))
    assert not result["success"] and not result["discord_sent"] and not result["context_mirrored"]
    assert result["error"] == "transport unavailable"
    assert len(calls) == 1
    assert db.messages == []
