"""Render-spec builders for the source table, TOC and file header (#451).

ONE source of truth for the row/TOC markup shape.  The same functions are
consumed by:

- the server-side Jinja render (``templates/view.html`` via ``/view``), and
- the client-side soft swap, which loads this file verbatim into the warm
  Pyodide runtime (``GET /py/view_specs.py``).

Keeping both paths on the same code makes it structurally impossible for a
swapped-in file to render differently from a fresh ``/view`` — the drift these
used to be two copies of lived in ``static/nav_logic.js``.

Two constraints shape this module:

- **No imports.**  Pyodide loads it as a bare file next to ``renderer.py``,
  with nothing but micropip'd ``markdown-it-py`` in the environment.
- **camelCase spec keys.**  These dicts cross the WASM bridge and are consumed
  verbatim by DOM code in ``static/app.js``; they are a JS-facing contract, not
  Python-internal data.

The ``id="L{start_line}"`` anchor built here is what comments are attached to.
It must not change (cf. the 2026-07-22 comment-loss incident).
"""


# Themes presentation mode ships CSS for (#452; the last four DR-2).  An
# unknown front-matter value falls back to "default" rather than reaching a
# class attribute.
PRESENTATION_THEMES = (
    "default", "gaia", "uncover",
    "swiss-modern", "paper-ink", "dark-botanical", "vintage-editorial",
)

# Per-slide layouts presentation mode ships CSS for (#462; the last four
# DR-11).  Same rule as the themes above: the name lands in a class attribute,
# so only ours may reach it.
PRESENTATION_LAYOUTS = (
    "default", "title", "centered", "quote",
    "section", "big-number", "agenda", "two-column",
)

# The one layout that cuts its slide into regions (DR-11), and the comment
# that marks its column break.  Marp has no column syntax, and it splits a
# slide on any ruler, `***` included, so the break has to be something Marp
# shows nobody: an HTML comment.
_TWO_COLUMN = "two-column"
_COLUMN_BREAK = "column"

# The two Marp spellings of the layout directive.  They differ only in scope:
# the leading underscore marks a "spot" directive, which applies to the slide
# it sits on and no other; the bare form is global and carries forward.
_SPOT_LAYOUT = "_class"
_GLOBAL_LAYOUT = "class"


def row_class(comment_count):
    """CSS classes for a source row, flagged when it carries comments."""
    return "source-line" + (" has-comments" if comment_count else "")


def line_label(block):
    """Gutter label: ``"4"`` for a single line, ``"4-7"`` for a range."""
    start, end = block["start_line"], block["end_line"]
    return f"{start}-{end}" if end != start else str(start)


def _comment_count(comments_by_block, start_line):
    """Open comments anchored to *start_line*.

    A resolved comment is hidden until the reader asks for it (DR-29), so it
    does not tint its block or count in the marker.  ``app.js`` redraws both
    when the reader shows resolved comments.

    The server passes a dict keyed by int; the same dict arrives from JSON on
    the client keyed by str.  Both must resolve or a soft swap would silently
    drop the comment markers.
    """
    if not comments_by_block:
        return 0
    entries = comments_by_block.get(start_line)
    if entries is None:
        entries = comments_by_block.get(str(start_line))
    return sum(1 for c in entries or [] if not c.get("resolved"))


def source_row_specs(blocks, comments_by_block=None):
    """Describe the source table rows for a rendered document."""
    specs = []
    for block in blocks or []:
        count = _comment_count(comments_by_block, block["start_line"])
        specs.append(
            {
                "id": f"L{block['start_line']}",
                "rowClass": row_class(count),
                "startLine": block["start_line"],
                "endLine": block["end_line"],
                "label": line_label(block),
                "html": block["html"],
                "commentCount": count,
            }
        )
    return specs


def toc_item_specs(toc):
    """Describe the table-of-contents entries in the file navigator."""
    return [
        {
            "className": f"toc-item toc-level-{entry['level']}",
            "href": f"#L{entry['start_line']}",
            "text": entry["text"],
        }
        for entry in toc or []
    ]


def _is_column_break(block):
    """Is *block* exactly ``<!-- column -->``?  Checked by ``type`` for the
    reason ``comment_directives`` gives: a marker shown as code is content."""
    if block.get("type") != "paragraph":
        return False
    bodies = _comment_bodies((block.get("raw") or "").strip())
    return bodies is not None and [b.strip().lower() for b in bodies] == [
        _COLUMN_BREAK
    ]


