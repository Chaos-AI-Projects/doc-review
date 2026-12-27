#!/usr/bin/env python3
"""Fill in the base version and range of comments written before DR-31.

Usage:
    python backfill_ranges.py SOURCE_ROOT [--db comments.db] [--dry-run]

SOURCE_ROOT is the directory the server serves.  The base is the newest git
revision of the file, at or before the time of the comment, that holds the
commented block.  A comment can be on text that was committed only afterwards,
so the later revisions come next, oldest first, and then the file as it is now.

The database is copied beside itself before anything is written.  Exits 1 when
some comment's base could not be found.
"""

import functools
import sqlite3
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from backfill_anchor_text import _git, run
from char_range import comment_range
from db import set_comment_range
from server import _anchor_blocks, _BlockFinder


class _History:
    """The versions of one file, each read and split into blocks at most once."""

    def __init__(self, root: Path, file_path: str):
        self._root = root
        self._path = file_path
        self._revisions: list[tuple[int, str]] = []  # (time, commit), newest first
        self._inside = (root / file_path).resolve().is_relative_to(root)
        if self._inside:
            log = _git(root, "log", "--format=%ct %H", "--", file_path) or ""
            for line in log.splitlines():
                time, commit = line.split()
                self._revisions.append((int(time), commit))

    @functools.cache
    def _version(self, commit: str | None) -> tuple[str, _BlockFinder] | None:
        """A revision's text and a finder over it; the file on disk for None."""
        target = self._root / self._path
        if commit:
            source = _git(self._root, "show", f"{commit}:./{self._path}")
        elif self._inside and target.is_file():
            source = target.read_text(encoding="utf-8", errors="replace")
        else:
            source = None
        if source is None:  # as in the revision that deleted the file
            return None
        blocks = _anchor_blocks(source, target)
        return source, _BlockFinder(blocks, {}.get)

    def _likeliest_first(self, written_at: float) -> Iterator[str | None]:
        yield from (c for time, c in self._revisions if time <= written_at)
        yield from (c for time, c in reversed(self._revisions) if time > written_at)
        yield None

    def base_of(self, comment: dict) -> tuple[str, str, dict] | None:
        """``(where, source, block)`` for the version *comment* was written on."""
        written_at = datetime.fromisoformat(comment["created_at"]).timestamp()
        for commit in self._likeliest_first(written_at):
            version = self._version(commit)
            block = version and version[1].unchanged(comment)
            if block:
                where = f"revision {commit[:12]}" if commit else "current file"
                return where, version[0], block
        return None


def backfill(conn: sqlite3.Connection, root: Path) -> int:
    """Fill every empty range; return how many bases could not be found.

    Everything is looked up before the first write.  Opening a page writes too,
    so holding the database while git runs would make the server wait.
    """
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM comments WHERE base_version IS NULL ORDER BY id"
    )]
    history = functools.cache(functools.partial(_History, root))
    found = []
    for row in rows:
        searchable = row["file_path"] and row["block_id"]
        base = history(row["file_path"]).base_of(row) if searchable else None
        if base is None:
            print(f"#{row['id']} {row['file_path']}: NOT FOUND")
            continue
        where, source, block = base
        span = comment_range(source, block, row["quote"])
        whole = span == comment_range(source, block)
        print(f"#{row['id']} {row['file_path']}: {where}, "
              f"{'whole block' if whole else 'selected words'}")
        found.append((row["id"], source, *span))
    for item in found:
        set_comment_range(conn, *item)
    missing = len(rows) - len(found)
    print(f"{len(found)} found, {missing} not found")
    return missing


def main(argv: list[str] | None = None) -> int:
    return run(
        argv, "Fill in the base version and range of comments written before DR-31.",
        "ranges", backfill,
    )


if __name__ == "__main__":
    sys.exit(main())
