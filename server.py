"""doc-review: line-anchored markdown review web app.

Usage:
    python server.py <path-to-file-or-directory>

Serves on 127.0.0.1:28080 by default (override with --host / --port).
"""

import argparse
import difflib
import functools
import hashlib
import itertools
import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from pydantic import BaseModel
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from carry import MIN_RUN, carry, weight
from char_range import (
    carry_over_spaces,
    blocks_range,
    comment_range,
    is_on_page,
    only_copy_on_page,
    page_text,
    place_on_page,
    range_on_page,
)
from db import (
    create_comment,
    get_comment,
    get_connection,
    get_snapshot,
    init_db,
    list_comments,
    list_comments_by_path,
    resolve_comment,
    save_snapshot,
    unresolve_comment,
)
from file_id import derive_file_id
from renderer import (
    DOWNLOAD_EXTS,
    OPEN_EXTS,
    REVIEW_EXTS,
    TABLE_EXTS,
    extract_toc,
    normalized_offset,
    raw_offset,
    render_markdown_blocks,
)
from view_specs import header_fields, source_row_specs, toc_item_specs

BASE_DIR = Path(__file__).resolve().parent

app = FastAPI(title="doc-review")


# ── The standalone presentation page's Python modules (MS-619) ──────────
#
# static/standalone.html fetches `renderer.py` and `view_specs.py` as plain
# text RELATIVE to itself, because on ChaosEternal.github.io that is all there
# is: files beside the page, no application behind them.  Serving the real
# modules at those same relative paths lets the page boot under the review app
# too, so the Pyodide half can be looked at before it is published.
#
# The real modules, not copies under static/: a second copy of either would let
# a slide render one way in review and another way on stage, which is the drift
# view_specs.py exists to prevent.
#
# And deliberately NOT the /spike and /py routes, which wrap the source in
# JSON.  A published page has neither, so a boot that learned the wrapper works
# in every local check and fails only once published.
#
# Registered BEFORE the mount below, which matches every /static path and would
# otherwise answer 404 for these two.
def _standalone_module_source(name: str) -> PlainTextResponse:
    return PlainTextResponse((BASE_DIR / name).read_text(encoding="utf-8"))


@app.get("/static/renderer.py")
async def standalone_renderer_source():
    return _standalone_module_source("renderer.py")


@app.get("/static/view_specs.py")
async def standalone_view_specs_source():
    return _standalone_module_source("view_specs.py")


app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _safe_tojson(value: object) -> Markup:
    """Serialize to JSON and escape </script> to prevent HTML parser breakout."""
    s = json.dumps(value, ensure_ascii=False)
    s = s.replace("<", "\\u003c")
    return Markup(s)


templates.env.filters["safe_tojson"] = _safe_tojson


@functools.cache
def static_version(filename: str) -> str:
    """Return an 8-char content hash for a file under static/.

    Results are cached for the process lifetime.  A server restart is
    required after deploying new static assets so the hashes update.
    """
    path = (BASE_DIR / "static" / filename).resolve()
    if not path.is_relative_to(BASE_DIR / "static"):
        raise ValueError(f"Illegal static filename: {filename}")
    return hashlib.sha256(path.read_bytes()).hexdigest()[:8]


templates.env.globals["static_version"] = static_version


@app.middleware("http")
async def add_static_cache_control(request: Request, call_next):
    """Add Cache-Control: no-cache to /static responses."""
    response = await call_next(request)
    if request.url.path.startswith("/static"):
        response.headers["Cache-Control"] = "no-cache"
    return response

# Globals set by configure()
_db_path: str = "comments.db"
_source_root: Path = Path(".")
_identity_header: str | None = None

# GCP IAP sends `accounts.google.com:<email>`; Cloudflare Access sends a bare
# address.  Only the address is a name a reader recognises.
_IAP_SUBJECT_PREFIX = "accounts.google.com:"


def configure(
    source_root: str | Path,
    db_path: str | Path = "comments.db",
    identity_header: str | None = None,
) -> None:
    """Set the source root, DB path and trusted identity header.

    ``identity_header`` names the request header an identity-aware proxy sets
    to the signed-in user's address, and naming it is what makes it trusted.
    It defaults to ``None`` because the server also listens on 127.0.0.1 with
    nothing in front of it, where such a header is client-supplied and any
    local caller could claim any identity (MS-611).
    """
    global _db_path, _source_root, _identity_header
    _source_root = Path(source_root).resolve()
    _db_path = str(db_path)
    _identity_header = identity_header
    conn = get_connection(_db_path)
    init_db(conn)
    conn.close()


def _author_from_request(request: Request, posted: str) -> str:
    """Return the proxy-asserted author, falling back to *posted*.

    The header outranks the posted field, because a signed-in identity is
    worth more than a value the client chose.  It only outranks it when the
    server was configured with a proxy in front, and only when the proxy
    actually set it -- an absent header is how the CLI keeps posting over
    loopback under its own name.

    A header that arrives more than once is refused rather than resolved.
    Proxies vary on whether they replace a client-supplied copy or append to
    it, so with two values in hand the first one may be the attacker's.  An
    ambiguous chain asserts no identity at all.
    """
    if not _identity_header:
        return posted
    values = request.headers.getlist(_identity_header)
    if len(values) != 1:
        return posted
    value = values[0].strip()
    if not value or "," in value:
        return posted
    if value.startswith(_IAP_SUBJECT_PREFIX):
        value = value[len(_IAP_SUBJECT_PREFIX):].strip()
    return value or posted


def _conn():
    return get_connection(_db_path)


def _resolve_file(rel_path: str) -> Path:
    """Resolve *rel_path* against the source root, ensuring it stays inside."""
    target = (_source_root / rel_path).resolve()
    if not target.is_relative_to(_source_root):
        raise HTTPException(status_code=403, detail="Path traversal denied")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return target


def _is_download(rel_path: str) -> bool:
    """Whether *rel_path* is offered at ``/download`` rather than ``/view``."""
    return Path(rel_path).suffix.lower() in DOWNLOAD_EXTS


templates.env.globals["is_download"] = _is_download


def _is_open(rel_path: str) -> bool:
    """Whether *rel_path* is opened in a new tab at ``/open`` (DR-20)."""
    return Path(rel_path).suffix.lower() in OPEN_EXTS


templates.env.globals["is_open"] = _is_open


def _resolve_typed_file(rel_path: str, exts: frozenset[str]) -> Path:
    """Resolve *rel_path* like ``_resolve_file``, refusing other extensions.

    A refused type answers 404, the same as a missing file: the server does
    not serve it, so to a reader it is not there (DR-5).
    """
    target = _resolve_file(rel_path)
    if target.suffix.lower() not in exts:
        raise HTTPException(status_code=404, detail="File not found")
    return target


def _anchor_blocks(source: str, target: Path) -> list[dict]:
    """Blocks of the file at *target*, for anchoring comments rather than display.

    A table's blocks are its records, so it names its extension (DR-19).
    Markdown passes no path: a path changes only the html, which anchoring
    never reads.
    """
    is_table = target.suffix.lower() in TABLE_EXTS
    return render_markdown_blocks(source, target.name if is_table else None)


def _list_files(root: Path) -> list[str]:
    """Recursively list reviewable, downloadable and openable files under *root*."""
    exts = REVIEW_EXTS | DOWNLOAD_EXTS | OPEN_EXTS
    files = []
    for p in sorted(root.rglob("*")):
        # A symlink is judged by its target too, the way the routes judge it.
        if (
            p.is_file()
            and p.suffix.lower() in exts
            and p.resolve().suffix.lower() == p.suffix.lower()
        ):
            files.append(str(p.relative_to(root)))
    return files


# ── Git anchor helpers (#406) ───────────────────────────────────────────
#
# All git calls run against the repo containing the *served file* via
# `git -C <file dir>`, never the server process cwd (the cwd mistake was
# the exact bug documented in #404).

_BLAME_HEADER_RE = re.compile(r"^([0-9a-f]{40}) (\d+) (\d+)")


