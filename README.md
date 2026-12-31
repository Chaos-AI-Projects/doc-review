# doc-review

Block-anchored markdown review web app. Point it at a directory of markdown, read the files in a
browser, and attach comments that stay anchored to the text you selected as the document is edited
around them.

It does three things:

- **Render and review.** Browse a source tree, read rendered markdown, and thread comments against
  individual blocks.
- **Serve a JSON API.** Read and post comments over HTTP, so an agent or a script can review a
  document without a browser.
- **Present a deck.** A document whose front matter declares `marp: true` can be shown as slides,
  over the same blocks review mode renders.

## Quick Reference

```bash
# Install dependencies (Python 3.10+), declared in pyproject.toml.
# Every command in this block is run from the monorepo root.
pip install -e doc-review

# Add the test dependencies as well
pip install -e "doc-review[dev]"

# Run server (serve a directory for review)
python doc-review/server.py /path/to/docs --host 127.0.0.1 --port 28080

# Run tests
cd doc-review && pytest -v
```

`server.py` takes the directory to serve as its one positional argument, plus `--host`, `--port`,
`--db` and `--identity-header`. Give it a single file instead and it serves that file's parent
directory. The database defaults to `comments.db` in the working directory.

`--identity-header` names the request header an identity-aware proxy sets to the signed-in user's
address, and a comment arriving with that header is attributed to that address instead of `anon`.
Naming the header is what makes it trusted, so set the flag only when a proxy really does sit in
front and strips a client-supplied copy. Behind Cloudflare Access the header is
`Cf-Access-Authenticated-User-Email`; behind GCP IAP it is `X-Goog-Authenticated-User-Email`, whose
`accounts.google.com:` subject prefix is stripped. Left unset, the header is ignored, which is what
keeps a direct loopback caller from claiming any identity it likes.

**Everything under the served directory is readable, not just the markdown.** A path that climbs
out of the root is refused with a 403, but inside it there is no extension filter on the read path:
`/view` and `/api/source` will serve a `.json`, a `.env` or a private key verbatim. `GET /` only
*lists* `.md` and `.markdown`, which makes the rest unlisted rather than unreachable. Combined with
having no authentication, that makes the choice of root a security decision. Do not point it at a
directory holding anything you would not publish to whoever can reach the port.

A few routes serve the app's own files rather than anything under the root, so a careful choice of
root does not govern them: `/static/*`, `/spike/preview`, and `/spike/renderer.py` and
`/py/view_specs.py`, which the client renderer fetches to run the same Python the server does.

## Render and review

`GET /` lists the `.md` and `.markdown` files under the served root. `GET /view?path=<rel>` renders
any file under it, listed or not, through the markdown renderer.

The view is three columns on a desktop and stacked panels on a phone:

- The **Contents** pane, the current document's table of contents. The handle on its right edge hides
  it and gives its width to the document. The **Contents** button in the header does the same. The
  browser remembers the choice for the next page. A phone has no handle: the pane starts closed on
  every page and the **Contents** button opens it. The file tree and its filter box open from the
  **Files** button.
- The **document**, one table row per markdown block, with the block's line range in the gutter.
  A block is a heading, paragraph, list, table, code fence, mermaid diagram or similar.
- The **Comments** pane, which lists every open comment of the document, in document order. Clicking
  highlighted text scrolls the pane to its card, and clicking a card scrolls the document to its
  text. The **Comments** button hides the pane. On a phone the pane starts closed, and the button
  opens it above the text. A tap on highlighted text opens the cards in a panel under that block.

To comment, select text. A **Comment** button appears at the end of the selection, and pressing it
opens the form. The selection can run across blocks. A block with no text to select, such as an
image, a diagram or a separator, has a **+** in its margin that comments on the whole block. A click
never opens a form. On a phone the form opens in a panel under the block, and a second tap on the
highlight closes a panel that has no form in it. Every comment has a **Reply** button.

