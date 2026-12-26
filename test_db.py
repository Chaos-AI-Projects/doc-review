"""Tests for the SQLite comment data layer."""

import sqlite3
import tempfile
import typing
from pathlib import Path

import pytest

from db import (
    create_comment,
    get_comment,
    get_connection,
    get_replies,
    init_db,
    list_comments,
    resolve_comment,
    set_comment_anchor_text,
    set_comment_block_id,
    unresolve_comment,
)


@pytest.fixture
def conn():
    """In-memory SQLite connection with schema initialized."""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    init_db(c)
    return c


def _make_comment(conn, **overrides):
    defaults = dict(
        file_id="abc123",
        line_start=10,
        line_end=10,
        author="tester",
        body="a comment",
        parent_id=None,
    )
    defaults.update(overrides)
    return create_comment(conn, **defaults)


class TestCreateComment:
    def test_basic_create(self, conn):
        c = _make_comment(conn)
        assert c["id"] == 1
        assert c["file_id"] == "abc123"
        assert c["line_start"] == 10
        assert c["line_end"] == 10
        assert c["author"] == "tester"
        assert c["body"] == "a comment"
        assert c["parent_id"] is None
        assert c["resolved"] == 0

    def test_auto_increment_id(self, conn):
        c1 = _make_comment(conn, body="first")
        c2 = _make_comment(conn, body="second")
        assert c2["id"] == c1["id"] + 1

    def test_timestamps_set(self, conn):
        c = _make_comment(conn)
        assert c["created_at"] is not None
        assert c["updated_at"] is not None


class TestListComments:
    def test_list_by_file_id(self, conn):
        _make_comment(conn, file_id="f1", line_start=1, line_end=1)
        _make_comment(conn, file_id="f1", line_start=5, line_end=5)
        _make_comment(conn, file_id="f2", line_start=1, line_end=1)
        result = list_comments(conn, "f1")
        assert len(result) == 2
        assert all(c["file_id"] == "f1" for c in result)

    def test_list_empty(self, conn):
        result = list_comments(conn, "nonexistent")
        assert result == []

    def test_filter_by_line_range(self, conn):
        _make_comment(conn, file_id="f1", line_start=1, line_end=3)
        _make_comment(conn, file_id="f1", line_start=5, line_end=7)
        _make_comment(conn, file_id="f1", line_start=10, line_end=12)
        # Query lines 4-8 — should match the comment on lines 5-7
        result = list_comments(conn, "f1", line_start=4, line_end=8)
        assert len(result) == 1
        assert result[0]["line_start"] == 5

    def test_filter_overlapping_ranges(self, conn):
        _make_comment(conn, file_id="f1", line_start=1, line_end=10)
        _make_comment(conn, file_id="f1", line_start=8, line_end=15)
        _make_comment(conn, file_id="f1", line_start=20, line_end=25)
        # Query lines 5-12 — should match first two
        result = list_comments(conn, "f1", line_start=5, line_end=12)
        assert len(result) == 2

    def test_exclude_resolved(self, conn):
        c1 = _make_comment(conn, file_id="f1", body="open")
        c2 = _make_comment(conn, file_id="f1", body="will resolve")
        resolve_comment(conn, c2["id"])
        result = list_comments(conn, "f1", include_resolved=False)
        assert len(result) == 1
        assert result[0]["body"] == "open"

    def test_include_resolved(self, conn):
        _make_comment(conn, file_id="f1", body="open")
        c2 = _make_comment(conn, file_id="f1", body="resolved")
        resolve_comment(conn, c2["id"])
        result = list_comments(conn, "f1", include_resolved=True)
        assert len(result) == 2


class TestResolveComment:
    def test_resolve(self, conn):
        c = _make_comment(conn)
        resolved = resolve_comment(conn, c["id"])
        assert resolved["resolved"] == 1

    def test_unresolve(self, conn):
        c = _make_comment(conn)
        resolve_comment(conn, c["id"])
        unresolved = unresolve_comment(conn, c["id"])
        assert unresolved["resolved"] == 0

    def test_resolve_nonexistent(self, conn):
        result = resolve_comment(conn, 9999)
        assert result is None


