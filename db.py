"""SQLite data layer for line-anchored comments.

Schema
------
comments:
    id          INTEGER PRIMARY KEY
    file_id     TEXT NOT NULL        -- git blob id or content-hash fallback
    line_start  INTEGER NOT NULL     -- 1-based inclusive
    line_end    INTEGER NOT NULL     -- 1-based inclusive (= line_start for single-line)
    author      TEXT NOT NULL
    body        TEXT NOT NULL
    parent_id   INTEGER              -- NULL for top-level, FK for reply threading
    resolved    INTEGER NOT NULL DEFAULT 0
    created_at  TEXT NOT NULL        -- ISO-8601
    updated_at  TEXT NOT NULL        -- ISO-8601
    file_path   TEXT                 -- relative path at comment-creation time (nullable for legacy)
    anchor_commit TEXT               -- commit of the served file's repo at which
                                     -- line_start/line_end were last known correct
                                     -- (NULL: untracked/dirty at creation, or legacy).
                                     -- A record only: nothing places a comment by it.
    block_id    TEXT                 -- content-derived id of the commented block
                                     -- (#465; NULL for legacy rows and for a line in
                                     -- no block, which keep their stored line)
    block_context TEXT               -- digest of the block preceding the commented one
                                     -- when it was written (#467), or '' for the first
                                     -- block.  Tells identical blocks apart, where the
                                     -- occurrence number in block_id cannot: it does not
                                     -- move when a copy is inserted above or an earlier
                                     -- copy is deleted.  NULL for legacy rows, which keep
                                     -- resolving by occurrence.
    block_offset INTEGER             -- how many lines into its block the comment began
                                     -- when it was written, so it can be placed inside
                                     -- the block wherever the block now sits (#465
                                     -- review; NULL for legacy rows).
    quote       TEXT                 -- the text the reviewer selected inside the block
                                     -- (DR-7), highlighted on render.  NULL when the
                                     -- comment is on the whole block, which is every
                                     -- row written before DR-7.
    anchor_text TEXT                 -- the source of the commented block as it was when
                                     -- the comment was written (DR-25), so what it was
                                     -- about can still be shown, and searched for,
                                     -- after an edit (DR-27).  NULL
                                     -- when the line was in no block, and on older rows
                                     -- backfill_anchor_text.py has not filled.
    base_version TEXT                -- the version of the document the comment was
                                     -- written on (DR-31), a key of snapshots
    range_start INTEGER              -- what the comment is about, as Python character
    range_end   INTEGER              -- offsets into that version: the selected words,
                                     -- or the whole block.  Written once and never
                                     -- moved.  All three are NULL when the line was
                                     -- in no block, and on older rows
                                     -- backfill_ranges.py has not filled.

snapshots:
    version     TEXT PRIMARY KEY     -- SHA-256 of content
    content     TEXT NOT NULL        -- the full text of one version of a document
    seen_at     TEXT NOT NULL        -- when it was last opened or commented on
"""

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SCHEMA = """\
CREATE TABLE IF NOT EXISTS comments (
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
    quote       TEXT,
    anchor_text TEXT,
    base_version TEXT,
    range_start INTEGER,
    range_end   INTEGER,
    FOREIGN KEY (parent_id) REFERENCES comments(id)
);
CREATE INDEX IF NOT EXISTS idx_comments_file_lines
    ON comments (file_id, line_start, line_end);
CREATE INDEX IF NOT EXISTS idx_comments_file_path
    ON comments (file_path);
CREATE INDEX IF NOT EXISTS idx_comments_block_id
    ON comments (block_id);
"""

_SNAPSHOTS = """\
CREATE TABLE IF NOT EXISTS snapshots (
    version TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    seen_at TEXT NOT NULL
);
"""

# How long a version that no comment uses is kept for a page still open on it.
SNAPSHOT_DAYS = 14


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection(db_path: str | Path = "comments.db") -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    # Check if the table already exists (for migration path)
    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='comments'"
    ).fetchone()

    if not table_exists:
        # Fresh DB — create with full schema including file_path
        conn.executescript(_SCHEMA)
    else:
        # Existing table — migrate: add columns if missing.  Additive only:
        # comments.db holds real review history, so the table is never dropped
        # or rewritten.
        cols = {row[1] for row in conn.execute("PRAGMA table_info(comments)").fetchall()}
        if "file_path" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN file_path TEXT")
        if "anchor_commit" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN anchor_commit TEXT")
        if "block_id" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN block_id TEXT")
        if "block_offset" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN block_offset INTEGER")
        if "block_context" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN block_context TEXT")
        if "quote" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN quote TEXT")
        if "anchor_text" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN anchor_text TEXT")
        if "base_version" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN base_version TEXT")
        if "range_start" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN range_start INTEGER")
        if "range_end" not in cols:
            conn.execute("ALTER TABLE comments ADD COLUMN range_end INTEGER")
        # Ensure all indexes exist
        conn.executescript(
            "CREATE INDEX IF NOT EXISTS idx_comments_file_lines"
            "    ON comments (file_id, line_start, line_end);\n"
            "CREATE INDEX IF NOT EXISTS idx_comments_file_path"
            "    ON comments (file_path);\n"
            "CREATE INDEX IF NOT EXISTS idx_comments_block_id"
            "    ON comments (block_id);\n"
        )
    conn.executescript(_SNAPSHOTS)
    conn.commit()


