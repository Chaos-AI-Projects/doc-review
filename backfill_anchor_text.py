#!/usr/bin/env python3
"""Fill in ``anchor_text`` on comments written before DR-25.

Usage:
    python backfill_anchor_text.py SOURCE_ROOT [--db comments.db] [--dry-run]

SOURCE_ROOT is the directory the server serves.  A comment stores a hash of the
block it was written on.  The text behind that hash is looked for in the file as
it is now, then in each git revision of the file, newest first.

The database is copied beside itself before anything is written.  Exits 1 when
some comment's text could not be found.
"""

import argparse
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from db import get_connection, init_db, set_comment_anchor_text
from server import _anchor_blocks


def _git(root: Path, *args: str) -> str | None:
    """Stdout of a git command run in *root*, or None when it failed."""
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True, encoding="utf-8", errors="replace",
    )
    return proc.stdout if proc.returncode == 0 else None


def _versions(root: Path, file_path: str) -> Iterator[tuple[str, str]]:
    """``(where, source)`` for each version of the file, the current one first."""
    target = root / file_path
    if not target.resolve().is_relative_to(root):
        return
    if target.is_file():
        yield "current file", target.read_text(encoding="utf-8", errors="replace")
    revisions = _git(root, "log", "--format=%H", "--", file_path) or ""
    for revision in revisions.split():
        source = _git(root, "show", f"{revision}:./{file_path}")
        if source is not None:  # None in the revision that deleted the file
            yield f"revision {revision[:12]}", source


def _digest(block_id: str) -> str:
    return block_id.rpartition("-")[0]


def find_texts(
    root: Path, file_path: str, digests: set[str]
) -> dict[str, tuple[str, str]]:
    """``{digest: (where, text)}`` for each of *digests* found in the file."""
    found: dict[str, tuple[str, str]] = {}
    for where, source in _versions(root, file_path):
        for block in _anchor_blocks(source, root / file_path):
            digest = _digest(block["block_id"])
            if digest in digests:
                found.setdefault(digest, (where, block["raw"]))
        if len(found) == len(digests):
            break
    return found


def backfill(conn: sqlite3.Connection, root: Path) -> int:
    """Fill every empty ``anchor_text``; return how many could not be found."""
    rows = conn.execute(
        "SELECT id, file_path, block_id FROM comments "
        "WHERE anchor_text IS NULL ORDER BY id"
    ).fetchall()
    wanted: dict[str, set[str]] = {}
    for row in rows:
        if row["file_path"] and row["block_id"]:
            wanted.setdefault(row["file_path"], set()).add(_digest(row["block_id"]))
    texts = {path: find_texts(root, path, digests) for path, digests in wanted.items()}

    missing = 0
    for row in rows:
        hit = texts.get(row["file_path"], {}).get(_digest(row["block_id"] or ""))
        if hit is None:
            missing += 1
            print(f"#{row['id']} {row['file_path']}: NOT FOUND")
            continue
        where, text = hit
        set_comment_anchor_text(conn, row["id"], text)
        print(f"#{row['id']} {row['file_path']}: {where}")
    print(f"{len(rows) - missing} found, {missing} not found")
    return missing


def _copy_into(db: Path, dest: sqlite3.Connection) -> None:
    """Copy *db* through SQLite, which includes rows still in its WAL file."""
    source = sqlite3.connect(db)
    try:
        source.backup(dest)
    finally:
        source.close()


def run(argv: list[str] | None, description: str, tag: str, fill) -> int:
    """The command line of a backfill, where ``fill(conn, root)`` does the work.

    *fill* returns how many comments it could not fill.  *tag* names the backup.
    """
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("source", help="Directory the server serves")
    parser.add_argument("--db", default="comments.db", help="SQLite DB path")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Report what would be filled in, and leave the database alone",
    )
    args = parser.parse_args(argv)
    db = Path(args.db)
    if not db.is_file():
        parser.error(f"no such database: {db}")

    if args.dry_run:
        # The same code over a copy in memory, so the report cannot differ
        # from what a real run does.
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        _copy_into(db, conn)
        print("dry run: nothing is written")
    else:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = db.with_name(f"{db.name}.bak-{tag}-{stamp}")
        backup = sqlite3.connect(backup_path)
        _copy_into(db, backup)
        backup.close()
        print(f"backup: {backup_path}")
        conn = get_connection(db)
    try:
        init_db(conn)
        return 1 if fill(conn, Path(args.source).resolve()) else 0
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    return run(
        argv, "Fill in anchor_text on comments written before DR-25.",
        "anchor-text", backfill,
    )


if __name__ == "__main__":
    sys.exit(main())
