#!/usr/bin/env python3
"""List a file's comments across all versions, placed as the web view places them.

A comment is on the block that holds what it was written about, also when that
was edited.  When the text is gone it is where the text used to be (DR-33).

CLI usage:
    python list_comments.py --file PATH [--repo PATH] [--db PATH]
                            [--include-resolved | --open-only] [--json]

Reads comments.db directly, so no server has to be running, and writes nothing
to its rows.
"""

import argparse
import json as json_mod
import subprocess
from pathlib import Path

from db import get_connection, init_db, list_comments, list_comments_by_path
from file_id import content_hash_id
from server import _anchor_blocks, _resolve_comment_blocks


def _run_git(repo: str, *args: str, timeout: int = 10) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git"] + list(args),
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _enumerate_blob_ids(file_path: str, repo: str) -> dict[str, str | None]:
    """Build a mapping of blob_id -> commit_sha for every version of file_path.

    Includes the current working-tree blob and the content-hash fallback.
    The commit_sha is None for the working-tree blob and content-hash.
    """
    abs_file = str(Path(file_path).resolve())
    # Relative path from repo root for git commands
    try:
        rel_path = str(Path(abs_file).relative_to(Path(repo).resolve()))
    except ValueError:
        rel_path = abs_file

    blob_map: dict[str, str | None] = {}

    # 1. Current working-tree blob (git hash-object on the file as-is)
    result = _run_git(repo, "hash-object", abs_file)
    if result.returncode == 0 and result.stdout.strip():
        blob_map[result.stdout.strip()] = None  # None = current working tree

    # 2. Content-hash fallback (for untracked files)
    if Path(abs_file).exists():
        chash = content_hash_id(abs_file)
        blob_map[chash] = None

    # 3. Historical blobs from git log
    log_result = _run_git(repo, "log", "--format=%H", "--follow", "--", rel_path)
    if log_result.returncode == 0 and log_result.stdout.strip():
        commits = log_result.stdout.strip().split("\n")
        for commit in commits:
            rev_result = _run_git(repo, "rev-parse", f"{commit}:{rel_path}")
            if rev_result.returncode == 0 and rev_result.stdout.strip():
                blob_id = rev_result.stdout.strip()
                # Keep earliest commit for each blob (first seen in reverse-chrono)
                if blob_id not in blob_map:
                    blob_map[blob_id] = commit
                elif blob_map[blob_id] is None:
                    # Working-tree blob also exists in history — record the commit
                    blob_map[blob_id] = commit

    return blob_map


def _status_of(row: dict, stored_line: int) -> str:
    """How the comment got to where the listing puts it."""
    if row["detached"]:
        return "detached"
    if row["deleted"]:
        return "deleted"
    if row["edited"]:
        return "edited"
    return "current" if row["line_start"] == stored_line else "mapped"


def collect_comments(
    file_path: str,
    repo: str,
    db_path: str,
    include_resolved: bool = True,
) -> list[dict]:
    """Collect all comments for a file across all versions, with line translation.

    Returns a list of comment dicts augmented with:
    - original_line_start, original_line_end: as stored in the DB
    - current_line_start, current_line_end: translated to current version (or None)
    - original_commit: short commit hash where the comment was anchored (or None)
    - status: 'current', 'mapped' (its block moved), 'edited' (its text was),
      'deleted' (its text is gone, and the line is where it was) or 'detached'
      (it has no place in the file)
    - anchor_text: the source of the block it was written on, when recorded
    - range_text: the text it was written about, when recorded
    - deleted_after: the last words before deleted text that are still there
    - file_id: the blob/hash the comment was stored against
    """
    abs_file = str(Path(file_path).resolve())
    try:
        rel_path = str(Path(abs_file).relative_to(Path(repo).resolve()))
    except ValueError:
        rel_path = abs_file

    blob_map = _enumerate_blob_ids(file_path, repo)

    # Get current working-tree blob for comparison
    wt_result = _run_git(repo, "hash-object", abs_file)
    current_blob = wt_result.stdout.strip() if wt_result.returncode == 0 else None

    # Also get content-hash for current file
    current_content_hash = None
    if Path(abs_file).exists():
        current_content_hash = content_hash_id(abs_file)

    conn = get_connection(db_path)
    init_db(conn)

    # Resolved ones too, until all are placed: a reply is placed by its parent.
    rows = list_comments_by_path(conn, rel_path)
    seen_ids = {c["id"] for c in rows}
    # Rows without a file_path are found by the version they were written on.
    for blob_id in blob_map:
        for c in list_comments(conn, blob_id):
            if c["id"] not in seen_ids:
                seen_ids.add(c["id"])
                rows.append(c)

    source = ""  # a deleted file holds no text, so its comments detach
    target = Path(abs_file)
    if target.is_file():
        source = target.read_text(encoding="utf-8", errors="replace")
    blocks = _anchor_blocks(source, target)
    stored = {c["id"]: (c["line_start"], c["line_end"]) for c in rows}
    _resolve_comment_blocks(conn, target, source, rows, blocks)
    conn.close()

    results = []
    for c in rows:
        if c["resolved"] and not include_resolved:
            continue
        line_start, line_end = stored[c["id"]]
        commit = None
        if c["file_id"] not in (current_blob, current_content_hash):
            commit = blob_map.get(c["file_id"])
        results.append({
            "id": c["id"],
            "file_id": c["file_id"],
            "author": c["author"],
            "body": c["body"],
            "resolved": c["resolved"],
            "created_at": c["created_at"],
            "updated_at": c["updated_at"],
            "parent_id": c["parent_id"],
            "quote": c["quote"],
            "anchor_text": c["anchor_text"],
            "range_text": c["range_text"],
            "deleted_after": c["deleted_after"],
            "original_line_start": line_start,
            "original_line_end": line_end,
            "original_commit": commit[:8] if commit else None,
            "current_line_start": c["line_start"],
            "current_line_end": c["line_end"],
            "status": _status_of(c, line_start),
        })

    # Sort by current line (comments on no line at the end)
    results.sort(key=lambda x: (
        x["status"] == "detached",
        x["current_line_start"] or 0,
        x["id"],
    ))

    return results