def save_snapshot(conn: sqlite3.Connection, content: str) -> str:
    """Keep *content* as a version of a document, and return its version.

    A version already kept is marked as seen now.  A version no comment uses is
    deleted SNAPSHOT_DAYS after it was last seen.
    """
    version = hashlib.sha256(content.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc)
    conn.execute(
        """INSERT INTO snapshots (version, content, seen_at) VALUES (?, ?, ?)
           ON CONFLICT (version) DO UPDATE SET seen_at = excluded.seen_at""",
        (version, content, now.isoformat()),
    )
    conn.execute(
        """DELETE FROM snapshots WHERE seen_at < ? AND version NOT IN
           (SELECT base_version FROM comments WHERE base_version IS NOT NULL)""",
        ((now - timedelta(days=SNAPSHOT_DAYS)).isoformat(),),
    )
    conn.commit()
    return version


def get_snapshot(conn: sqlite3.Connection, version: str) -> str | None:
    """The text of *version*, or None when it is not kept."""
    row = conn.execute(
        "SELECT content FROM snapshots WHERE version = ?", (version,)
    ).fetchone()
    return row["content"] if row else None


def create_comment(
    conn: sqlite3.Connection,
    *,
    file_id: str,
    line_start: int,
    line_end: int,
    author: str,
    body: str,
    parent_id: int | None = None,
    file_path: str | None = None,
    anchor_commit: str | None = None,
    block_id: str | None = None,
    block_offset: int | None = None,
    block_context: str | None = None,
    quote: str | None = None,
    anchor_text: str | None = None,
    base_version: str | None = None,
    range_start: int | None = None,
    range_end: int | None = None,
) -> dict:
    now = _now_iso()
    cur = conn.execute(
        """INSERT INTO comments (file_id, line_start, line_end, author, body,
                                 parent_id, resolved, created_at, updated_at,
                                 file_path, anchor_commit, block_id, block_offset,
                                 block_context, quote, anchor_text,
                                 base_version, range_start, range_end)
           VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (file_id, line_start, line_end, author, body, parent_id, now, now,
         file_path, anchor_commit, block_id, block_offset, block_context, quote,
         anchor_text, base_version, range_start, range_end),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM comments WHERE id=?", (cur.lastrowid,)).fetchone())


def list_comments(
    conn: sqlite3.Connection,
    file_id: str,
    *,
    line_start: int | None = None,
    line_end: int | None = None,
    include_resolved: bool = True,
) -> list[dict]:
    """List comments for a file, optionally filtered by line range."""
    query = "SELECT * FROM comments WHERE file_id = ?"
    params: list = [file_id]
    if line_start is not None:
        query += " AND line_end >= ?"
        params.append(line_start)
    if line_end is not None:
        query += " AND line_start <= ?"
        params.append(line_end)
    if not include_resolved:
        query += " AND resolved = 0"
    query += " ORDER BY line_start, created_at"
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def list_comments_by_path(
    conn: sqlite3.Connection,
    file_path: str,
    *,
    include_resolved: bool = True,
) -> list[dict]:
    """List comments for a file by its stored file_path (fast indexed query)."""
    query = "SELECT * FROM comments WHERE file_path = ?"
    params: list = [file_path]
    if not include_resolved:
        query += " AND resolved = 0"
    query += " ORDER BY line_start, created_at"
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def set_comment_anchor_text(
    conn: sqlite3.Connection, comment_id: int, anchor_text: str
) -> None:
    """Fill in the anchor text of a row written before DR-25.

    Bookkeeping, not an edit, so ``updated_at`` stays.  A text that is already
    stored was recorded when the comment was written, so it is never replaced.
    """
    conn.execute(
        "UPDATE comments SET anchor_text = ? WHERE id = ? AND anchor_text IS NULL",
        (anchor_text, comment_id),
    )
    conn.commit()


def set_comment_range(
    conn: sqlite3.Connection, comment_id: int, content: str, start: int, end: int
) -> None:
    """Fill in the range of a row written before DR-31, measured in *content*.

    Bookkeeping like ``set_comment_anchor_text()``: ``updated_at`` stays, and a
    range that is already stored is never replaced.
    """
    version = save_snapshot(conn, content)
    conn.execute(
        """UPDATE comments SET base_version = ?, range_start = ?, range_end = ?
           WHERE id = ? AND base_version IS NULL""",
        (version, start, end, comment_id),
    )
    conn.commit()


def resolve_comment(conn: sqlite3.Connection, comment_id: int) -> dict | None:
    now = _now_iso()
    conn.execute(
        "UPDATE comments SET resolved = 1, updated_at = ? WHERE id = ?",
        (now, comment_id),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone()
    return dict(row) if row else None


def unresolve_comment(conn: sqlite3.Connection, comment_id: int) -> dict | None:
    now = _now_iso()
    conn.execute(
        "UPDATE comments SET resolved = 0, updated_at = ? WHERE id = ?",
        (now, comment_id),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone()
    return dict(row) if row else None


def get_comment(conn: sqlite3.Connection, comment_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone()
    return dict(row) if row else None


def get_replies(conn: sqlite3.Connection, comment_id: int) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM comments WHERE parent_id = ? ORDER BY created_at",
            (comment_id,),
        ).fetchall()
    ]
