"""An empty pre-projection FTS index must migrate without losing its savepoint.

Fork regression coverage (originally against the retired ``hermes_state_schema`` fix); v1 carries the
savepoint fix in ``persistence/sqlite/_schema.py``, so this exercises upstream's store directly.
"""

import sqlite3

import pytest

from persistence.sqlite import _schema
from persistence.sqlite._holder import StoreHolder
from persistence.sqlite.conversation._store.messages import append_message
from persistence.sqlite.conversation._store.search import search_messages
from persistence.sqlite.conversation._store.sessions import create_session, get_session


def _rewind_empty_index(db):
    if not db._fts_enabled:
        pytest.skip("SQLite FTS5 unavailable")
    db._conn.execute("DROP TABLE messages_fts")
    db._conn.execute(
        "CREATE VIRTUAL TABLE messages_fts USING fts5("
        "content, tool_name, tool_calls, content='messages', content_rowid='id')"
    )
    db._conn.commit()


@pytest.mark.parametrize("existing_session", [False, True])
def test_empty_old_index_opens_and_indexes_new_messages(tmp_path, existing_session):
    path = tmp_path / "state.db"
    first = StoreHolder(db_path=path)
    try:
        if existing_session:
            create_session(first, "retained", source="cli")
        _rewind_empty_index(first)
    finally:
        first.close()

    migrated = StoreHolder(db_path=path)
    try:
        if existing_session:
            assert get_session(migrated, "retained") is not None
        create_session(migrated, "new", source="cli")
        append_message(migrated, "new", "user", "empty migration searchable")
        assert search_messages(migrated, "searchable")
        migrated._conn.execute(
            "INSERT INTO messages_fts(messages_fts, rank) VALUES('integrity-check', 1)"
        )
    finally:
        migrated.close()


def test_empty_alignment_failure_restores_original_index(tmp_path, monkeypatch):
    db = StoreHolder(db_path=tmp_path / "state.db")
    try:
        _rewind_empty_index(db)
        original = db._conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'messages_fts'"
        ).fetchone()[0]

        def fail_ddl(_cursor, _ddl):
            raise sqlite3.OperationalError("injected DDL failure")

        monkeypatch.setattr(_schema, "_execute_ddl_script_transactional", fail_ddl)
        with pytest.raises(sqlite3.OperationalError, match="injected DDL failure"):
            _schema._migrate_misaligned_fts_source(db, db._conn.cursor(), legacy=False)
        restored = db._conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'messages_fts'"
        ).fetchone()[0]
        assert restored == original
        db._conn.execute(
            "INSERT INTO messages_fts(messages_fts, rank) VALUES('integrity-check', 1)"
        )
    finally:
        db.close()