def _regions(entries):
    """Cut a two-column slide's ``(block, spec)`` entries into regions.

    A leading heading spans both columns.  The first column break splits the
    rest and is dropped, as a delimiter; with no break the body splits in half,
    the left column taking the odd row.  Returns the rows and the regions, each
    region a ``start``/``end`` slice of those rows, so the rows themselves stay
    the review rows verbatim.
    """
    rows = []
    regions = []
    if entries and entries[0][0].get("type") == "heading":
        rows.append(entries[0][1])
        regions.append({"name": "head", "start": 0, "end": 1})
        entries = entries[1:]
    cut = next((i for i, (b, _) in enumerate(entries) if _is_column_break(b)), None)
    if cut is None:
        half = (len(entries) + 1) // 2
        left, right = entries[:half], entries[half:]
    else:
        left, right = entries[:cut], entries[cut + 1 :]
    for name, part in (("left", left), ("right", right)):
        start = len(rows)
        rows.extend(spec for _, spec in part)
        regions.append({"name": name, "start": start, "end": len(rows)})
    return rows, regions


def _append_slide(slides, entries, layout):
    """Append a slide unless it would be blank (leading/adjacent breaks).

    *entries* are ``(block, spec)`` pairs.  The block is needed only to find a
    two-column slide's regions, and only once the slide's layout is known,
    because a ``_class`` directive may sit anywhere on it.
    """
    if layout == _TWO_COLUMN:
        rows, regions = _regions(entries)
    else:
        rows, regions = [spec for _, spec in entries], []
    if not rows:  # also a two-column slide holding nothing but its break
        return
    slides.append(
        {
            "index": len(slides),
            "number": len(slides) + 1,
            "layout": layout,
            "rows": rows,
            "regions": regions,
        }
    )


def _is_slide_break(block):
    """Is *block* a Marp slide break?

    Marp splits on ``---``.  ``***`` and ``___`` are thematic breaks too, but
    they are not slide breaks — they stay visible on the slide rather than
    silently cutting the deck.  Checking ``type`` rather than the rendered HTML
    keeps this decision structural: a ``---`` inside a fence is content, and a
    ``---`` under a text line is a setext heading underline, and neither is
    typed ``hr``.
    """
    return block.get("type") == "hr" and set(block.get("raw", "").strip()) == {"-"}


def _comment_bodies(raw):
    """The inner text of each HTML comment in *raw*, or ``None`` if *raw* is
    not wholly a run of comments.

    A run rather than a single comment (MS-608), because markdown-it continues
    a paragraph lazily: ``<!-- _class: quote -->\\n<!-- paginate: true -->`` is
    one block, which is how a real Marp deck writes its directives.  Only
    whitespace may separate them.

    Each comment closes at its *own* first ``-->``.  Scanning to the last one
    instead would read ``<!-- a --> middle <!-- b -->`` as a single comment and
    its prose as directive text, and ``slide_specs`` would drop that prose off
    the deck (MS-607).  Searching from index 4 also rejects ``<!-->``, where
    the opener and the closer would otherwise share characters.  Returning
    ``None`` rather than ``[]`` keeps ``<!---->`` — a real, empty comment —
    distinct from prose.

    ``renderer._COMMENTS_ONLY_RE`` is the same test, spelled
    ``\\A<!--(?:(?!-->).)*-->(?:\\s*<!--(?:(?!-->).)*-->)*\\Z``, where the
    per-character ``(?!-->)`` does this job.  The two cannot be shared, because
    this module imports nothing — see the constraints at the top — so
    ``test_presentation`` asserts on the pair together.  Change one and change
    the other: if the renderer blanks a block this calls content, a comment
    shows as body text, and if this drops a block the renderer keeps, the deck
    loses prose.
    """
    bodies = []
    rest = raw
    while True:
        if not rest.startswith("<!--"):
            return None
        close = rest.find("-->", len("<!--"))
        if close < 0:
            return None
        bodies.append(rest[len("<!--") : close])
        rest = rest[close + len("-->") :]
        if not rest:
            return bodies
        # Emptiness is tested *before* stripping, so a trailing newline is
        # content and not an accepted separator.  The regex spells the same
        # asymmetry with `\\s*` inside the repeated group and `\\Z` outside it,
        # and `"<!-- a -->\\n"` is the parity case that holds the two together.
        rest = rest.lstrip()


