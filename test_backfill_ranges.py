"""Tests for the DR-30 backfill of ranges and base versions on older comments."""

import os
import subprocess

import pytest

import backfill_ranges
from backfill_ranges import main
from db import get_connection, get_snapshot, save_snapshot
from test_backfill_anchor_text import _add, _backups, _block_id, _git, _rows, db

__all__ = ["db"]  # a fixture

# One document, a version an hour.  "Kept." is in all of them.
V1 = "# One\n\nThe first words.\n\nKept.\n"
V2 = "# Two\n\nThe first words.\n\nKept.\n"
V3 = "# Three\n\nThe later words.\n\nKept.\n"
DISK = "# Four\n\nNot committed.\n\nKept.\n"


def _commit_at(root, name, text, hour):
    (root / name).write_text(text)
    _git(root, "add", "--", name)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-qm", "edit"], check=True,
        env={"PATH": os.environ["PATH"],
             "GIT_COMMITTER_DATE": f"2026-01-01T{hour:02}:00:00+0000"},
    )


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    for hour, text in enumerate((V1, V2, V3), start=1):
        _commit_at(root, "doc.md", text, hour)
    (root / "doc.md").write_text(DISK)
    return root


def _comment(db, source, raw, written_at, **extra):
    """A comment on the block *raw*, written at *written_at* on 2026-01-01."""
    block_id = extra.pop("block_id", None) or _block_id(source, raw)
    row = _add(db, block_id, extra.pop("file_path", "doc.md"), **extra)
    conn = get_connection(db)
    conn.execute("UPDATE comments SET created_at = ? WHERE id = ?",
                 (f"2026-01-01T{written_at}:00+00:00", row["id"]))
    conn.commit()
    conn.close()
    return _rows(db)[row["id"]]


def _run(root, db, *flags):
    return main([str(root), "--db", str(db), *flags])


def _base_and_text(db, comment_id):
    """The base version a comment was given, and what its range covers in it."""
    row = _rows(db)[comment_id]
    conn = get_connection(db)
    content = get_snapshot(conn, row["base_version"])
    conn.close()
    return content, content[row["range_start"]:row["range_end"]]


@pytest.mark.parametrize("written_at, base", [
    ("01:30", V1),
    ("02:00", V2),  # committed in the same second counts as before
    ("02:30", V2),
    ("09:00", V3),
])
def test_the_base_is_the_newest_revision_before_the_comment(
    root, db, written_at, base
):
    c = _comment(db, V1, "Kept.", written_at)
    assert _run(root, db) == 0
    assert _base_and_text(db, c["id"]) == (base, "Kept.")


def test_a_revision_without_the_block_is_passed_over(root, db, capsys):
    c = _comment(db, V1, "The first words.", "09:00")
    assert _run(root, db) == 0
    assert _base_and_text(db, c["id"]) == (V2, "The first words.")
    commit = _git(root, "rev-parse", "HEAD~1")
    assert (f"#{c['id']} doc.md: revision {commit[:12]}, whole block\n"
            in capsys.readouterr().out)


def test_text_committed_after_the_comment_comes_from_the_first_such_revision(
    root, db
):
    c = _comment(db, V1, "Kept.", "00:30")
    assert _run(root, db) == 0
    assert _base_and_text(db, c["id"]) == (V1, "Kept.")


def test_text_never_committed_comes_from_the_file(root, db, capsys):
    c = _comment(db, DISK, "Not committed.", "09:00")
    assert _run(root, db) == 0
    assert _base_and_text(db, c["id"]) == (DISK, "Not committed.")
    assert "current file, whole block" in capsys.readouterr().out


def test_a_file_deleted_since(root, db):
    _git(root, "rm", "-qf", "doc.md")
    _git(root, "commit", "-qm", "delete")
    c = _comment(db, V3, "The later words.", "09:00")
    assert _run(root, db) == 0
    assert _base_and_text(db, c["id"]) == (V3, "The later words.")


def test_a_selection_is_the_range(root, db, capsys):
    c = _comment(db, V1, "The first words.", "01:30", quote="first words")
    assert _run(root, db) == 0
    assert _base_and_text(db, c["id"]) == (V1, "first words")
    assert "selected words" in capsys.readouterr().out


def test_only_the_new_columns_change(root, db):
    """``updated_at`` too: a comment nobody edited does not say it was."""
    c = _comment(db, V1, "Kept.", "01:30", anchor_text="Kept.")
    assert _run(root, db) == 0
    row = _rows(db)[c["id"]]
    assert {k for k in row if row[k] != c[k]} == {
        "base_version", "range_start", "range_end"
    }