def format_text(results: list[dict], file_path: str) -> str:
    """Format results as human-readable text."""
    if not results:
        return f"No comments found for {file_path}"

    lines = [f"Comments for {file_path}", "=" * 60]
    current_group = None

    for c in results:
        if c["status"] == "detached":
            loc = "DETACHED (text not in the file)"
        elif c["status"] == "deleted":
            loc = "DELETED TEXT"
            if c["deleted_after"]:
                loc += f" (was after L{c['current_line_start']})"
        else:
            if c["current_line_start"] == c["current_line_end"]:
                loc = f"L{c['current_line_start']}"
            else:
                loc = f"L{c['current_line_start']}-{c['current_line_end']}"

        if loc != current_group:
            current_group = loc
            lines.append("")
            lines.append(f"--- {loc} ---")

        origin = ""
        if c["original_commit"]:
            if c["original_line_start"] == c["original_line_end"]:
                origin = f" (was L{c['original_line_start']} @ {c['original_commit']})"
            else:
                origin = f" (was L{c['original_line_start']}-{c['original_line_end']} @ {c['original_commit']})"

        edited_tag = " [EDITED]" if c["status"] == "edited" else ""
        resolved_tag = " [RESOLVED]" if c["resolved"] else ""
        lines.append(f"  #{c['id']} by {c['author']}{edited_tag}{resolved_tag}{origin}")
        if c["deleted_after"]:
            lines.append(f"    deleted after: {c['deleted_after']}")
        if c["status"] in ("detached", "deleted", "edited") and c["anchor_text"]:
            for text_line in c["anchor_text"].split("\n"):
                lines.append(f"    | {text_line}")
        if c.get("quote"):
            for quote_line in c["quote"].split("\n"):
                lines.append(f"    > {quote_line}")
        # Indent body
        for body_line in c["body"].split("\n"):
            lines.append(f"    {body_line}")

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="List a file's comments across all versions, placed "
                    "as the web view places them."
    )
    parser.add_argument("--file", required=True, help="Path to the file")
    parser.add_argument("--repo", default=None,
                        help="Path to the git repo (default: auto-detect)")
    parser.add_argument("--db", default="comments.db",
                        help="Path to comments.db (default: comments.db)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--include-resolved", action="store_true", default=True,
                       help="Include resolved comments (default)")
    group.add_argument("--open-only", action="store_true",
                       help="Show only unresolved comments")
    parser.add_argument("--json", action="store_true",
                        help="Output as JSON")
    args = parser.parse_args()

    file_path = str(Path(args.file).resolve())

    # Auto-detect repo if not specified
    if args.repo:
        repo = str(Path(args.repo).resolve())
    else:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(Path(file_path).parent),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            repo = result.stdout.strip()
        else:
            repo = str(Path.cwd())

    include_resolved = not args.open_only

    results = collect_comments(
        file_path=file_path,
        repo=repo,
        db_path=args.db,
        include_resolved=include_resolved,
    )

    if args.json:
        print(json_mod.dumps(results, indent=2))
    else:
        print(format_text(results, args.file))


if __name__ == "__main__":
    main()