class TestGetComment:
    def test_get_existing(self, conn):
        c = _make_comment(conn)
        fetched = get_comment(conn, c["id"])
        assert fetched["id"] == c["id"]
        assert fetched["body"] == c["body"]

    def test_get_nonexistent(self, conn):
        assert get_comment(conn, 9999) is None


class TestReplyThreading:
    def test_create_reply(self, conn):
        parent = _make_comment(conn, body="parent")
        reply = _make_comment(conn, body="reply", parent_id=parent["id"])
        assert reply["parent_id"] == parent["id"]

    def test_get_replies(self, conn):
        parent = _make_comment(conn, body="parent")
        _make_comment(conn, body="reply1", parent_id=parent["id"])
        _make_comment(conn, body="reply2", parent_id=parent["id"])
        replies = get_replies(conn, parent["id"])
        assert len(replies) == 2
        assert replies[0]["body"] == "reply1"
        assert replies[1]["body"] == "reply2"

    def test_no_replies(self, conn):
        parent = _make_comment(conn)
        replies = get_replies(conn, parent["id"])
        assert replies == []


class TestFilePath:
    """Tests for the file_path column — schema migration and persistence."""

    def test_file_path_column_exists_new_db(self, conn):
        """New databases should have the file_path column."""
        cur = conn.execute("PRAGMA table_info(comments)")
        columns = {row[1] for row in cur.fetchall()}
        assert "file_path" in columns

    def test_file_path_stored_on_create(self, conn):
        """create_comment with file_path should persist it."""
        c = create_comment(
            conn,
            file_id="blob123",
            line_start=5,
            line_end=5,
            author="tester",
            body="path test",
            file_path="docs/readme.md",
        )
        assert c["file_path"] == "docs/readme.md"

    def test_file_path_nullable(self, conn):
        """create_comment without file_path should store NULL (backward-compat)."""
        c = _make_comment(conn)
        assert c["file_path"] is None

    def test_migrate_existing_db_adds_file_path(self):
        """An existing DB without file_path should gain the column after init_db."""
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            # Create a legacy DB without the file_path column
            legacy_conn = sqlite3.connect(str(db_path))
            legacy_conn.execute("""
                CREATE TABLE comments (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id     TEXT    NOT NULL,
                    line_start  INTEGER NOT NULL,
                    line_end    INTEGER NOT NULL,
                    author      TEXT    NOT NULL,
                    body        TEXT    NOT NULL,
                    parent_id   INTEGER,
                    resolved    INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL,
                    FOREIGN KEY (parent_id) REFERENCES comments(id)
                )
            """)
            legacy_conn.execute("""
                INSERT INTO comments (file_id, line_start, line_end, author, body,
                                      parent_id, resolved, created_at, updated_at)
                VALUES ('old_blob', 1, 1, 'alice', 'old comment', NULL, 0,
                        '2026-01-01T00:00:00', '2026-01-01T00:00:00')
            """)
            legacy_conn.commit()
            legacy_conn.close()

            # Now open with our code — should migrate
            conn = get_connection(db_path)
            init_db(conn)

            # Column should exist
            cur = conn.execute("PRAGMA table_info(comments)")
            columns = {row[1] for row in cur.fetchall()}
            assert "file_path" in columns

            # Existing row should have file_path = NULL
            row = conn.execute("SELECT file_path FROM comments WHERE id=1").fetchone()
            assert row[0] is None

            conn.close()

    def test_file_path_index_exists(self, conn):
        """The idx_comments_file_path index should be created."""
        cur = conn.execute("PRAGMA index_list(comments)")
        index_names = {row[1] for row in cur.fetchall()}
        assert "idx_comments_file_path" in index_names


