"""Tests for the DR-25 backfill of anchor_text on older comments."""

import sqlite3
import subprocess

import pytest

from backfill_anchor_text import main
from db import create_comment, get_connection, init_db
from renderer import render_markdown_blocks

OLD = "# Title\n\nThe paragraph as it was.\n\nStays put.\n"
MIDDLE = "# Title\n\nThe paragraph, reworded.\n\nStays put.\n"
NEW = "# Title\n\nSomething else entirely.\n\nStays put.\n"


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(root, name, text):
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    _git(root, "add", "--", name)
    _git(root, "commit", "-qm", "edit")


def _block_id(source, raw, doc_path=None):
    [block_id] = [
        b["block_id"] for b in render_markdown_blocks(source, doc_path)
        if b["raw"].strip() == raw
    ]
    return block_id


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    for text in (OLD, MIDDLE, NEW):
        _commit(root, "sub/doc.md", text)
    return root


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "comments.db"
    conn = get_connection(path)
    init_db(conn)
    conn.close()
    return path


def _add(db, block_id, file_path="sub/doc.md", **extra):
    conn = get_connection(db)
    row = create_comment(
        conn, file_id="f", file_path=file_path, line_start=3, line_end=3,
        author="a", body="b", block_id=block_id, **extra,
    )
    conn.close()
    return row


def _rows(db):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM comments")}
    conn.close()
    return rows


def _backups(db):
    return [p for p in db.parent.iterdir() if ".bak-" in p.name]


def _run(root, db, *flags):
    return main([str(root), "--db", str(db), *flags])


def test_text_of_a_block_still_in_the_file(root, db, capsys):
    c = _add(db, _block_id(NEW, "Stays put."))
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]] == {**c, "anchor_text": "Stays put."}
    assert "current file" in capsys.readouterr().out


@pytest.mark.parametrize("source, raw, revision", [
    (OLD, "The paragraph as it was.", "HEAD~2"),
    (MIDDLE, "The paragraph, reworded.", "HEAD~1"),
])
def test_text_of_an_edited_block_comes_from_git(
    root, db, capsys, source, raw, revision
):
    c = _add(db, _block_id(source, raw))
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]] == {**c, "anchor_text": raw}
    commit = _git(root, "rev-parse", revision)
    assert f"#{c['id']} sub/doc.md: revision {commit[:12]}\n" in capsys.readouterr().out


def test_a_revision_that_is_not_utf8_is_still_searched(root, db):
    (root / "sub/doc.md").write_bytes(b"Caf\xe9.\n\nOnly here.\n")
    _git(root, "commit", "-qam", "latin-1")
    _commit(root, "sub/doc.md", NEW)
    c = _add(db, _block_id("Only here.\n", "Only here."))
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]]["anchor_text"] == "Only here."


def test_occurrence_number_is_not_part_of_the_match(root, db):
    """The digest is the text; a copy deleted since only renumbers it."""
    digest = _block_id(NEW, "Stays put.").rsplit("-", 1)[0]
    c = _add(db, f"{digest}-7")
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]]["anchor_text"] == "Stays put."


def test_text_of_a_file_deleted_since(root, db):
    (root / "sub/doc.md").unlink()
    _git(root, "commit", "-qam", "delete")
    c = _add(db, _block_id(OLD, "The paragraph as it was."))
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]]["anchor_text"] == "The paragraph as it was."


def test_a_table_is_split_into_records(root, db):
    _commit(root, "t.csv", "name,qty\nbolt,4\nnut,9\n")
    _commit(root, "t.csv", "name,qty\nnut,9\n")
    c = _add(db, _block_id("name,qty\nbolt,4\nnut,9\n", "bolt,4", "t.csv"), "t.csv")
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]]["anchor_text"].strip() == "bolt,4"


def test_text_found_nowhere_is_reported_and_left_null(root, db, capsys):
    lost = _add(db, "0123456789abcdef-1")
    found = _add(db, _block_id(NEW, "Stays put."))
    assert _run(root, db) == 1
    rows = _rows(db)
    assert rows[lost["id"]] == lost
    assert rows[found["id"]]["anchor_text"] == "Stays put."
    out = capsys.readouterr().out
    assert f"#{lost['id']} sub/doc.md: NOT FOUND" in out
    assert "1 found, 1 not found" in out


@pytest.mark.parametrize("block_id, file_path", [
    (None, "sub/doc.md"), ("0123456789abcdef-1", None),
])
def test_a_row_with_nothing_to_search_by_is_not_found(root, db, block_id, file_path):
    c = _add(db, block_id, file_path)
    assert _run(root, db) == 1
    assert _rows(db)[c["id"]] == c


def test_a_path_outside_the_root_is_not_read(root, db):
    (root.parent / "secret.md").write_text("Secret.\n")
    c = _add(db, _block_id("Secret.\n", "Secret."), "../secret.md")
    assert _run(root, db) == 1
    assert _rows(db)[c["id"]] == c


def test_a_stored_text_is_left_alone(root, db, capsys):
    c = _add(db, _block_id(NEW, "Stays put."), anchor_text="What the reviewer saw.")
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]] == c
    assert "0 found, 0 not found" in capsys.readouterr().out


def _without_column(db):
    """The database as it was before DR-25."""
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE comments DROP COLUMN anchor_text")
    conn.commit()
    conn.close()


def test_a_database_without_the_column_gains_it(root, db):
    c = _add(db, _block_id(NEW, "Stays put."))
    _without_column(db)
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]] == {**c, "anchor_text": "Stays put."}


def test_dry_run_reports_and_changes_nothing(root, db, capsys):
    c = _add(db, _block_id(OLD, "The paragraph as it was."))
    _without_column(db)
    before = _rows(db)
    assert _run(root, db, "--dry-run") == 0
    assert _rows(db) == before
    assert "anchor_text" not in before[c["id"]]
    assert _backups(db) == []
    out = capsys.readouterr().out
    assert "1 found, 0 not found" in out
    assert "dry run" in out


def test_a_backup_is_taken_first(root, db, capsys):
    """Taken through SQLite, so it holds rows still in the write-ahead log."""
    writer = get_connection(db)  # an open connection keeps the log unmerged
    c = _add(db, _block_id(NEW, "Stays put."))
    assert _run(root, db) == 0
    writer.close()
    [backup] = _backups(db)
    assert _rows(backup) == {c["id"]: c}
    assert str(backup) in capsys.readouterr().out


def test_a_missing_database_is_an_error_not_a_new_file(root, tmp_path, capsys):
    missing = tmp_path / "typo.db"
    with pytest.raises(SystemExit) as exc:
        _run(root, missing)
    assert exc.value.code == 2
    assert not missing.exists()