def _git_run(target: Path, *args: str) -> subprocess.CompletedProcess | None:
    """Run ``git -C <target's directory> <args>``; None when git could not run.

    None means *no answer* — git is missing or hung — as opposed to a
    CompletedProcess carrying git's own verdict in its return code.  Callers
    must map that third state deliberately: the guards below fail towards "no git
    evidence", but they spell that as different values.
    """
    try:
        return subprocess.run(
            ["git", "-C", str(target.parent), *args],
            # `errors="replace"`: git echoes pathspecs back on stderr as the
            # bytes it received, and POSIX filenames need not be UTF-8.  Strict
            # decoding would raise out of a guard whose whole contract is to
            # answer rather than throw — and over stderr, which no caller reads.
            # The only stdout anyone reads is `rev-parse`'s hex SHA.
            capture_output=True, text=True, errors="replace", timeout=5,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None


def _git_is_tracked(target: Path) -> bool:
    """True when git knows about *target* (also False when git cannot answer)."""
    # `--` ends option parsing: without it a name like `-x.md` is read as the
    # `-x` (exclude) flag, the pathspec vanishes, and `--error-unmatch`
    # succeeds for a file git has never seen.  A name git rejects as an unknown
    # option, like `--foo.md`, fails the same check from the other direction.
    proc = _git_run(target, "ls-files", "--error-unmatch", "--", target.name)
    return proc is not None and proc.returncode == 0


def _git_matches_head(target: Path) -> bool | None:
    """True when *target* is identical to HEAD, False when it differs, None
    when git gave no answer.

    In a repo with no commits ``diff HEAD`` fails because HEAD does not resolve,
    and this reports a plain False.
    """
    proc = _git_run(target, "diff", "--quiet", "HEAD", "--", target.name)
    if proc is None:
        return None
    return proc.returncode == 0


def _git_head_if_clean(target: Path) -> str | None:
    """Return HEAD of the repo containing *target* when the file is
    git-tracked and clean vs HEAD; otherwise None."""
    if not _git_is_tracked(target):
        return None
    if _git_matches_head(target) is not True:
        return None
    head = _git_run(target, "rev-parse", "HEAD")
    if head is None or head.returncode != 0:
        return None
    return head.stdout.strip() or None


# ── Block-id anchoring (#465) ───────────────────────────────────────────


def _block_at_line(blocks: list[dict], line: int) -> dict | None:
    """The block whose source range contains *line*, or None.

    A line can fall outside every block: the blank lines between blocks belong
    to no block, and a stale anchor can point past the end of the file.
    """
    for block in blocks:
        if block["start_line"] <= line <= block["end_line"]:
            return block
    return None


def _nearest_block_start(blocks: list[dict], line: int) -> int:
    """Start line of the last block at or above *line* (first block if none).

    Somewhere to put a comment whose anchor no longer lands on a block.  The
    view only renders comments grouped under a real block start, so a group key
    invented from the raw line number would make the comment disappear.
    """
    nearest = blocks[0]["start_line"]
    for block in blocks:
        if block["start_line"] > line:
            break
        nearest = block["start_line"]
    return nearest


def _block_anchor_for_new_comment(
    target: Path,
    source: str,
    line_start: int,
    line_end: int | None = None,
    selected: str | None = None,
    occurrence: int | None = None,
    quote_first: str | None = None,
    quote_last: str | None = None,
) -> dict:
    """The block-anchor columns for a comment on these lines of *source*.

    ``block_id``, ``block_offset``, ``block_context``, ``anchor_text``,
    ``range_start`` and ``range_end``, as ``create_comment()`` takes them; empty
    when the line is in no block.

    Derived server-side, so every client — the web form, the JSON API, the CLI —
    anchors the same way without having to know that block ids exist.  *source*
    is the version the author was reading, which *target* may no longer hold.

    The offset is stored alongside the id because the id alone says *which* text
    a comment is about but not *where in it* the comment sits.  It is an offset
    rather than the block's start line so that it stays true wherever the block
    moves.

    It is counted in *normalized* lines, the same space the block id is hashed
    in, so the two anchors cannot disagree: an edit that leaves the id valid
    leaves the offset valid too.

    The context is stored for the case the id alone cannot answer (#467): when
    the document holds several byte-identical blocks, the occurrence number in
    the id names the copy the author picked only until the copies are reordered,
    and the context — the text that came before it — still names it afterwards.
    Recorded at creation for the same reason as the offset: it describes the
    document the author was looking at, which is the only moment it is known.

    So is the anchor text (DR-25), the block's whole source: the id is a hash of
    it, so once the block is edited nothing else says what the comment was about.

    The range is the selected words, or the whole block (DR-31).  When the lines
    reach into a later block it goes on to there (DR-36), and every other column
    names the block it starts in.
    """
    blocks = _anchor_blocks(source, target)
    block = _block_at_line(blocks, line_start)
    if block is None:
        return {}
    last = [
        b for b in blocks if b["start_line"] <= max(line_start, line_end or 0)
    ][-1]
    if last is block:
        range_start, range_end = comment_range(source, block, selected, occurrence)
    else:
        range_start, range_end = blocks_range(
            source, block, last, quote_first, quote_last
        )
    return {
        "block_id": block["block_id"],
        "block_offset": normalized_offset(
            block["raw"], line_start - block["start_line"]
        ),
        "block_context": block["block_context"],
        "anchor_text": block["raw"],
        "range_start": range_start,
        "range_end": range_end,
    }


def _quote_for_new_comment(raw: str | None) -> str | None:
    """The selected span a comment is anchored to, or None when it has none (DR-7).

    A blank selection is no selection.
    """
    return (raw or "").strip() or None


def _fits_sqlite_integer(value: int) -> bool:
    """Whether *value* can be compared against a stored id at all.

    SQLite's INTEGER is signed 64-bit, and binding anything wider raises
    ``OverflowError`` from the driver rather than returning no row, so an id
    this far out has to be ruled out before it reaches a query (#473).
    """
    return -(2**63) <= value < 2**63


def _reject_unusable_comment_id(comment_id: int) -> None:
    """Refuse an id no stored comment could ever have (#475).

    The resolve routes take a client-supplied id straight into an
    ``UPDATE ... WHERE id = ?``.  An id outside the range of a SQLite INTEGER
    does not simply match no row -- the driver raises ``OverflowError`` while
    binding it, so it surfaced as a 500.  That is the caller's mistake reported
    as the server's, which is exactly what #470 and #473 removed for
    ``parent_id``; this is the same rule at the route family that never got it.

    Narrow on purpose, and it stayed narrow after item 2.  This rejects only
    ids that *cannot* name a row; an id inside the range that happens to name
    no comment is the other guard's business (``_reject_unknown_comment``) and
    answers **404**, not 422.  So ``2**63`` is refused here while ``2**63-1``
    is not, even though neither names a comment -- which is exactly what makes
    the bound testable: the two answers differ, so narrowing or widening the
    range by one is visible at this call site.
    """
    if not _fits_sqlite_integer(comment_id):
        raise HTTPException(
            status_code=422,
            detail=f"comment_id {comment_id} cannot name an existing comment",
        )


def _reject_unknown_comment(comment_id: int, row: dict | None) -> None:
    """Refuse an id that names no comment (#475 item 2).

    ``UPDATE comments SET resolved = ... WHERE id = ?`` matches nothing and
    commits happily, so the route redirected 303 -- the same answer a resolve
    that landed gets.  A success reported for something that did not happen is
    not idempotence, and the owner decided (2026-08-17) the caller should be
    told: "No, so caller will know."

    The web UI cannot reach this.  Its Resolve/Unresolve buttons are rendered
    from rows the server just read, so the id always exists.  Any script
    posting to these routes can, and those are the callers with no human
    watching the page to notice nothing changed.  Not ``comments_cli.py``,
    which exposes only ``list`` and ``post`` and never posts to these routes.

    404 rather than the 422 its sibling above uses: ``comment_id`` is a path
    segment naming a resource, so "no such comment" is what 404 is for, while
    ``parent_id`` -- which answers 422 for both cases -- is a body field of a
    create request.  Keeping the two apart also keeps the range bound pinned
    (see ``_reject_unusable_comment_id``).

    Takes the row rather than looking it up, so the caller can pass what the
    update already returned instead of paying for a second query.
    """
    if row is None:
        raise HTTPException(
            status_code=404,
            detail=f"comment {comment_id} does not exist",
        )


def _may_be_content_id_of(file_id: str | None, target: Path) -> bool:
    """Whether *file_id* is *target*'s content identity, or cannot be ruled out.

    Two different answers share the ``True`` here: "it matches the file as it is
    on disk now", and "the file could not be read, so there was nothing to match
    it against".  The name says ``may`` because the caller gets no way to tell
    those apart and must not read the answer as a fact about the document (#503
    item 8).

    Answering needs the file's bytes whether or not the target is tracked, so a
    file the server cannot read has no answer.  An untracked target falls
    straight through to ``content_hash_id()``, which hashes them; a tracked one
    takes the longer route to the same place, because ``git_blob_id()`` shells
    ``git hash-object <path>``, which opens the working file and exits non-zero
    when it cannot -- read as "not tracked", so the fallback hashes the bytes
    after all (#503 item 16).

    ``True`` for an unreadable target, because the caller
    (``_parent_for_new_comment``) uses this to decide whether to *refuse* a
    request: an unreadable file is no evidence that the parent belongs somewhere
    else, and "names a comment on another file" is a claim about the document,
    not about a permission bit.  Letting the ``OSError`` out instead answered a
    500 to a create that base ``c22217e`` accepted (#503 item 3) -- the caller
    cannot act on it, which is what #470/#472 took off this field.

    It is the same answer its neighbours already give for the same file:
    ``_new_comment_anchor()`` and ``_placer_for()`` both fall
    back to "no placement to compare against" rather than to a refusal.  Kept
    out of ``derive_file_id()`` on purpose: an identity function that invents an
    id for a file it cannot read would hand a wrong one to the callers that
    *store* and *query* by it.

    Failing open is a trade, and this is what it costs (#503 item 6).  A legacy
    parent that really does belong to another file gets through the guard while
    the target is unreadable.  Measured: a ``file_path IS NULL`` row whose
    ``file_id`` names ``twin.md``, with ``doc.md`` chmod ``0o000`` across the
    create -- the create answers 201, the reply is stored under that parent,
    and once the file is readable again the reply renders at ``depth 0`` in a
    view that does not contain its parent at all.  That is the "201 that is not
    a reply" the rules in ``_parent_for_new_comment`` exist to refuse, reached
    through this door; and the permission bit that opens it is transient while
    the row it admits is not.  Still the better trade than a 500 the caller can
    do nothing with -- and what base ``c22217e`` did anyway -- but a cost, not
    the absence of one.
    """
    try:
        return file_id == derive_file_id(str(target))
    except OSError:
        return True


def _parent_for_new_comment(
    conn, *, explicit: int | None, block_id: str | None, path: str, target: Path
) -> int | None:
    """The comment a new comment on this block replies to (#465 Phase 2).

    The rule this implements, from #465: "when there is already a comment on a
    certain block, all new comments on that same block should be treated as
    reply to the previous reply or the first comment of that block."  So the
    parent is the *latest* comment on the block — the first comment while it is
    the only one, each later reply after that — which chains a block's
    conversation in the order it was written instead of leaving a pile of
    unrelated roots.

    Derived server-side, so every client threads identically: the web form used
    to hardcode ``parent_id=0`` and could never produce a reply, and the CLI
    posts over the same HTTP routes.

    Derivation fills the gap left by a caller that names no parent; it does not
    overrule one that does.  Answering a specific earlier comment is exactly
    what ``parent_id`` is for — but "explicitly" is not "unconditionally", and
    the id still has to name a comment this reply can hang under (below).  A
    comment on no block at all (the blank line between two blocks, or a file
    that cannot be read) stays a root: it has no block identity to thread on,
    and guessing one from the line number is the mistake Phase 1 exists to
    avoid.

    An explicit id is honoured only once it names a real comment (#470).
    ``parent_id`` is a foreign key under ``PRAGMA foreign_keys=ON``, so an id
    that resolves to no row used to reach the insert and raise an unhandled
    ``IntegrityError`` — a 500, which tells the caller nothing: naming a
    comment that is not there is the caller's mistake, not the server's.

    That rule holds for *every* id no comment can have, not only the plausible
    ones (#473).  ``0`` and no id at all still mean "no parent" and fall
    through to derivation — the old web form posted a literal ``0`` and legacy
    callers still do.  Anything else is a request to reply to one specific
    comment, so a negative id is rejected like an unknown one instead of
    slipping into derivation and answering with a parent the caller never
    named, and an id outside the range of a SQLite INTEGER is rejected rather
    than overflowing inside the lookup and surfacing as the same 500 #470 set
    out to remove.  The range is checked first because the lookup is what
    overflows.

    Naming a *real* comment is still not enough: it has to be a comment on this
    block of this file (#473 item 3).  A thread is rendered per block, and #469
    established that a root outside the block being rendered cannot be reached
    from it — so a reply stored under a parent in another block, or another
    file, comes back as its own root, and the 201 reported an answer that is
    not attached to the comment it answers.  Refusing it says so instead.

    Some things that look foreign are not.  "Another file" is decided the way
    ``_comments_on_file()`` already scopes a block's thread — by
    ``file_path`` when the row carries one, by ``file_id`` when it predates the
    column — so a legacy row is not read as foreign for want of a column added
    later, nor for a target whose id cannot be derived at all (see
    ``_may_be_content_id_of``, which fails open and says what that costs).  An
    absent ``block_id`` on either side is not a *different* block either:
    pre-#465 rows and comments between blocks have none, and a row with none is
    placed by its line, which is often this very block.

    And "another block" has to mean the block the parent is *displayed* on, not
    the id it was stored with, so the parent is put through ``_Placer``: a
    copy of a repeated block keeps its text and changes its number, and an
    edited block changes its id altogether.  A *detached* parent is displayed on
    no block at all (DR-26), so it is never on another one, and the reply joins
    it in the detached section (``_new_comment_anchor()``).  So is a parent whose
    text was deleted: the block it is drawn on is not the one it is about (DR-33).

    The file check runs before the block check, and for a parent both would
    refuse that order decides which of the two the caller is told (#503 item 2).
    "Another file" is the larger fact and the only one of the two they can act
    on: told "another block", they go looking for the right block of the
    document they posted against, which is not the document their parent is in.
    Whether to *accept* does not depend on the order — a parent neither check
    refuses is put through both whichever runs first — so only the message
    moves.

    (Only a parent carrying a stored ``block_id`` is resolved at all.  That is
    the rule above — a row with none is in no block rather than another one —
    kept here as a fast path as well, since it saves reading and rendering the
    file on every explicit-parent create; ``_Placer.place()`` names no block
    for such a row anyway, so the two cannot disagree.)
    """
    if explicit:
        parent = get_comment(conn, explicit) if _fits_sqlite_integer(explicit) else None
        if parent is None:
            raise HTTPException(
                status_code=422,
                detail=f"parent_id {explicit} does not name an existing comment",
            )
        if parent["file_path"] != path and not (
            parent["file_path"] is None
            and _may_be_content_id_of(parent["file_id"], target)
        ):
            raise HTTPException(
                status_code=422,
                detail=f"parent_id {explicit} names a comment on another file",
            )
        if block_id and parent["block_id"]:
            rendered_on = _placer_for(conn, target).place(parent).block
            if rendered_on is not None and rendered_on["block_id"] != block_id:
                raise HTTPException(
                    status_code=422,
                    detail=f"parent_id {explicit} names a comment on another block",
                )
        return explicit
    if not block_id:
        return None
    # By the block each comment is displayed on, not the id it was stored with:
    # commenting on the block is how a caller answers what is shown there, and that
    # includes a comment written before the block was edited (DR-27).  It does not
    # include one on deleted text, which is about no block that is still there.
    placer = _placer_for(conn, target)
    in_block = []
    for comment in _comments_on_file(conn, path, target):
        block = placer.place(comment).block
        if block is not None and block["block_id"] == block_id:
            in_block.append(comment)
    # `id` breaks a tie between two comments of the same microsecond.
    in_block.sort(key=lambda c: (c["created_at"], c["id"]))
    return in_block[-1]["id"] if in_block else None


def _thread_root_of(
    comments: list[dict], group_of: dict[int, int | None]
) -> dict[int, dict]:
    """Map every comment to the root of its thread *within its own block group*.

    Walks ``parent_id`` up and stops at a comment with no parent, one that is
    not among *comments* — a parent on another file, or one never fetched — or
    one that is grouped under a different block.

    That last stop is what keeps the answer usable.  A thread is rendered per
    block, so a root in another group is a root the reader cannot see: treating
    it as this comment's root would indent the reply under nothing and sort it
    by a timestamp from a thread that is not on screen, which can put it above
    the root of the block it is actually in.  Parent and child normally share a
    block, and so share a group; they come apart when an edit moves or detaches
    only one of them, and then the reply has to stand on its own.  The detached comments
    of a file are one group, so a thread among them stays a thread.

    Every comment resolves to a member of *comments* in its own group (its own
    row at worst), so the caller can order by thread without any row falling
    outside the ordering.  The visited set is what makes that true even of a
    parent cycle, which the routes cannot create but a hand-edited DB could —
    without it the walk never terminates and the view never answers.
    """
    by_id = {c["id"]: c for c in comments}
    root_of: dict[int, dict] = {}
    for comment in comments:
        current = comment
        seen = {comment["id"]}
        while True:
            parent = by_id.get(current["parent_id"]) if current["parent_id"] else None
            if parent is None or parent["id"] in seen:
                break
            if group_of[parent["id"]] != group_of[comment["id"]]:
                break
            seen.add(parent["id"])
            current = parent
        root_of[comment["id"]] = current
    return root_of


# DR-22: a block has to be this similar to a comment's anchor text, and this far
# ahead of the runner-up, before the comment is moved onto it.  Measured on the
# 42 comments that were detached on 2026-12-27: 13 placed, none of them wrongly.
MIN_SIMILARITY = 0.6
MIN_LEAD = 0.2

# Fewer words than this name no block on their own: "the end" is everywhere.
MIN_WORDS = 4


def _words(text: str | None) -> list[str]:
    """The words of *text*, without its markup, case or line breaks."""
    return re.findall(r"\w+", (text or "").lower())


def _similarity(words: list[str], other: list[str], floor: float) -> float:
    """How alike two word lists are, 0 to 1; 0 for anything below *floor*.

    ``ratio()`` is slow, and a table can hold thousands of records, so its cheap
    upper bound rules most blocks out first.
    """
    matcher = difflib.SequenceMatcher(None, words, other, autojunk=False)
    return 0.0 if matcher.quick_ratio() < floor else matcher.ratio()


def _digest_of(row: dict) -> str | None:
    """The hash of a block's text, from the ``block_id`` of a block or a comment."""
    return row["block_id"] and row["block_id"].partition("-")[0]


class _BlockFinder:
    """Searches one document for the block a stored comment was written on.

    It has the text of that block and no more, which is all that a comment
    without a range recorded (DR-22).  *comment_by_id* answers for the
    comments a reply hangs under, and gives ``None`` for an id it does not know.
    """

    def __init__(self, blocks: list[dict], comment_by_id):
        self._blocks = blocks
        self._comment_by_id = comment_by_id
        self._by_id = {b["block_id"]: b for b in blocks}
        self._by_digest: dict[str, list[dict]] = {}
        for b in blocks:
            self._by_digest.setdefault(_digest_of(b), []).append(b)

    @functools.cached_property
    def _block_words(self) -> list[list[str]]:
        return [_words(b["raw"]) for b in self._blocks]

    def find(self, comment: dict) -> tuple[dict | None, bool]:
        """``(block, edited)`` for *comment*; the first rule that answers wins.

        1. The block whose text is unchanged.
        2. The one block that contains the quote.
        3. The block most similar to the anchor text.

        ``edited`` is true for rules 2 and 3, where the block no longer reads as
        it did.  ``(None, False)`` means the comment is *detached*: its text is
        gone, and it is drawn under no block (DR-26).  A wrong block costs the
        reader more than a detached comment that shows its original text, so
        rules 2 and 3 give no answer when a second block comes close.

        It is also the answer for a row with no ``block_id``, which only has a
        line.  Naming a block from a line number would be a guess.
        """
        if not comment.get("block_id"):
            return None, False
        comment = self._searched_for(comment)
        block = self.unchanged(comment)
        if block is not None:
            return block, False
        block = self._quoting(comment) or self._most_similar(comment)
        return block, block is not None

    def _searched_for(self, comment: dict) -> dict:
        """The comment whose quote and anchor text place *comment*: often itself.

        A reply with no quote to search for, written on the same text as its
        parent, is about what the parent is about.  Were it searched for on its own, a
        paragraph split in two could put "agreed, change it" on the half that
        nobody asked to change.
        """
        return self._answered(
            comment, lambda c: len(_words(c.get("quote"))) >= MIN_WORDS
        )

    def _answered(self, comment: dict, speaks_for_itself) -> dict:
        """The first comment that *speaks_for_itself*, from *comment* up its thread.

        The walk stops at the last one written on the same text as *comment*.
        """
        seen = set()
        while not speaks_for_itself(comment) and comment["id"] not in seen:
            seen.add(comment["id"])
            parent_id = comment.get("parent_id")
            parent = self._comment_by_id(parent_id) if parent_id else None
            if parent is None or not self._on_same_text(parent, comment):
                break
            comment = parent
        return comment

    def _on_same_text(self, parent: dict, reply: dict) -> bool:
        """True when the two were written on one block, reading the same."""
        return _digest_of(parent) == _digest_of(reply)

    def unchanged(self, comment: dict) -> dict | None:
        """The block that a comment's stored id names (#467).

        The id is ``digest-occurrence``.  The digest is the block's *text*, so
        matching on it can never place a comment on other text.  The occurrence
        number only says how many identical blocks came before this one when the
        comment was written.  That changes when a copy is inserted or deleted
        above, so it is the last-resort tiebreak between identical blocks.

        - one block carries the digest: it is the answer, whatever its
          occurrence number now is.
        - several carry it, and the comment was written with a context: the copy
          whose context still matches is the copy its author chose.
        - several carry it and the context matches none or more than one of them
          (an adjacent run shares a context, and a legacy row has none at all):
          fall back to the stored occurrence number.
        """
        candidates = self._by_digest.get(_digest_of(comment), [])
        if len(candidates) == 1:
            return candidates[0]
        context = comment.get("block_context")
        if context is not None:
            matches = [b for b in candidates if b["block_context"] == context]
            if len(matches) == 1:
                return matches[0]
        return self._by_id.get(comment["block_id"])

    def _quoting(self, comment: dict) -> dict | None:
        """The one block that still holds the words the reviewer selected."""
        quote = _words(comment.get("quote"))
        if len(quote) < MIN_WORDS:
            return None
        phrase = f" {' '.join(quote)} "
        holders = [
            block
            for block, words in zip(self._blocks, self._block_words)
            if phrase in f" {' '.join(words)} "
        ]
        return holders[0] if len(holders) == 1 else None

    def _most_similar(self, comment: dict) -> dict | None:
        """The block most like the anchor text, if it is clearly the most like it."""
        anchor = _words(comment.get("anchor_text"))
        if not anchor:
            return None
        needed = MIN_SIMILARITY if len(anchor) >= MIN_WORDS else 1.0
        # A block below this can neither win nor be close enough to the winner.
        floor = needed - MIN_LEAD
        scores = [_similarity(anchor, words, floor) for words in self._block_words]
        runner_up, best = sorted([0.0, 0.0, *scores])[-2:]
        lead = best - runner_up
        # `isclose`, because 1.0 less 0.8 comes to a hair under 0.2.
        if best < needed or (lead < MIN_LEAD and not math.isclose(lead, MIN_LEAD)):
            return None
        return self._blocks[scores.index(best)]


class _Place(NamedTuple):
    """Where a comment is in a document; with no arguments, nowhere in it."""

    # The block that holds what the comment is about.
    block: dict | None = None
    # That text no longer reads as it did.
    edited: bool = False
    # That text is gone, and this is the character where it used to be.
    deleted_at: int | None = None
    # The last words before it that are still there.
    deleted_after: str = ""
    # The last block it is on, when it runs across several (DR-36).
    last: dict | None = None


def _starts_of(source: str, blocks: list[dict]) -> list[int]:
    """The character of *source* that each of its *blocks* starts at."""
    starts = [0]
    for line in source.split("\n"):
        starts.append(starts[-1] + len(line) + 1)
    return [starts[block["start_line"] - 1] for block in blocks]


@functools.lru_cache(maxsize=64)
def _outline(source: str, target: Path) -> tuple[list[str], list[int], list[dict]]:
    """The digest and the start of each block of *source*, and the blocks."""
    blocks = _anchor_blocks(source, target)
    return [_digest_of(b) for b in blocks], _starts_of(source, blocks), blocks


def _lead(old: list[str], i: int, new: list[str], j: int) -> int:
    """How many blocks right before ``old[i]`` are also right before ``new[j]``.

    The start of the document counts as a block that is in both.
    """
    pairs = zip([None, *old[:i]][::-1], [None, *new[:j]][::-1])
    return sum(1 for _ in itertools.takewhile(lambda pair: pair[0] == pair[1], pairs))


def _only_best(candidates: list[int], score) -> int | None:
    """The candidate that scores highest, None when several do or there is none."""
    scores = [score(candidate) for candidate in candidates]
    best = max(scores, default=None)
    return candidates[scores.index(best)] if scores.count(best) == 1 else None


class _Placer(_BlockFinder):
    """Places stored comments in the document *target* as *source* has it now.

    Every read surface and the create route ask this, so they cannot disagree
    about where a comment is (#473 item 3).
    """

    def __init__(self, conn, target: Path, source: str, blocks: list[dict], comment_by_id):
        super().__init__(blocks, comment_by_id)
        self._target = target
        self._source = source
        self._snapshot = functools.cache(functools.partial(get_snapshot, conn))

    def place(self, comment: dict) -> _Place:
        """Where *comment* is now; the first rule that answers wins (DR-30).

        1. Its block is still there, unchanged.  This follows a block that moved.
           What leads up to it tells it from a copy of it.
        2. The diff carries its range to words that are still there.
        3. ``find()``'s search.  The diff cannot see text that moved and was
           reworded, nor tell where a text under MIN_RUN words is.
        4. The text is gone, and the place is where it used to be.
        5. Nowhere: the file is empty or gone.

        A range across blocks is placed block by block (``_parts()``).  It is
        edited when a part is edited or gone, and its card is on the first part
        that is left (DR-36).

        A row with no range, or whose version is not kept, has only ``find()``.
        """
        if not comment.get("block_id"):
            return _Place()
        comment = self._searched_for(comment)
        base = self._base_of(comment)
        if base is None:
            return _Place(*self.find(comment))
        parts = [self.place(part) for part in self._parts(comment)]
        if parts:
            left = [part.block for part in parts if part.block is not None]
            if not left:
                return parts[0]
            edited = len(left) < len(parts) or any(part.edited for part in parts)
            return _Place(left[0], edited, last=left[-1])
        block = self._same_copy(base, comment)
        if block is not None:
            return _Place(block)
        if not self._source.strip():
            return _Place()
        carried = carry(base, self._source, comment["range_start"], comment["range_end"])
        block = self._holding(carried.pieces)
        if block is not None:
            return _Place(block, edited=not carried.whole)
        block, edited = self.find(comment)
        # The diff would have found a longer text that is still there unchanged.
        # So this may be another copy of a text that is gone.
        if block is not None and (edited or weight(block["raw"]) < MIN_RUN):
            return _Place(block, edited)
        if carried.after is None:
            return _Place(deleted_at=0)
        start, end = carried.after
        return _Place(
            deleted_at=end, deleted_after=" ".join(self._source[start:end].split())
        )

    def _on_same_text(self, parent: dict, reply: dict) -> bool:
        """And across blocks, on the same range: the first block is not all of it."""
        def text(comment):
            return comment["base_version"], comment["range_start"], comment["range_end"]

        return super()._on_same_text(parent, reply) and (
            text(parent) == text(reply)
            or not (self._parts(parent) or self._parts(reply))
        )

    def _parts(self, comment: dict) -> list[dict]:
        """*comment* as one comment on each block its range touches (DR-36).

        Empty for one inside a single block, which is its own only part.  A block
        without words, such as a separator, is left out if another has some:
        nothing tells it from the next one, so it cannot say what was edited.
        """
        base = self._base_of(comment)
        if base is None:
            return []
        _, starts, blocks = _outline(base, self._target)
        parts = []
        for at, block in zip(starts, blocks):
            start = max(at, comment["range_start"])
            end = min(at + len(block["raw"]), comment["range_end"])
            if start < end:
                shown = range_on_page(block, start - at, end - at)
                parts.append({
                    **comment,
                    "parent_id": None,  # its own text places it
                    "quote": shown and shown["text"],
                    "block_id": block["block_id"],
                    "block_context": block["block_context"],
                    "anchor_text": block["raw"],
                    "range_start": start,
                    "range_end": end,
                })
        if len(parts) < 2:
            return []
        return [p for p in parts if weight(self.range_text(p))] or parts

    def _same_copy(self, base: str, comment: dict) -> dict | None:
        """The block that *comment*'s block of *base* is now, if it is unchanged.

        Two copies are the same one when each has more of the other's lead than
        any other copy has.  Asking both ways keeps a comment whose copy is gone
        off the copy that is left.
        """
        digest = _digest_of(comment)
        old, starts, _ = _outline(base, self._target)
        new = [_digest_of(block) for block in self._blocks]
        olds = [i for i, d in enumerate(old) if d == digest]
        news = [j for j, d in enumerate(new) if d == digest]
        his = max((i for i in olds if starts[i] <= comment["range_start"]), default=None)
        if his is None:
            return None
        now = _only_best(news, lambda j: _lead(old, his, new, j))
        if now is None or _only_best(olds, lambda i: _lead(old, i, new, now)) != his:
            return None
        return self._blocks[now]

    def marks(self, comment: dict, place: _Place, line: int) -> list[dict]:
        """What the page highlights for *comment*, at *place* on the block at *line*.

        Each mark is a ``text`` on the block at ``line``, and which ``copy`` of it
        there.  A ``gap`` highlights nothing: the comment's text used to follow.

        A comment on a whole block marks all the text of it (DR-40).  A block with
        no text, such as an image, has no mark, and the page outlines it.  A reply
        with no selection has the marks of the comment it answers, which can be
        resolved and hidden.  One across blocks marks each block it touches.  A row
        that only has a line has none: nothing says what is on that line now.
        """
        if place.deleted_at is not None:
            return [self._gap(place.deleted_at, line)]
        comment = self._answered(comment, lambda c: c["quote"])
        quote, range_text = comment["quote"], self.range_text(comment)
        parts = self._parts(comment)
        if parts:
            return [
                mark for part in parts
                if (on := self.place(part)).block is not None
                for mark in self.marks(part, on, on.block["start_line"])
            ]
        if quote and range_text in (None, comment["anchor_text"]):
            # Which copy he selected is not known, so his range is the whole block.
            if not place.edited or is_on_page(place.block, quote):
                return [{"line": line, "text": quote, "copy": 0, "gap": False}]
        elif quote:
            return self._pieces(comment) or self._gone(comment, place.block)
        if place.edited and self._searched_for(comment) is comment:
            return self._pieces(comment)
        # What is left is a comment on a whole block, or one whose text is not on
        # the page: the words it selected are gone, or a part of a longer range
        # ends in what the page does not show.
        if place.edited or place.block is None or (
            range_text not in (None, comment["anchor_text"])
        ):
            return []
        # From its first word to its last, as a selection of all of it is marked, so
        # that the two draw one mark.  A block can show text without a word in it.
        whole = range_on_page(place.block, 0, len(place.block["raw"])) or {
            "text": page_text(place.block).strip(), "copy": 0,
        }
        return [{"line": line, **whole, "gap": False}] if whole["text"] else []

    def _pieces(self, comment: dict) -> list[dict]:
        """A mark on each piece of *comment*'s range, on whichever block it is."""
        return [
            {"line": block["start_line"], **found, "gap": False}
            for start, end in self._pieces_of(comment)
            for (at, stop), block in zip(self._block_spans, self._blocks)
            if start < stop and end > at
            and (found := range_on_page(block, max(start - at, 0), end - at))
        ]

    def _gone(self, comment: dict, block: dict) -> list[dict]:
        """What to show for a selection that the diff did not carry to *block*.

        It may be too short for the diff.  When it was the only copy in its block,
        and is the only one in this, it is the same text.  Otherwise a copy that
        is left is not what he selected, and the place where his was is shown.
        """
        line = block["start_line"]
        same = only_copy_on_page(block, comment["anchor_text"], self.range_text(comment))
        if same:
            return [{"line": line, **same, "gap": False}]
        if _digest_of(block) == _digest_of(comment):
            return []  # nothing is gone from it
        after = carry(
            self._base_of(comment), self._source,
            comment["range_start"], comment["range_end"],
        ).after
        start, end = self._block_spans[self._blocks.index(block)]
        if after and start < after[1] <= end:
            return [self._gap(after[1], line)]
        return []

    def _gap(self, at: int, line: int) -> dict:
        """The mark of the place *at*, at the start of its block if no word is before."""
        found = None
        for (start, end), block in zip(self._block_spans, self._blocks):
            if start < at <= end:
                found = place_on_page(block, at - start)
        return {"line": line, **(found or {"text": "", "copy": 0}), "gap": True}

    def _pieces_of(self, comment: dict) -> list[tuple[int, int]]:
        """What is left of *comment*'s own range, as ranges of the text now."""
        base = self._base_of(comment)
        if base is None:
            return []
        start, end = comment["range_start"], comment["range_end"]
        block = self._same_copy(base, comment)
        if block is None:
            return carry(base, self._source, start, end).pieces
        was = max(s for s in _outline(base, self._target)[1] if s <= start)
        now, _ = self._block_spans[self._blocks.index(block)]
        first, last = carry_over_spaces(base[was:], block["raw"], start - was, end - was)
        return [(now + first, now + last)]

    def range_text(self, comment: dict) -> str | None:
        """The text *comment* was written about, None when it has no range."""
        base = self._base_of(comment)
        if base is None:
            return None
        return base[comment["range_start"]:comment["range_end"]]

    def _base_of(self, comment: dict) -> str | None:
        """The version of the document that *comment*'s range counts in."""
        version = comment.get("base_version")
        return self._snapshot(version) if version else None

    @functools.cached_property
    def _block_spans(self) -> list[tuple[int, int]]:
        starts = _starts_of(self._source, self._blocks)
        return [(at, at + len(b["raw"])) for at, b in zip(starts, self._blocks)]

    def _holding(self, pieces: list[tuple[int, int]]) -> dict | None:
        """The block with the most words of *pieces*, the first of equals."""
        # The slice is empty for a piece that is not in the block.
        words = [
            sum(weight(self._source[max(start, s):min(end, e)]) for s, e in pieces)
            for start, end in self._block_spans
        ]
        most = max(words)
        return self._blocks[words.index(most)] if most else None


def _placer_for(conn, target: Path) -> _Placer:
    """A placer for *target* as it is on disk; an unreadable file has no blocks."""
    try:
        source = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        source, blocks = "", []
    else:
        blocks = _anchor_blocks(source, target)
    return _Placer(conn, target, source, blocks, functools.partial(get_comment, conn))


def _new_comment_anchor(
    conn,
    *,
    path: str,
    target: Path,
    line_start: int | None,
    line_end: int | None,
    parent_id: int | None,
    selected: str | None,
    occurrence: int | None,
    quote_first: str | None,
    quote_last: str | None,
    version: str | None,
) -> dict:
    """Where a new comment goes: its thread, lines, block and range, as stored.

    The lines count in *version*, the one the author was reading (DR-31), and
    the anchor is taken from it: the file may have been edited since the page
    was opened.  With no version, or one no longer kept, that is the file on
    disk.  The thread is the one on the block that shows the comment now.

    A reply takes its parent's anchor when it has no selection (DR-36), and also
    when the parent is detached or on deleted text (DR-26).  The two are about the
    same text, so they have to be placed together from then on, and a line given
    with such a reply only has to be on the parent's block.  Every other comment
    needs its lines.
    """
    try:
        on_disk = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        on_disk = None
    base = get_snapshot(conn, version) if version else None
    if base is None:
        base = on_disk
    anchor = {}
    if line_start is not None and base is not None:
        anchor = _block_anchor_for_new_comment(
            target, base, line_start, line_end, selected, occurrence,
            quote_first, quote_last,
        )
    shown_on = anchor.get("block_id")
    if shown_on:
        anchor["base_version"] = save_snapshot(conn, base)
        if base != on_disk:
            block = _placer_for(conn, target).place(
                {"id": None, "quote": selected, **anchor}
            ).block
            shown_on = block and block["block_id"]
    thread_on = _parent_for_new_comment(
        conn,
        explicit=parent_id,
        block_id=shown_on,
        path=path,
        target=target,
    )
    if parent_id:
        parent = get_comment(conn, thread_on)
        if parent["block_id"] and (
            selected is None or _placer_for(conn, target).place(parent).block is None
        ):
            return {
                "parent_id": thread_on,
                **{column: parent[column] for column in (
                    "line_start", "line_end", "anchor_commit", "block_id",
                    "block_offset", "block_context", "anchor_text",
                    "base_version", "range_start", "range_end",
                )},
            }
    if line_start is None or line_end is None:
        raise HTTPException(
            status_code=422,
            detail="line_start and line_end are required, "
            "except on a reply with no quote, or to a comment whose text is gone",
        )
    return {
        "parent_id": thread_on,
        "line_start": line_start,
        "line_end": line_end,
        "anchor_commit": _git_head_if_clean(target) if base == on_disk else None,
        **anchor,
    }


def _resolve_comment_blocks(
    conn, target: Path, source: str, comments: list[dict], blocks: list[dict]
) -> dict[int, int | None]:
    """Place each comment in the document, and say on which block (by start line).

    Placement is written onto the comment dicts and never to the database, so
    each read starts from what was recorded when the comment was written.

    - ``_Placer`` names the block.  A comment on an unchanged block keeps its
      place inside it.  On an edited one it is on the whole block, because a
      line offset into the old wording says nothing about the new one.
    - A comment whose text is gone is ``deleted`` (DR-33).  Its line is where the
      text used to be, after the words ``deleted_after``.
    - A comment it finds no block for is *detached*.  It is never dropped, and
      never put on whatever text now sits at its line (DR-26).  It comes back
      with no lines and no block (``None`` here), and its ``anchor_text`` is what
      says what it was about.
    - A row with no ``block_id`` keeps its stored line.  It is not given an id:
      nothing says that the text at that line is still what it was about.
    - ``marks`` says what the page highlights for it (DR-34).
    """
    placer = _Placer(
        conn, target, source, blocks, {c["id"]: dict(c) for c in comments}.get
    )
    total_lines = len(source.splitlines())
    group_of: dict[int, int | None] = {}
    places: dict[int, _Place] = {}

    for c in comments:
        places[c["id"]] = placer.place(c)
        block, c["edited"], deleted_at, after, last = places[c["id"]]
        c["deleted"] = deleted_at is not None
        c["deleted_after"] = after or None
        c["range_text"] = placer.range_text(c)
        c["detached"] = bool(c.get("block_id")) and block is None and not c["deleted"]
        if c["deleted"]:
            line = source.count("\n", 0, deleted_at) + 1
            c["line_start"] = c["line_end"] = line
            group_of[c["id"]] = _nearest_block_start(blocks, line)
        elif c["detached"]:
            c["line_start"] = c["line_end"] = None
            group_of[c["id"]] = None
        elif block is None:
            # Its line is all this row has.  The line can be between blocks, or
            # one the file has since lost, which the reader cannot scroll to
            # (#468), so it is clamped, but only after the group is taken.
            on = _block_at_line(blocks, c["line_start"])
            group_of[c["id"]] = (
                on["start_line"] if on
                else _nearest_block_start(blocks, c["line_start"])
            )
            c["line_start"] = max(1, min(c["line_start"], total_lines))
            c["line_end"] = max(c["line_start"], min(c["line_end"], total_lines))
        else:
            group_of[c["id"]] = block["start_line"]
            if last is not None:
                c["line_start"] = block["start_line"]
                c["line_end"] = max(block["end_line"], last["end_line"])
                continue
            if _digest_of(block) != _digest_of(c):
                c["line_start"], c["line_end"] = block["start_line"], block["end_line"]
                continue
            # A row written before the offset existed has none to place by, and
            # an offset that names no line of this block no longer describes a
            # position in it; both keep their stored line.
            offset = c.get("block_offset")
            within = raw_offset(block["raw"], offset) if offset is not None else None
            if within is not None:
                # A range may span several blocks, so it keeps its length rather
                # than being truncated to this one: shrinking it would misstate
                # what the comment is about.  Its end can therefore pass the end
                # of the file, and is clamped; its start cannot.
                span = max(c["line_end"] - c["line_start"], 0)
                c["line_start"] = block["start_line"] + within
                c["line_end"] = min(
                    c["line_start"] + span, max(total_lines, c["line_start"])
                )

    for c in comments:
        c["marks"] = [] if c["detached"] else placer.marks(
            c, places[c["id"]], group_of[c["id"]]
        )
    return group_of


def _comments_on_file(conn, path: str, file_path: Path) -> list[dict]:
    """*path*'s comments, by ``file_path``, the stable identity across edits (#404).

    With the legacy rows (``file_path`` NULL) that match the current content id.
    """
    return list_comments_by_path(conn, path) + [
        c
        for c in list_comments(conn, derive_file_id(str(file_path)))
        if c["file_path"] is None
    ]


def _placed_comments(
    conn, path: str, file_path: Path, source: str, blocks: list[dict]
) -> tuple[list[dict], dict[int, int | None]]:
    """Load *path*'s comments and place them against the current render.

    The single entry point for **every** read surface (#468).  Before this,
    ``_resolve_comment_blocks()`` was reachable only through
    ``build_view_payload()``, so the web view followed a comment to the block
    it was written about while ``GET /api/comments`` — and therefore
    ``comments_cli.py``, and therefore every agent reading through it —
    returned the raw stored line and no ``detached`` flag.  On a dirty tree
    those are different lines holding different text for the same comment id,
    and the surface that got it wrong is the one most likely to be acted on.

    Placement is written onto the comment dicts in place rather than offered
    alongside the stored values: a caller that has to opt in is a caller that
    can forget to, which is the whole failure being fixed here.  ``line_start``
    means "where this comment is now" on both surfaces or on neither.

    Returns the comments (unordered — each surface sorts for its own reader)
    and each one's containing block start line, which only the view uses.  A
    detached comment has neither: its lines and its block are ``None``.
    """
    comments = _comments_on_file(conn, path, file_path)
    return comments, _resolve_comment_blocks(conn, file_path, source, comments, blocks)


# ── Routes ──────────────────────────────────────────────────────────────


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    """Directory browser / file list."""
    files = _list_files(_source_root)
    resp = templates.TemplateResponse(
        request,
        "index.html",
        context={"files": files, "root": str(_source_root)},
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


# Keys of build_view_payload() that /api/source exposes; `blocks` is omitted
# because the client renders them through its own warm runtime (#447).
API_SOURCE_KEYS = ("path", "file_id", "version", "source", "toc",
                   "comments_by_block", "detached_comments")


def build_view_payload(path: str) -> dict:
    """Build everything needed to present *path*: blocks, TOC, comments.

    Single source of truth shared by ``/view`` (server-side render) and
    ``/api/source`` (SPA soft navigation, #447) so the two cannot drift.

    The text is kept as a snapshot, and its ``version`` goes to the page, which
    sends it back with a comment (DR-31).
    """
    file_path = _resolve_typed_file(path, REVIEW_EXTS)
    source = file_path.read_text(encoding="utf-8", errors="replace")
    # `path` is passed so links relative to this file resolve against its own
    # directory rather than against `/view`, where the browser sits.
    blocks = render_markdown_blocks(source, path)
    # A table has no headings; a record starting with `#` is a cell.
    toc = [] if file_path.suffix.lower() in TABLE_EXTS else extract_toc(source)
    fid = derive_file_id(str(file_path))

    conn = _conn()
    try:
        version = save_snapshot(conn, source)
        comments, group_of = _placed_comments(conn, path, file_path, source, blocks)

        # Order each block's comments as threads (#465 Phase 2): a root,
        # then the replies chained onto it, then the next root.  A reply is
        # written after the root it answers but not necessarily after every
        # other root, so time order alone would separate a reply from what it
        # replies to.
        root_of = _thread_root_of(comments, group_of)
        for c in comments:
            # Replies nest under their *root*, not one indent deeper per hop:
            # the chain is how a thread is recorded, two levels is how it is
            # read.  A reply whose root is not in the same block group resolves
            # to itself and so renders as a root — visible, and not indented
            # under a comment the reader cannot see.
            c["depth"] = 0 if root_of[c["id"]] is c else 1

        comments = sorted(
            comments,
            key=lambda c: (
                group_of[c["id"]] or 0,
                root_of[c["id"]]["created_at"],
                root_of[c["id"]]["id"],
                c["depth"],
                c["created_at"],
                c["id"],
            ),
        )

        # Group ALL comments by their containing block's start_line.
        # One list per block, as #402 left it: no reply_map, no nested markup.
        # The nesting Phase 2 adds is carried by `depth` and by the order, so
        # every comment — root, reply, or reply whose root is elsewhere —
        # still appears in exactly one block's list, or in the detached one.
        detached = [c for c in comments if c["detached"]]
        comments_by_block: dict[int, list[dict]] = {}
        for c in comments:
            if c["detached"]:
                continue
            comments_by_block.setdefault(group_of[c["id"]], []).append(c)
    finally:
        conn.close()

    return {
        "path": path,
        "file_id": fid,
        "version": version,
        "source": source,
        "toc": toc,
        "comments_by_block": comments_by_block,
        "detached_comments": detached,
        "blocks": blocks,
    }


@app.get("/view", response_class=HTMLResponse)
async def view_file(request: Request, path: str = Query(...)):
    """Render a file with per-line anchors and comments."""
    payload = build_view_payload(path)
    # Row/TOC/header markup comes from the same Python builders the client
    # runs after a soft swap (#451), so the two renders cannot drift.
    resp = templates.TemplateResponse(
        request,
        "view.html",
        context={
            **payload,
            "files": _list_files(_source_root),
            "row_specs": source_row_specs(payload["blocks"]),
            "toc_specs": toc_item_specs(payload["toc"]),
            "header": header_fields(payload),
        },
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/download")
async def download_file(path: str = Query(...)):
    """Serve a PDF or image as an attachment (DR-5), or a reviewable file's
    raw source for the header's Download button (DR-21).

    ``attachment`` rather than inline matters most for SVG, which can carry
    script and would otherwise run on this origin.
    """
    target = _resolve_typed_file(path, DOWNLOAD_EXTS | REVIEW_EXTS)
    return FileResponse(
        target,
        filename=target.name,
        content_disposition_type="attachment",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


@app.get("/open")
async def open_file(path: str = Query(...)):
    """Serve an HTML file inline, for the browser to show in a new tab (DR-20).

    ``sandbox`` gives the page an opaque origin and runs none of its script, so
    a file in the vault cannot act on this server as the reader.
    """
    target = _resolve_typed_file(path, OPEN_EXTS)
    return FileResponse(
        target,
        media_type="text/html",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


@app.get("/api/source")
async def api_source(path: str = Query(...)):
    """Return the raw source + TOC + comments for a file as JSON (#447).

    Used by the client to switch files without a full page load (which would
    re-boot the Pyodide runtime).  ``blocks`` are deliberately omitted: the
    client renders them through its already-warm runtime.
    """
    return _source_response(path)


def _source_response(path: str) -> JSONResponse:
    payload = build_view_payload(path)
    resp = JSONResponse(
        content={k: payload[k] for k in API_SOURCE_KEYS}
    )
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _changed(request: Request, path: str, fragment: str = "") -> JSONResponse | RedirectResponse:
    """What a form route answers once the comments of *path* have changed.

    The page's script asks for JSON and draws the comments in place (DR-41).  A
    form posted by the browser itself goes back to the file view.
    """
    if "application/json" in request.headers.get("accept", ""):
        return _source_response(path)
    return RedirectResponse(url=f"/view?path={quote(path)}{fragment}", status_code=303)


@app.post("/comment")
async def add_comment(
    request: Request,
    file_id: str = Form(...),
    path: str = Form(...),
    line_start: int | None = Form(None),
    line_end: int | None = Form(None),
    author: str = Form("anon"),
    body: str = Form(...),
    parent_id: int | None = Form(None),
    # Not named ``quote``: that would shadow urllib's quote() in the redirect.
    selected: str | None = Form(None, alias="quote"),
    quote_occurrence: int | None = Form(None),
    # The part of the quote in the first block it touches, and in the last (DR-36).
    quote_first: str | None = Form(None),
    quote_last: str | None = Form(None),
    version: str | None = Form(None),
):
    """Create a comment (or reply)."""
    target = _resolve_typed_file(path, REVIEW_EXTS)  # validate path is inside source root
    selected = _quote_for_new_comment(selected)
    conn = _conn()
    try:
        create_comment(
            conn,
            file_id=file_id,
            author=_author_from_request(request, author),
            body=body,
            file_path=path,
            quote=selected,
            **_new_comment_anchor(
                conn,
                path=path,
                target=target,
                line_start=line_start,
                line_end=line_end,
                parent_id=parent_id,
                selected=selected,
                occurrence=quote_occurrence,
                quote_first=quote_first,
                quote_last=quote_last,
                version=version,
            ),
        )
    finally:
        conn.close()
    # Only a reply to a detached comment is posted without a line.
    fragment = "detached-comments" if line_start is None else f"L{line_start}"
    return _changed(request, path, f"#{fragment}")


@app.post("/comment/{comment_id}/resolve")
async def resolve(request: Request, comment_id: int, path: str = Form(...)):
    _resolve_typed_file(path, REVIEW_EXTS)
    _reject_unusable_comment_id(comment_id)
    conn = _conn()
    try:
        _reject_unknown_comment(comment_id, resolve_comment(conn, comment_id))
    finally:
        conn.close()
    return _changed(request, path)


@app.post("/comment/{comment_id}/unresolve")
async def unresolve(request: Request, comment_id: int, path: str = Form(...)):
    _resolve_typed_file(path, REVIEW_EXTS)
    _reject_unusable_comment_id(comment_id)
    conn = _conn()
    try:
        _reject_unknown_comment(comment_id, unresolve_comment(conn, comment_id))
    finally:
        conn.close()
    return _changed(request, path)


# ── JSON API (#435) ───────────────────────────────────────────────────


@app.get("/api/comments")
async def api_get_comments(path: str = Query(...)):
    """Return JSON list of comments for a file.

    ``line_start``/``line_end`` are where the comment sits in the file *as it
    is on disk now* — the same placement ``/view`` shows, through the same code
    (#468).  A ``detached`` comment has no lines, because its text is gone, and
    is listed last.
    """
    # Validates the path is inside the source root, returns 403/404.
    file_path = _resolve_typed_file(path, REVIEW_EXTS)
    source = file_path.read_text(encoding="utf-8", errors="replace")
    conn = _conn()
    try:
        comments, _ = _placed_comments(
            conn, path, file_path, source, _anchor_blocks(source, file_path)
        )
        # Sorted by the *placed* line, so the listing reads in the order the
        # reader will meet the comments in the file.
        comments.sort(
            key=lambda c: (c["detached"], c["line_start"] or 0, c["created_at"])
        )
    finally:
        conn.close()
    return JSONResponse(content=comments)


class _CommentCreate(BaseModel):
    file_id: str
    path: str
    line_start: int | None = None
    line_end: int | None = None
    author: str = "anon"
    body: str
    parent_id: int | None = None
    quote: str | None = None
    quote_occurrence: int | None = None
    quote_first: str | None = None
    quote_last: str | None = None
    version: str | None = None


@app.post("/api/comments", status_code=201)
async def api_post_comment(payload: _CommentCreate, request: Request):
    """Create a comment from a JSON body, return the created comment as JSON."""
    target = _resolve_typed_file(payload.path, REVIEW_EXTS)
    selected = _quote_for_new_comment(payload.quote)
    conn = _conn()
    try:
        comment = create_comment(
            conn,
            file_id=payload.file_id,
            author=_author_from_request(request, payload.author),
            body=payload.body,
            file_path=payload.path,
            quote=selected,
            **_new_comment_anchor(
                conn,
                path=payload.path,
                target=target,
                line_start=payload.line_start,
                line_end=payload.line_end,
                parent_id=payload.parent_id,
                selected=selected,
                occurrence=payload.quote_occurrence,
                quote_first=payload.quote_first,
                quote_last=payload.quote_last,
                version=payload.version,
            ),
        )
    finally:
        conn.close()
    return JSONResponse(content=comment, status_code=201)


# ── Blame JSON API (#443 spike) ──────────────────────────────────────────

@app.get("/api/blame")
async def api_blame(path: str = Query(...)):
    """Return per-line git-blame data as JSON for a tracked file.

    Response: ``{"lines": [{"line": int, "commit": str, "author": str,
    "date": str, "content": str}, ...]}``
    """
    target = _resolve_typed_file(path, REVIEW_EXTS)
    d = str(target.parent)
    name = target.name
    try:
        result = subprocess.run(
            ["git", "-C", d, "blame", "--porcelain", "--", name],
            # `errors="replace"`: porcelain blame echoes the file's content, so
            # one non-UTF-8 byte in a tracked file would raise here and reach
            # the client as a 500 — not one of the failures this route maps
            # below (502 for no answer, 404 for git's refusal).  Matches how
            # every other reader of the source decodes it.  Own `subprocess.run`
            # rather than `_git_run()`: 15s timeout, not its 5s.
            capture_output=True, text=True, errors="replace", timeout=15,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        raise HTTPException(status_code=502, detail="git blame unavailable")
    if result.returncode != 0:
        raise HTTPException(
            status_code=404,
            detail="File is not git-tracked or blame failed",
        )

    # Parse porcelain output into per-line records.
    lines: list[dict] = []
    current_commit = ""
    commit_meta: dict[str, dict] = {}  # commit -> {author, date}
    line_num = 0
    for raw_line in result.stdout.splitlines():
        m = _BLAME_HEADER_RE.match(raw_line)
        if m:
            current_commit = m.group(1)
            line_num = int(m.group(3))
            if current_commit not in commit_meta:
                commit_meta[current_commit] = {"author": "", "date": ""}
        elif raw_line.startswith("author "):
            commit_meta[current_commit]["author"] = raw_line[7:]
        elif raw_line.startswith("author-time "):
            commit_meta[current_commit]["date"] = raw_line[12:]
        elif raw_line.startswith("\t"):
            meta = commit_meta.get(current_commit, {"author": "", "date": ""})
            lines.append({
                "line": line_num,
                "commit": current_commit[:12],
                "author": meta["author"],
                "date": meta["date"],
                "content": raw_line[1:],
            })

    return JSONResponse(content={"lines": lines})


# ── Render / parity-fixture API (#443 spike) ─────────────────────────────


@app.post("/api/render")
async def api_render(request: Request):
    """Render markdown source and return block ranges as JSON.

    Request body: ``{"source": "<markdown text>"}``
    Response: ``{"blocks": [{"start_line": int, "end_line": int}, ...]}``
    """
    body = await request.json()
    source = body.get("source", "")
    blocks = render_markdown_blocks(source)
    return JSONResponse(content={
        "blocks": [
            {"start_line": b["start_line"], "end_line": b["end_line"]}
            for b in blocks
        ]
    })


@app.get("/api/parity-fixture")
async def api_parity_fixture():
    """Return the canonical parity-test fixture and its expected ranges.

    Used by the Pyodide preview page to run the client-side parity check
    against the same fixture used by test_parity.py.
    """
    from parity_fixture import EXPECTED_RANGES, PARITY_FIXTURE

    return JSONResponse(content={
        "source": PARITY_FIXTURE,
        "expected_ranges": [
            {"start_line": s, "end_line": e} for s, e in EXPECTED_RANGES
        ],
    })


# ── Pyodide spike preview (#443) ─────────────────────────────────────────


@app.get("/spike/preview", response_class=HTMLResponse)
async def spike_preview(request: Request):
    """Pyodide-powered in-browser markdown preview (spike page)."""
    return templates.TemplateResponse(
        request,
        "spike_preview.html",
        context={},
    )


@app.get("/spike/renderer.py")
async def spike_renderer_source():
    """Serve renderer.py source for Pyodide to load verbatim.

    ``no-store`` for the reason ``/py/view_specs.py`` gives, where the
    consequence is worse: the browser re-render *overwrites* the server's HTML,
    so a cached renderer puts its own output onto a page the server had already
    rendered correctly.  Every fix to this module then looks un-shipped to
    whoever is holding the stale copy.
    """
    source = (BASE_DIR / "renderer.py").read_text(encoding="utf-8")
    resp = JSONResponse(content={"source": source})
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ── Shared Python modules served to the browser (#451) ──────────────────


@app.get("/py/view_specs.py")
async def view_specs_source():
    """Serve view_specs.py source for Pyodide to load verbatim (#451).

    The client executes the very module the server imports, so the soft-swap
    markup and the Jinja markup are built by the same code.  ``no-store``
    keeps that guarantee airtight: a cached copy could run stale builder code
    against freshly rendered server markup.
    """
    source = (BASE_DIR / "view_specs.py").read_text(encoding="utf-8")
    resp = JSONResponse(content={"source": source})
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ── Entrypoint ──────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="doc-review server")
    parser.add_argument("source", help="File or directory to serve for review")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=28080)
    parser.add_argument("--db", default="comments.db", help="SQLite DB path")
    parser.add_argument(
        "--identity-header",
        default=None,
        metavar="NAME",
        help=(
            "Header an identity-aware proxy sets to the signed-in user's "
            "address, used as the comment author "
            "(Cf-Access-Authenticated-User-Email for Cloudflare Access, "
            "X-Goog-Authenticated-User-Email for GCP IAP). Off by default: "
            "set it only when a proxy really is in front, because the header "
            "is client-supplied otherwise."
        ),
    )
    args = parser.parse_args()

    source = Path(args.source).resolve()
    if not source.exists():
        parser.error(f"Source path does not exist: {source}")

    # If a single file is given, serve its parent directory.
    if source.is_file():
        configure(source.parent, args.db, args.identity_header)
    else:
        configure(source, args.db, args.identity_header)

    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