class TestGetConnection:
    def test_creates_file(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test.db"
            conn = get_connection(db_path)
            init_db(conn)
            conn.close()
            assert db_path.exists()


class TestBlockId:
    """Content-derived block anchoring (#465, Phase 1)."""

    def test_block_id_column_exists(self, conn):
        cols = {row[1] for row in conn.execute("PRAGMA table_info(comments)")}
        assert "block_id" in cols

    def test_block_id_index_exists(self, conn):
        names = {row[1] for row in conn.execute("PRAGMA index_list(comments)")}
        assert "idx_comments_block_id" in names

    def test_create_comment_persists_block_id(self, conn):
        c = _make_comment(conn, block_id="abcdef0123456789-1")
        assert c["block_id"] == "abcdef0123456789-1"
        assert get_comment(conn, c["id"])["block_id"] == "abcdef0123456789-1"

    def test_block_id_defaults_to_null(self, conn):
        assert _make_comment(conn)["block_id"] is None

    def test_set_comment_block_id_backfills(self, conn):
        c = _make_comment(conn)
        set_comment_block_id(conn, c["id"], "0011223344556677-1", 9)
        after = get_comment(conn, c["id"])
        assert after["block_id"] == "0011223344556677-1"
        assert after["block_offset"] == 9, (
            "the id without the offset it was resolved at cannot place a comment "
            "inside its block"
        )

    def test_set_comment_block_id_leaves_anchor_untouched(self, conn):
        """Backfill is bookkeeping: it must not move the comment or its anchor."""
        c = _make_comment(conn, line_start=10, line_end=12, anchor_commit="deadbeef")
        set_comment_block_id(conn, c["id"], "0011223344556677-1", 9)
        after = get_comment(conn, c["id"])
        assert (after["line_start"], after["line_end"]) == (10, 12)
        assert after["anchor_commit"] == "deadbeef"
        assert after["updated_at"] == c["updated_at"]

    def test_backfill_stores_a_missing_offset_as_null(self, conn):
        """A block that normalizes to nothing has no line to name.

        ``normalized_offset()`` returns None for exactly that block, and the
        server backfill hands its result straight to this function
        (``_resolve_comment_blocks`` in server.py).  The row must still learn
        its ``block_id`` — the id is what places the comment, the offset only
        says how far in — so a missing offset is stored as NULL rather than
        being coerced to 0, which would be a real offset meaning "first line".
        """
        c = _make_comment(conn)
        set_comment_block_id(conn, c["id"], "0011223344556677-1", None)
        after = get_comment(conn, c["id"])
        assert after["block_id"] == "0011223344556677-1"
        assert after["block_offset"] is None

    def test_backfill_offset_annotation_admits_none(self):
        """The signature has to admit the None its only caller can pass.

        Storing NULL works whatever the annotation says — Python does not
        enforce it — so this is the assertion that catches the mismatch a
        reader or a type checker would trip over: ``create_comment`` already
        declares ``block_offset: int | None``, and a caller trusting ``int``
        here would guard against a value the backfill legitimately produces.
        """
        hints = typing.get_type_hints(set_comment_block_id)
        assert set(typing.get_args(hints["block_offset"])) == {int, type(None)}, (
            "set_comment_block_id declares block_offset as "
            f"{hints['block_offset']!r}, but the backfill in server.py passes "
            "normalized_offset(), which is None for a block that normalizes "
            "to nothing"
        )

    def test_migration_adds_block_id_to_existing_table(self):
        """A live comments.db predating #465 gains the column, keeps its rows."""
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            legacy = sqlite3.connect(str(db_path))
            legacy.execute("""
                CREATE TABLE comments (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id     TEXT    NOT NULL,
                    line_start  INTEGER NOT NULL,
                    line_end    INTEGER NOT NULL,
                    author      TEXT    NOT NULL,
                    body        TEXT    NOT NULL,
                    parent_id   INTEGER,
                    resolved    INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL,
                    file_path   TEXT,
                    anchor_commit TEXT,
                    FOREIGN KEY (parent_id) REFERENCES comments(id)
                )
            """)
            legacy.execute("""
                INSERT INTO comments (file_id, line_start, line_end, author, body,
                                      parent_id, resolved, created_at, updated_at,
                                      file_path, anchor_commit)
                VALUES ('old_blob', 3, 3, 'alice', 'keep me', NULL, 0,
                        '2026-01-01T00:00:00', '2026-01-01T00:00:00',
                        'doc.md', NULL)
            """)
            legacy.commit()
            legacy.close()

            conn = get_connection(db_path)
            init_db(conn)

            cols = {row[1] for row in conn.execute("PRAGMA table_info(comments)")}
            assert "block_id" in cols
            assert "block_offset" in cols
            row = conn.execute(
                "SELECT body, block_id, block_offset FROM comments WHERE id=1"
            ).fetchone()
            assert row[0] == "keep me"
            assert row[1] is None
            assert row[2] is None
            conn.close()


class TestBlockContext:
    """The additive anchor that tells identical blocks apart (#467)."""

    def test_block_context_column_exists(self, conn):
        cols = {row[1] for row in conn.execute("PRAGMA table_info(comments)")}
        assert "block_context" in cols

    def test_create_comment_persists_block_context(self, conn):
        c = _make_comment(
            conn, block_id="abcdef0123456789-1", block_context="76543210fedcba98"
        )
        assert c["block_context"] == "76543210fedcba98"
        assert get_comment(conn, c["id"])["block_context"] == "76543210fedcba98"

    def test_block_context_defaults_to_null(self, conn):
        """Legacy rows have none, and must keep resolving by occurrence."""
        assert _make_comment(conn)["block_context"] is None

    def test_backfill_writes_the_context_with_the_id(self, conn):
        c = _make_comment(conn)
        set_comment_block_id(
            conn, c["id"], "0011223344556677-1", 9, block_context="aabbccddeeff0011"
        )
        after = get_comment(conn, c["id"])
        assert after["block_id"] == "0011223344556677-1"
        assert after["block_context"] == "aabbccddeeff0011"

    def test_migration_adds_block_context_to_existing_table(self):
        """A live comments.db predating #467 gains the column, keeps its rows."""
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            legacy = sqlite3.connect(str(db_path))
            legacy.execute("""
                CREATE TABLE comments (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id     TEXT    NOT NULL,
                    line_start  INTEGER NOT NULL,
                    line_end    INTEGER NOT NULL,
                    author      TEXT    NOT NULL,
                    body        TEXT    NOT NULL,
                    parent_id   INTEGER,
                    resolved    INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL,
                    file_path   TEXT,
                    anchor_commit TEXT,
                    block_id    TEXT,
                    block_offset INTEGER,
                    FOREIGN KEY (parent_id) REFERENCES comments(id)
                )
            """)
            legacy.execute("""
                INSERT INTO comments (file_id, line_start, line_end, author, body,
                                      parent_id, resolved, created_at, updated_at,
                                      file_path, anchor_commit, block_id, block_offset)
                VALUES ('old_blob', 3, 3, 'alice', 'keep me', NULL, 0,
                        '2026-01-01T00:00:00', '2026-01-01T00:00:00',
                        'doc.md', NULL, 'abcdef0123456789-1', 0)
            """)
            legacy.commit()
            legacy.close()

            conn = get_connection(db_path)
            init_db(conn)
            init_db(conn)  # idempotent: a second open must not fail or rewrite

            cols = {row[1] for row in conn.execute("PRAGMA table_info(comments)")}
            assert "block_context" in cols
            row = conn.execute(
                "SELECT body, block_id, block_offset, block_context "
                "FROM comments WHERE id=1"
            ).fetchone()
            assert (row[0], row[1], row[2]) == ("keep me", "abcdef0123456789-1", 0)
            assert row[3] is None, (
                "a pre-#467 row keeps resolving by occurrence rather than being "
                "given a context it was never written with"
            )


class TestQuoteAnchor:
    """DR-7: a comment can carry the text span it was written about."""

    def test_quote_is_stored_with_the_comment(self, conn):
        c = _make_comment(conn, quote="the selected words")
        assert get_comment(conn, c["id"])["quote"] == "the selected words"

    def test_block_anchored_comment_has_no_quote(self, conn):
        c = _make_comment(conn)
        assert get_comment(conn, c["id"])["quote"] is None

    def test_migration_adds_quote_and_keeps_old_rows_block_anchored(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            legacy = sqlite3.connect(str(db_path))
            legacy.execute("""
                CREATE TABLE comments (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id     TEXT    NOT NULL,
                    line_start  INTEGER NOT NULL,
                    line_end    INTEGER NOT NULL,
                    author      TEXT    NOT NULL,
                    body        TEXT    NOT NULL,
                    parent_id   INTEGER,
                    resolved    INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT    NOT NULL,
                    updated_at  TEXT    NOT NULL,
                    file_path   TEXT,
                    anchor_commit TEXT,
                    block_id    TEXT,
                    block_offset INTEGER,
                    block_context TEXT,
                    FOREIGN KEY (parent_id) REFERENCES comments(id)
                )
            """)
            legacy.execute("""
                INSERT INTO comments (file_id, line_start, line_end, author, body,
                                      resolved, created_at, updated_at, file_path)
                VALUES ('old_blob', 3, 3, 'alice', 'keep me', 0,
                        '2026-01-01T00:00:00', '2026-01-01T00:00:00', 'doc.md')
            """)
            legacy.commit()
            legacy.close()

            conn = get_connection(db_path)
            init_db(conn)
            init_db(conn)

            row = conn.execute("SELECT body, quote FROM comments WHERE id=1").fetchone()
            assert (row[0], row[1]) == ("keep me", None)


class TestAnchorText:
    """DR-25: a comment keeps the source text of the block it was written on."""

    def test_anchor_text_is_stored_with_the_comment(self, conn):
        c = _make_comment(conn, anchor_text="The original\nparagraph.")
        assert get_comment(conn, c["id"])["anchor_text"] == "The original\nparagraph."

    def test_anchor_text_defaults_to_null(self, conn):
        c = _make_comment(conn)
        assert get_comment(conn, c["id"])["anchor_text"] is None

    def test_block_id_backfill_stores_the_text_it_was_derived_from(self, conn):
        c = _make_comment(conn)
        set_comment_block_id(
            conn, c["id"], "0011223344556677-1", 0, anchor_text="The paragraph."
        )
        assert get_comment(conn, c["id"])["anchor_text"] == "The paragraph."

    def test_migration_adds_anchor_text_and_keeps_old_rows(self, conn):
        c = _make_comment(conn, body="keep me", block_id="abcdef0123456789-1")
        conn.execute("ALTER TABLE comments DROP COLUMN anchor_text")
        conn.commit()

        init_db(conn)
        init_db(conn)  # idempotent

        after = get_comment(conn, c["id"])
        assert after == {**c, "anchor_text": None}

    def test_set_anchor_text_is_bookkeeping_not_an_edit(self, conn):
        c = _make_comment(conn, block_id="abcdef0123456789-1")
        set_comment_anchor_text(conn, c["id"], "The paragraph.")
        after = get_comment(conn, c["id"])
        assert after == {**c, "anchor_text": "The paragraph."}

    def test_set_anchor_text_never_replaces_a_stored_one(self, conn):
        c = _make_comment(conn, anchor_text="What the reviewer saw.")
        set_comment_anchor_text(conn, c["id"], "Something else.")
        assert get_comment(conn, c["id"])["anchor_text"] == "What the reviewer saw."