Relative links between served files are rewritten to `/view` URLs, so a link to a sibling document
navigates inside the app rather than 404ing.

### Mermaid diagrams

A fence tagged `mermaid` is drawn as a diagram rather than shown as code:

````markdown
```mermaid
graph TD
    A-->B
```
````

The server does not draw it. It emits the fence text escaped inside a `<div class="mermaid">`, and
the browser fetches [mermaid](https://mermaid.js.org/) from `cdn.jsdelivr.net` and replaces that
container with SVG. Three things follow from drawing it in the browser:

- A browser with no route to the CDN shows the diagram source as plain text, and so does a diagram
  mermaid cannot parse. The fallback is always the source you wrote, never a blank space.
- Each fence is its own diagram. Two adjacent `mermaid` fences draw two diagrams, because one fence
  is one block and one block is one container.
- Diagrams are drawn on a presentation deck too, covered under
  [Presentation support](#presentation-support).

Comments thread. Posting against a block that already carries a comment appends to that block's
thread instead of starting a second one. Each comment can be resolved and unresolved, and
`POST /comment/{id}/resolve` and `.../unresolve` are the routes behind those controls.

A resolved comment is hidden from the page: its card and its highlight go. The **Show resolved (N)**
button in the header brings all N of them back, and the browser remembers the choice. A page with
nothing resolved has no such button. Resolving a comment hides that comment only: an open reply to it
stays. The API, `comments_cli.py` and `list_comments.py` still list resolved comments.

The interesting part is where a comment goes when the document changes. Each comment records what it
is about as a character range: `range_start` and `range_end` count characters in the text of the
version it was written on, `base_version`. The range is the selected words, or the whole block when
nothing was selected or the selection cannot be told from a copy of it. It can run across blocks. It
is written once and never moved. On every read, `carry.py` compares that version with the file as it is on disk now, word by
word. The first rule that answers wins:

1. The comment's block is still there, unchanged. The comment is on it, wherever it has moved to. When
   there are copies of the block, it is the copy with the longest run of the same blocks before it. No
   other copy in the old version may fit that one as well, or the comment's own copy may be gone.
2. Words of the range are still there. At least 4 of them have to sit together, or the whole range has
   to be inside an unchanged run of 4 words. The comment is on the block that holds the most of them.
   It is **edited** unless the whole range is there in one piece.
3. A search finds the block. It looks for the same text, then for the one block that contains a
   `quote` of at least 4 words, then for the block most similar to `anchor_text`, the source of the
   block as it was. That block must share at least 0.6 of its words, by difflib's ratio, and lead the
   second-best by 0.2. A text under 4 words must match every word. Unless the text is the same, the
   comment is **edited**. A block with the same text of 4 words or more does not count, because rule 1
   could not tell it from another copy.
4. The text is gone. The comment is on **deleted text**, and its card is drawn on the block that the
   text used to follow.
5. The file is empty or gone. The comment is **detached**.

A range across blocks is placed one block at a time, by the same rules. The comment is on the first of
those blocks that is left, and every one of them is highlighted. It is **edited** when a part is
edited or gone, and on **deleted text** only when every part is. A part without words, such as a
separator, does not count.

Case counts as an edit in rule 2. Markup, punctuation and line breaks do not. A Chinese or Japanese
character counts as half a word.

The card of an edited comment has an "edited" badge and shows the original text.

The page highlights the selected words, the right copy of them when there are several. Of an edited
comment it highlights every piece that is left, on whichever block each piece is now. A short vertical
bar shows the place of deleted text, and of selected words that are gone from a block that is not.
That second bar needs 4 unchanged words in the block before it, or nothing is drawn.
When it cannot be told which copy of the words was selected, the first is highlighted. A comment with
no selection highlights all the text of its block. A block with no text, such as an image, a diagram
or a separator, gets an outline instead. A reply with no selection has the highlight of the comment
it answers.

The card of a comment on deleted text shows the original text and the last words before it that are
still there. Its line is the one those words end on, or line 1 when none are left. A new comment made
on that block does not answer it, because it is about the text that is there now.

A detached comment has no `line_start` and no `line_end`. It is listed in a section above the document
with the text it was written about, and can be answered and resolved there. A reply with no
selection takes its parent's anchor, and so does any reply to a comment that is detached or on deleted
text. No comment is ever put on whatever text is at
its old line.

A comment without a range has only the search in rule 3, and is detached when that finds nothing.
Rows written before the range columns existed are like this until `backfill_ranges.py` fills them in.

A reply written on the same text as its parent is placed where its parent is, so an edit does not
take a thread apart. A reply with its own quote of 4 or more words is looked for by that quote.

A comment posted on a line in no block, such as a blank line between two blocks, has no `block_id`.
Neither do rows older than the column. Such a comment keeps its stored line and is never detached. It
is shown on the nearest block above its line, or on the first block when there is none.

The web view, `GET /api/comments` and `list_comments.py` place comments through the same code.
Placement is worked out on each read and never written back.

The versions are kept in the `snapshots` table of the comment database. Opening a document saves the
text that is shown, and its `version` goes back with the comment, so a comment is on the text its
author was reading even when the file has been edited since. A version that no comment uses is deleted
14 days after it was last opened.

Comments written before the `anchor_text` column existed have none until it is filled in from the
current file or from the file's git history:

```bash
python backfill_anchor_text.py path/to/docs --db comments.db --dry-run   # report only
python backfill_anchor_text.py path/to/docs --db comments.db
```

It copies the database to `comments.db.bak-anchor-text-<time>` before writing, and exits 1 when some
comment's text was found nowhere.

`backfill_ranges.py` takes the same arguments. It fills in `base_version` and the range on comments
written before those columns existed. The base is the newest git revision, at or before the time of the
comment, that holds the commented block. When there is none, it is the first later revision that does,
then the current file. Its backup is `comments.db.bak-ranges-<time>`.

A comment is looked up by its **path**, which is what carries it across an edit. Renaming a file
orphans its comments; there is no rename handling. `file_id` is a separate value, recorded on each
comment and used to find legacy rows that predate the path column. It is a git blob object id when
the file is tracked and a path plus content SHA-256 otherwise, and note that `file_id.py` asks git
about tracking from the server process's working directory rather than the file's own repository.
Serve a repository you are not running inside and every file takes the content-hash branch.

## API access

The JSON API is the headless surface. It speaks the same data the web view does, and it needs no
JavaScript.

| Route | Body | Purpose |
| --- | --- | --- |
| `GET /api/comments?path=<rel>` | — | Comments for a file, placed against the current text and sorted by line, detached ones last. |
| `POST /api/comments` | JSON | Create a comment or reply. Returns the created comment with `201`. `422` if `parent_id` names no comment, or one on another file or block, and if the lines are missing on anything but a reply with no `quote`, or to a comment whose text is gone. |
| `GET /api/source?path=<rel>` | — | Raw source, TOC, file id, version and comments for a file, without rendered blocks. |
| `GET /api/blame?path=<rel>` | — | Per-line git blame for a tracked file. `404` when untracked, `502` when git does not answer. |
| `POST /api/render` | JSON | Parse `{"source": "..."}` and return each block's `start_line` and `end_line`. |
| `GET /api/parity-fixture` | — | The canonical fixture and expected block ranges, used to check the client renderer against the server one. |
| `POST /comment/{id}/resolve` | form | Resolve a comment. Answers `303`, or JSON on request. |
| `POST /comment/{id}/unresolve` | form | Unresolve a comment. Answers `303`, or JSON on request. |
| `POST /comment` | form | The browser's create route. Answers `303`, or JSON on request; prefer `POST /api/comments`. |

The last three are form-encoded because the browser posts them, and they redirect. A request with
`Accept: application/json` gets what `GET /api/source` answers for the file instead. The page asks
for that, so a change does not reload it. Send one a JSON body and it answers `422`, so post a form:

```bash
# Correct. Answers 303.
curl -X POST http://127.0.0.1:28080/comment/7/resolve \
  --data-urlencode 'path=notes/design.md'

# Wrong. Answers 422: the `path` form field is missing.
curl -X POST http://127.0.0.1:28080/comment/7/resolve \
  -H 'Content-Type: application/json' -d '{"path": "notes/design.md"}'
```

Reading comments:

```bash
curl 'http://127.0.0.1:28080/api/comments?path=notes/design.md'
```

Each entry carries `id`, `file_id`, `file_path`, `line_start`, `line_end`, `author`, `body`,
`parent_id`, `resolved`, `created_at`, `updated_at`, `edited`, `deleted`, `deleted_after`, `detached`,
`range_text`, `marks`, and the anchoring fields
`block_id`, `block_offset`, `block_context`, `anchor_commit`, `anchor_text`, `quote`, `base_version`,
`range_start` and `range_end`. The line
numbers are where the comment sits in the file as it is on disk now, not where it was written. They
are `null` when `detached` is true. `range_text` is the text the comment was written about, and `null`
when that was not recorded. When `deleted` is true the text is gone, and the line is where it used to
be, after the words in `deleted_after`. `marks` is what the page highlights: each has a `text`, which
`copy` of it to take, counting from 0, and the `line` its block starts on. One with `gap` set
highlights nothing, and shows where deleted text used to follow. See [Render and review](#render-and-review).

Posting a comment:

```bash
curl -X POST http://127.0.0.1:28080/api/comments \
  -H 'Content-Type: application/json' \
  -d '{"file_id": "<id>", "path": "notes/design.md",
       "line_start": 12, "line_end": 12,
       "author": "overlord", "body": "This claim needs a citation."}'
```

`file_id` comes from `GET /api/source`. Pass `parent_id` to reply to a specific comment; leave it
out and the server threads the new comment onto whatever its block already carries. A reply
with no `quote`, or to a comment that is `detached` or `deleted`, needs no `line_start` or `line_end`.

Pass `quote` to anchor the comment to a span inside its block rather than the whole block. The
web UI fills it from the selected text. A blank `quote` means the whole block. When the block shows
the quote more than once, `quote_occurrence` says which copy, counting from 0.

A comment can run across blocks: `line_start` to `line_end` then reach from the first block to the
last. Pass the words selected in those two blocks as `quote_first` and `quote_last`, and the range goes
from the one to the other. Without them it is the blocks from edge to edge.

Pass the `version` from `GET /api/source` as well, and the lines and the quote are read in that
version. Without it they are read in the file on disk.

`comments_cli.py` wraps the two comment routes so a script does not have to build the JSON itself:

```bash
python comments_cli.py --json list --path notes/design.md
python comments_cli.py post --path notes/design.md --file-id <id> \
    --line-start 12 --line-end 12 --body "This claim needs a citation."
```

`--json` and `--base-url` sit on the top-level parser, so they go **before** the subcommand.
`comments_cli.py list --path x --json` is rejected as an unrecognised argument.

It talks to the HTTP API rather than the database, defaults to `http://127.0.0.1:28080`, and signs
posts as `overlord` unless `--author` says otherwise.

There is no authentication: every route is open to anything that can reach the port.

## Presentation support

A markdown file can be presented as a slide deck. The syntax is a subset of
[Marp](https://marp.app/), and the deck is a grouping of the same blocks review mode renders, so a
block that reaches the slide keeps its anchor across a mode flip. Front matter, the `---` breaks
and the layout directives below do not reach it, so they have no anchor to keep across the flip.
Each of them still carries one in review mode.

Presentation mode is read-only. The comment UI is unmounted while a deck is on screen.

A slide draws its own mermaid diagrams. The deck inherits the un-rendered `<div class="mermaid">`
along with the block, so entering presentation mode runs a render pass over the deck. The review
view keeps the diagrams it already drew, because the two passes are scoped to their own DOM.

### Turning it on

The document must declare itself a deck in front matter, in a `---` block that opens on line 1:

```markdown
---
marp: true
theme: gaia
paginate: true
---

# First slide
```

Without `marp: true` the **Present** button stays hidden, because two `---` rules in ordinary prose
are not a deck. The declaration is necessary but not sufficient, and three things gate the button:

- The front matter must declare `marp: true`.
- The document must yield at least one non-empty slide. Front matter that swallows the whole file
  leaves nothing to present.
- The in-browser Pyodide renderer must have finished warming. Presentation mode is built entirely on
  the client, so a browser that cannot load the Pyodide runtime gets no Present button on a
  perfectly valid deck. If the button never appears on a document you are sure is a deck, check the
  renderer status indicator in the header before hunting for a syntax error.

Front-matter directives:

| Directive | Values | Effect |
| --- | --- | --- |
| `marp` | `true` | Required. Offers the document for presentation. Case-insensitive. |
| `theme` | `default`, `gaia`, `uncover`, `swiss-modern`, `paper-ink`, `dark-botanical`, `vintage-editorial` | Deck styling. Case-**sensitive**, and an unrecognised name falls back to `default` silently, so `Gaia` gives you `default`. |
| `paginate` | `true` | Shows a slide number on each slide. Case-insensitive. |
| `title` | any text | Names the deck in the top bar of every slide. Without it, the first `#` heading does. |
| `header` | any text | Marp's header. Replaces the title in the top bar; `header: ''` leaves the bar empty. |
| `footer` | any text | Marp's footer. Text on the line along the bottom edge of every slide. |
| `chrome` | `false` | Turns off the top bar and the footer line. On by default. Also accepts `off` or `no`. |

### Slide breaks

A slide is the run of blocks between two `---` breaks:

```markdown
---
marp: true
---

# Title slide

Some opening text.

---

## Second slide

- a point
- another point
```

A break is a thematic-break line whose only non-whitespace character is a dash, so `---`, `----` and
longer all cut a slide, as does one with trailing spaces or up to three leading ones. Nothing else
does:

- `***` and `___` are thematic breaks in markdown too, but they stay visible as rules on the slide.
- `- - -` is a thematic break as well, and the spaces disqualify it. It also stays visible.
- A `---` indented four spaces or a tab is an indented code block, not a thematic break, so it is
  content. The same goes for one inside a fence or a list item.
- A `---` directly under a line of text is a setext heading underline.

Prefer plain `---`, which is what Marp itself documents.

Adjacent breaks do not produce a blank slide.

### Per-slide layouts

A layout is chosen with an HTML comment carrying a `class` directive, in either of Marp's two
spellings:

- `<!-- _class: title -->` is a spot directive. It applies to the slide it sits on and no other.
- `<!-- class: title -->` is global. It applies from that slide onward until another `class:`
  replaces it.

```markdown
---
marp: true
---

<!-- _class: title -->

# The Title

An opening line.

---

<!-- _class: quote -->

> Only the slide carrying the directive is styled as a quote.

---

## Back to the default layout
```

Available layouts:

- `default`, `title`, `centered` and `quote`.
- `section` is a divider: one large heading under a heavy rule.
- `big-number` shows its heading as a large figure, with the text below as its caption.
- `agenda` lays the slide's list out as a numbered two-column grid.
- `two-column` puts a leading heading across the top and splits the rest into two columns.

An unrecognised name falls back to `default`.

A `two-column` slide breaks its columns at a `<!-- column -->` comment, which is dropped from the
slide. Marp has no column syntax, and it starts a new slide at any ruler, `***` included, so the
break is a comment that Marp itself does not display. Only the first break counts. Without one, the
rows split in half and the left column takes the odd row. Elsewhere `<!-- column -->` is an ordinary
comment. Keep a blank line between it and the `_class` directive: run together they form one block,
which is then read as neither.

```markdown
<!-- _class: two-column -->

## Before and after

- slow
- manual

<!-- column -->

- fast
- automatic
```

A comment block is treated as a directive only when it is entirely HTML comment, every line inside
those comments reads `key: value`, and at least one key is `class` or `_class`. An ordinary
`<!-- TODO: later -->` is left alone and stays a commentable block. A directive shown as an example
inside indented or fenced code is content, not a directive.

"Entirely" covers a run of comments, not just one. Markdown continues a paragraph lazily, so two
directives on consecutive lines with no blank line between them are a single block, which is how a
Marp deck usually writes them:

```markdown
<!-- _class: quote -->
<!-- paginate: true -->
```

Their lines are pooled, so a later comment in the run can carry the layout. Pooling is also why one
line of prose anywhere in the run disqualifies the whole block, the same all-or-nothing rule a
multi-line comment already had.

Neither kind *shows*. A block that is wholly HTML comment renders to nothing, in review mode as much
as on a slide, because rendering to nothing is what an author writes a comment for. Prose is the
exception, and it takes the whole block with it: `<!-- a --> middle <!-- b -->` is not wholly
comment, so it stays on the slide displayed escaped. A comment sitting mid-sentence stays escaped
too -- finding it would mean re-parsing rendered markup for a `<!--` that a code span may own.

What survives differs by kind. An ordinary comment keeps its row in both modes and loses only its
*text*, so expect an empty row rather than a missing one, and the row still carries a comment anchor
you can write against. A directive block is metadata and loses more than its text: the slide drops
the block outright, exactly as it drops front matter, so its anchor exists in review mode only.

### Presenting

The **Present** button opens the deck full screen where the browser allows it, and falls back to a
fixed overlay otherwise. The on-screen bar carries previous, next and exit controls, and the
keyboard resolves through the same dispatcher:

- Next slide: `→`, `↓`, `PageDown`, `Space`
- Previous slide: `←`, `↑`, `PageUp`
- Exit to review: `Esc`

### Checking a deck fits

`fit_check.py` lists the slides that overflow the 1920x1080 stage, for checking a deck before it is
sent. It opens the deck on a running server in headless Chromium, presses Present, and reads the
answer from `deck_dom.js` `checkFit()`, so the measurement is the browser's own layout.

```bash
python3 fit_check.py drafts/presentation-12-talk.md          # text report
python3 fit_check.py --json --base http://127.0.0.1:28080 deck.md
```

It exits 0 when every slide fits, 1 when one overflows, and 2 when nothing could be measured. It
needs `chromium` on PATH and the network, because the page boots Pyodide and mermaid from their
CDNs.

## Architecture

- **Server:** FastAPI, server-rendered HTML (Jinja2), minimal vanilla JS
- **Storage:** SQLite (`comments.db`) for block-anchored comments
- **Comment identity:** file path, with `file_id` (git blob id, else path+content SHA-256) kept for
  legacy rows
- **Comment anchoring:** `block_id`, then the quote, then the most similar text, as described
  under [Render and review](#render-and-review)
- **Rendering:** markdown source parsed by markdown-it-py into blocks, rendered to HTML with
  per-block anchors and a TOC
- **Client renderer:** the browser re-renders blocks through a Pyodide-hosted copy of the same
  Python renderer, so a file can be swapped without a page load. `view_specs.py` holds the row, TOC,
  header and slide specs both paths share, and `/api/parity-fixture` is how the two are held to the
  same output. Presentation mode lives only on this path, which is why the deck needs a warm
  runtime
- **Responsive:** desktop = Comments pane beside the text; mobile = the pane above the text, and
  inline expandable panels

The `id="L{start_line}"` anchor is what comments attach to. It must not change; see the 2026-07-22
comment-loss incident.

## Project Structure

```
doc-review/
├── server.py          # FastAPI app + CLI entrypoint
├── fit_check.py       # Headless-Chromium deck fit check (DR-13)
├── db.py              # SQLite data layer (comments CRUD)
├── file_id.py         # File identity derivation (git blob / content hash)
├── char_range.py      # A comment's character range, and the same words on the page
├── carry.py           # Where that range is in a later version of the document
├── renderer.py        # Markdown → per-block HTML renderer (markdown-it-py)
├── view_specs.py      # Row/TOC/header/slide render specs — shared by the Jinja
│                      # render and the in-browser Pyodide soft swap
├── comments_cli.py    # Thin CLI over the JSON comment API
├── list_comments.py   # Comment listing straight from the DB: no running server,
│                      # but it needs the server's dependencies installed
├── backfill_anchor_text.py # Fill anchor_text on comments that predate it
├── backfill_ranges.py # Fill base_version and the range on comments that predate them
├── parity_fixture.py  # Canonical fixture for server/client render parity
├── pyproject.toml     # Package + dev-dependency declaration
├── METADATA.toml      # Monorepo project metadata (copybara-sync action)
├── .gitignore         # Build artifacts and the local comments DB
├── templates/
│   ├── base.html
│   ├── index.html     # File browser
│   ├── view.html      # File viewer with comment UI
│   └── spike_preview.html  # Pyodide parity preview page
├── static/
│   ├── style.css      # Responsive CSS
│   ├── app.js         # Comment interaction + presentation mode
│   ├── nav_logic.js   # Navigation, key mapping and fullscreen decisions,
│   │                  # kept pure so they can be tested without a browser
│   ├── contents_pane.js # Hides the Contents pane and remembers it
│   ├── comment_button.js # The Comment button at the end of a selection
│   ├── comment_card.js # Markup of a comment and of the detached section
│   ├── comment_pane.js # The list of comments in the Comments pane
│   ├── comment_send.js # Posts the comment forms without a page load
│   ├── resolved_switch.js # Hides resolved comments and remembers it
│   ├── mermaid_init.js # Mermaid container walk, shared by review, deck and the published page
│   └── quote_mark.js  # Selection-anchored comments: match and highlight text
├── test_db.py         # Data layer tests
├── test_carry.py      # Range-carrying tests
├── test_deleted_browser.py # Answering a comment on deleted text (Chromium)
├── test_marks_browser.py # Highlights and the place of deleted text (Chromium)
├── test_file_id.py    # File ID derivation tests
├── test_renderer.py   # Renderer tests
├── test_presentation.py # Marp presentation mode + anchor-parity tests
├── test_view_specs.py # Render-spec builder tests
├── test_comments_cli.py # CLI tests
├── test_list_comments.py # Offline listing tests
├── test_backfill_anchor_text.py # Backfill tests
├── test_backfill_ranges.py # Range backfill tests
├── test_parity.py     # Server/client render parity
├── test_server.py     # Route-level tests
├── test_spa_nav.js    # Soft-navigation tests (node)
├── test_tree_collapse.js # File-tree collapse tests (node)
├── test_mermaid_init.js # Mermaid rendering tests (node)
├── test_quote_mark.js # Selection-anchor tests (node)
├── test_comment_button_browser.py # Commenting with a mouse and a finger (Chromium)
├── test_comment_card.js # Comment and detached-section markup tests (node)
├── test_comment_pane.js # The list in the Comments pane (node)
├── test_pane_browser.py # The pane and the highlights, each leading to the other (Chromium)
├── test_send_browser.py # Add, reply and resolve in place (Chromium)
├── test_resolved_switch.js # Which comments show, and the switch (node)
├── test_resolved_browser.py # The same in a real page (needs Chromium)
├── test_contents_pane.js # Contents pane hide and show tests (node)
└── README.md          # This file
```

## Assumptions

- **Markdown-only in v1.** Org-mode rendering deferred to a follow-up.
- **File/directory selection** via CLI argument to `server.py`.
- **No auth** in first cut — single-user / trusted-network deployment.