def _is_all_comments(raw):
    """Is *raw* wholly a run of HTML comments?  See ``_comment_bodies``."""
    return _comment_bodies(raw) is not None


def comment_directives(block):
    """Marp directives carried by *block*, or ``{}`` if it carries none.

    Read from ``raw``, never from ``html``.  The parser runs with
    ``html: False`` (``renderer.py``), so an HTML comment is not invisible
    here — it arrives as an ordinary ``paragraph`` whose html is the *escaped*
    comment text, which is why a real Marp deck used to render its own
    directives as visible body text on the slide.

    A block counts as a directive block only when it is a ``paragraph``, is
    entirely HTML comment, every line inside those comments reads
    ``key: value``, and at least one key is a directive this module acts on.
    The lines are pooled across the run, so a later comment can carry the
    layout and a single non-directive line anywhere disqualifies the whole
    block — the same all-or-nothing rule a multi-line comment already had, and
    for the same reason.  An ordinary comment
    (``<!-- TODO: later -->``) is deliberately left alone: swallowing every
    comment would delete document content on the strength of a guess, and that
    block carries a comment anchor like any other.

    The ``type`` check is structural for the same reason ``_is_slide_break``
    checks it: a directive *shown as an example* is content.  Indented code
    keeps its indentation in ``raw`` but strips to a bare comment, so the text
    alone cannot tell a directive from a deck documenting one.
    """
    if block.get("type") != "paragraph":
        return {}
    raw = (block.get("raw") or "").strip()
    bodies = _comment_bodies(raw)
    if bodies is None:
        return {}
    directives = {}
    for line in "\n".join(bodies).split("\n"):
        line = line.strip()
        if not line:
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip():
            return {}
        directives[key.strip().lower()] = value.strip()
    if _SPOT_LAYOUT not in directives and _GLOBAL_LAYOUT not in directives:
        return {}
    return directives


def _layout_name(name):
    """Whitelist a layout name on its way into a CSS class (cf. ``theme``)."""
    return name if name in PRESENTATION_LAYOUTS else "default"


def slide_specs(blocks, comments_by_block=None):
    """Group the review-mode rows into slides (#452).

    A slide is the run of blocks between two ``---`` breaks.  The rows are the
    *same* specs ``source_row_specs()`` builds for review mode — presentation
    mode is a grouping layer, not a second markup path — so every block keeps
    an identical line range, and therefore an identical ``id="L{start_line}"``
    comment anchor, in both modes.

    The breaks themselves are delimiters, and front matter and ``_class``
    directive blocks are metadata, so none of them becomes slide content.
    Dropping a block is safe; renumbering one is not, so nothing here touches
    a line range.  A ``two-column`` slide's column break is dropped the same
    way, and its ``regions`` slice the rows rather than copying them (DR-11).
    """
    specs = source_row_specs(blocks, comments_by_block)
    slides = []
    entries = []
    spot = ""     # this slide only, cleared at every break
    global_ = ""  # carries forward until another `class:` replaces it
    for block, spec in zip(blocks or [], specs):
        if _is_slide_break(block):
            _append_slide(slides, entries, _layout_name(spot or global_))
            entries = []
            spot = ""
            continue
        if block.get("type") == "front_matter":
            continue
        directives = comment_directives(block)
        if directives:
            spot = directives.get(_SPOT_LAYOUT, spot)
            global_ = directives.get(_GLOBAL_LAYOUT, global_)
            continue
        entries.append((block, spec))
    _append_slide(slides, entries, _layout_name(spot or global_))
    return slides


def front_matter_directives(source):
    """Global directives from a leading ``---`` front-matter block.

    Mirrors the ``front_matter`` parser rule: the block opens only on line 1
    and runs to the next bare ``---``.  Values are returned as written; the
    caller decides what a directive means.
    """
    lines = (source or "").split("\n")
    if not lines or lines[0].strip() != "---":
        return {}
    directives = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return directives
        key, sep, value = line.partition(":")
        if sep and key.strip():
            directives[key.strip().lower()] = value.strip()
    return {}  # unterminated: the parser does not see front matter either


# Front-matter values that switch the chrome off (DR-12).  It is on unless a
# deck says otherwise, because the frame is what lets one slide, screenshotted
# or printed alone, say which deck it came from.
_CHROME_OFF = ("false", "off", "no")