TWINS = "Twin.\n\nBetween.\n\nTwin.\n"


@pytest.mark.parametrize("occurrence, start", [(1, 0), (2, 17)])
def test_a_comment_on_one_of_two_identical_blocks(root, db, occurrence, start):
    _commit_at(root, "twins.md", TWINS, 1)
    digest = _block_id("Twin.\n", "Twin.").rpartition("-")[0]
    c = _comment(db, None, None, "02:00", file_path="twins.md",
                 block_id=f"{digest}-{occurrence}")
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]]["range_start"] == start


def test_a_table_is_split_into_records(root, db):
    _commit_at(root, "t.csv", "name,qty\nbolt,4\nnut,9\n", 1)
    block_id = _block_id("name,qty\nbolt,4\nnut,9\n", "bolt,4", "t.csv")
    c = _comment(db, None, None, "02:00", file_path="t.csv", block_id=block_id)
    assert _run(root, db) == 0
    assert _base_and_text(db, c["id"])[1].strip() == "bolt,4"


def test_text_found_nowhere_is_reported_and_left_null(root, db, capsys):
    lost = _comment(db, None, None, "09:00", block_id="0123456789abcdef-1")
    found = _comment(db, V1, "Kept.", "09:00")
    assert _run(root, db) == 1
    assert _rows(db)[lost["id"]] == lost
    assert _base_and_text(db, found["id"]) == (V3, "Kept.")
    out = capsys.readouterr().out
    assert f"#{lost['id']} doc.md: NOT FOUND" in out
    assert "1 found, 1 not found" in out


@pytest.mark.parametrize("column", ["block_id", "file_path"])
def test_a_row_with_nothing_to_search_by_is_not_found(root, db, column):
    c = _comment(db, V1, "Kept.", "09:00")
    conn = get_connection(db)
    conn.execute(f"UPDATE comments SET {column} = NULL")
    conn.commit()
    conn.close()
    assert _run(root, db) == 1
    assert _rows(db)[c["id"]] == {**c, column: None}


def test_a_path_outside_the_root_is_not_read(root, db):
    (root.parent / "secret.md").write_text("Secret.\n")
    c = _comment(db, "Secret.\n", "Secret.", "09:00", file_path="../secret.md")
    assert _run(root, db) == 1
    assert _rows(db)[c["id"]] == c


def test_a_recorded_range_is_left_alone(root, db, capsys):
    conn = get_connection(db)
    version = save_snapshot(conn, "Kept. As the page showed it.")
    conn.close()
    c = _comment(db, V1, "Kept.", "09:00",
                 base_version=version, range_start=0, range_end=5)
    assert _run(root, db) == 0
    assert _rows(db)[c["id"]] == c
    assert "0 found, 0 not found" in capsys.readouterr().out


def test_the_database_is_not_locked_while_git_is_searched(root, db, monkeypatch):
    """Opening a page writes a snapshot, so the server must not have to wait."""
    _comment(db, V1, "Kept.", "09:00")
    _comment(db, V1, "The first words.", "09:00")
    searched = []
    place = backfill_ranges.comment_range

    def write_as_the_server_would(*args):
        conn = get_connection(db)
        conn.execute("PRAGMA busy_timeout = 0")
        save_snapshot(conn, "a page somebody opened")
        conn.close()
        searched.append(args)
        return place(*args)

    monkeypatch.setattr(backfill_ranges, "comment_range", write_as_the_server_would)
    assert _run(root, db) == 0
    assert searched


def test_dry_run_reports_and_changes_nothing(root, db, capsys):
    c = _comment(db, V1, "Kept.", "09:00")
    assert _run(root, db, "--dry-run") == 0
    assert _rows(db) == {c["id"]: c}
    assert _backups(db) == []
    out = capsys.readouterr().out
    assert "1 found, 0 not found" in out
    assert "dry run" in out


def test_a_backup_is_taken_first(root, db, capsys):
    c = _comment(db, V1, "Kept.", "09:00")
    assert _run(root, db) == 0
    [backup] = _backups(db)
    assert ".bak-ranges-" in backup.name
    assert _rows(backup) == {c["id"]: c}
    assert str(backup) in capsys.readouterr().out


def test_help_describes_this_command(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "base version and range" in " ".join(capsys.readouterr().out.split())