def _unquote(value):
    """A front-matter value without the YAML quotes round it."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _h1_text(block):
    """The text of *block* if it is a level-1 heading, else ``None``.

    Checked by ``type`` like ``_is_slide_break``: a ``# line`` inside a fence
    is content, not a title.  The text is the heading's markdown as written,
    the same text the TOC shows, and it reaches the page as ``textContent``.
    The level is read off the rendered tag, not the raw text: ``#tag``
    underlined with ``---`` is a setext h2 that merely starts with a hash.
    """
    if block.get("type") != "heading" or not block.get("html", "").startswith("<h1"):
        return None
    lines = (block.get("raw") or "").strip().split("\n")
    if len(lines) > 1:  # setext: the text, then its `===` underline
        return " ".join(line.strip() for line in lines[:-1])
    text = lines[0].strip()[1:].strip()
    # An ATX heading may close with a run of `#`, set off by a space.
    closed = text.rstrip("#")
    if closed != text and (not closed or closed[-1] == " "):
        text = closed.strip()
    return text


def chrome_specs(blocks, directives):
    """The frame drawn round every slide (DR-12), or ``None`` when it is off.

    The top bar names the deck: Marp's ``header`` directive when the deck
    sets one, even to nothing, else its ``title``, else its first non-empty
    h1.  The
    footer carries Marp's ``footer`` text, if any, on a line along the bottom
    edge.  ``chrome: false`` turns the whole frame off.
    """
    if _unquote(directives.get("chrome", "")).lower() in _CHROME_OFF:
        return None
    if "header" in directives:
        header = _unquote(directives["header"])
    else:
        header = _unquote(directives.get("title", ""))
        if not header:
            header = next(
                (t for t in map(_h1_text, blocks or []) if t), ""
            )
    return {"header": header, "footer": _unquote(directives.get("footer", ""))}


def presentation_specs(blocks, comments_by_block=None, source=""):
    """Everything the client needs to present a document as slides (#452).

    Honours the global ``marp`` / ``theme`` / ``paginate`` front-matter
    directives, the slide chrome's ``title`` / ``header`` / ``footer`` /
    ``chrome`` (DR-12), plus the per-slide ``_class`` / ``class`` layout
    directives each slide carries on its own spec (#462).
    """
    directives = front_matter_directives(source)
    slides = slide_specs(blocks, comments_by_block)
    theme = directives.get("theme", "")
    return {
        # Metadata-gated (#455): presenting arbitrary markdown makes no sense,
        # so the deck must be *declared*.  v1 also offered it to anything that
        # happened to split into more than one slide, which handed a Present
        # button to any prose document containing two `---` rules.
        # The declaration is necessary but not sufficient — front matter that
        # swallows the whole file leaves nothing to present, and the button
        # would be dead.
        "available": directives.get("marp", "").lower() == "true" and bool(slides),
        # Lands in a CSS class name, so it may only ever be one of ours.
        "theme": theme if theme in PRESENTATION_THEMES else "default",
        "paginate": directives.get("paginate", "").lower() == "true",
        "chrome": chrome_specs(blocks, directives),
        "slides": slides,
    }


# Characters a path keeps unescaped in a query value: encodeURIComponent's
# set plus "/", so a nested path stays readable in the address bar.
_URL_SAFE = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~/"
)


def _url_quote(text):
    """*text* percent-encoded as UTF-8 for a query value, without urllib."""
    out = []
    for ch in text:
        if ch in _URL_SAFE:
            out.append(ch)
        else:
            out.extend("%{:02X}".format(b) for b in ch.encode("utf-8"))
    return "".join(out)


def header_fields(data):
    """Header + comment-form fields for a document.

    The form fields must follow the file on screen, or comments would be
    posted against the previously viewed one.
    """
    path = data["path"]
    # DR-14: the title row links the folder part home, so the two halves are
    # rendered apart.  A file at the root has an empty folder.
    folder, _, name = path.rpartition("/")
    return {
        "title": path,
        "titleFolder": folder + "/" if folder else "",
        "titleName": name,
        "fileIdLabel": str(data["file_id"])[:12] + "\u2026",
        "documentTitle": "doc-review \u2014 " + data["path"],
        "formFileId": data["file_id"],
        "formPath": data["path"],
        # DR-21: the Download button saves the file's raw source.
        "downloadUrl": "/download?path=" + _url_quote(path),
    }
