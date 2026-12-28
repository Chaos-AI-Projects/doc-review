"""A character range of a document's source, and the same words on its page (DR-30).

A range is a start and an end in the text of one version of a document, in
Python characters.  The browser never computes one: JavaScript counts UTF-16
units, and it sees the rendered page rather than the source.  So both ways are
here: from a selection to its range, and from a range to what to highlight.
"""

import difflib
import functools
import html
import re

# A Chinese or Japanese character is a word of its own: \w+ alone would make one
# word of a whole clause.
CJK = "぀-ヿ㐀-鿿"

# The end of a markdown link.  Its address is not on the page, so words in it
# are neither a selection nor something a selection stops at.  It can hold a pair
# of brackets, as in ``wiki/Mercury_(planet)``, and then it has no spaces: with
# them it is a call in code, as in ``run[name](event, str(ctx))``.
_LINK_END = r"\]\((?:[^()]*|[^()\s]*\([^()\s]*\)[^()\s]*)\)"
_LINK_END_RE = re.compile(_LINK_END)

# What a source has that the page does not show as it is.  A code span comes first,
# because nothing in it is markup: the page shows all of it.
_HIDDEN = re.compile(
    r"(?P<code>(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`))"
    r"|(?P<entity>&(?:#\w+|\w+);)"
    r"|^[ \t>*+-]*\d+[.)](?=\s)"  # the number of a list's item
    rf"|!\[[^\[\]]*{_LINK_END}"  # an image
    rf"|{_LINK_END}",
    re.MULTILINE | re.DOTALL,
)

# What may sit between two words of a selection.  The lookahead leaves one way
# to read a link's end, so a long run of them cannot backtrack.
_BETWEEN = rf"(?:{_LINK_END}|(?!\]\()[\W_])+"


# The words that a block's source and its page share.  An underscore is not part
# of one, because it can be emphasis.
_WORD = re.compile(rf"[{CJK}]|[^\W_{CJK}]+")


# How many words name a place on the page.
PLACE_WORDS = 8


def _page_texts(page: str) -> list[str]:
    """The text that the html *page* shows, cut at each tag.

    A diagram shows none: it is drawn from its text, and static/quote_mark.js
    neither selects nor highlights anything in it.
    """
    page = re.sub(r'(<div class="mermaid">).*?(?=</div>)', r"\1", page, flags=re.DOTALL)
    return [html.unescape(text) for text in re.split(r"<[^>]*>", page)]


def page_text(block: dict) -> str:
    """The text of *block* as the page shows it."""
    return "".join(_page_texts(block["html"]))


def _quote_pattern(quote: str) -> re.Pattern | None:
    """Finds the words of *quote* in order; None when it has none.

    An underscore is not part of a word here, because it can be emphasis.

    ``quoteOccurrence`` in static/quote_mark.js counts by the same rule, on the
    page's text.
    """
    words = re.findall(r"[^\W_]+", quote)
    return re.compile(_BETWEEN.join(words)) if words else None


def _hits_in_source(pattern: re.Pattern, source: str, start: int, end: int):
    addresses = [m.span() for m in _LINK_END_RE.finditer(source, start, end)]
    return [
        m.span()
        for m in pattern.finditer(source, start, end)
        if not any(a <= m.start() < b for a, b in addresses)
    ]


def _quote_range(
    source: str, start: int, end: int, page: str,
    quote: str, occurrence: int | None,
) -> tuple[int, int] | None:
    """Where in ``source[start:end]`` the selected words are, if that is certain.

    *occurrence* counts copies on the page.  It names a copy in the source only
    when both hold the same number of them: ``un*able*`` is a copy of "unable"
    that only the page has, and an image's text is only in the source.
    """
    pattern = _quote_pattern(quote)
    if pattern is None:
        return None
    hits = _hits_in_source(pattern, source, start, end)
    shown = len(pattern.findall(page))
    if len(hits) == 1 and shown <= 1:
        return hits[0]
    if len(hits) == shown and occurrence is not None and 0 <= occurrence < shown:
        return hits[occurrence]
    return None


def _span(source: str, block: dict) -> tuple[int, int]:
    """Where *block* is in *source*."""
    start = sum(
        len(line) + 1 for line in source.split("\n")[: block["start_line"] - 1]
    )
    return start, start + len(block["raw"])


def comment_range(
    source: str, block: dict, quote: str | None = None, occurrence: int | None = None
) -> tuple[int, int]:
    """The range of a comment on *block* of *source*.

    It is the selected words, or the whole block when nothing was selected or
    the selection cannot be placed.
    """
    start, end = _span(source, block)
    if quote:
        found = _quote_range(source, start, end, page_text(block), quote, occurrence)
        if found:
            return found
    return start, end


def blocks_range(
    source: str, first: dict, last: dict,
    quote_first: str | None = None, quote_last: str | None = None,
) -> tuple[int, int]:
    """The range of a comment that runs from the block *first* to the block *last*.

    The quotes are the words selected in those two blocks (DR-36).  The selection
    goes on after *quote_first*, so that is the last copy in its block, and
    *quote_last* is the first one in its own.  Without a quote, or with one that
    cannot be placed, that end is the edge of its block.  What is between the two
    is never matched: the page can show a diagram there, and not its source.
    """
    page = page_text(first)
    pattern = _quote_pattern(quote_first or "")
    copies = len(pattern.findall(page)) if pattern else 0
    return (
        comment_range(source, first, quote_first, copies - 1)[0],
        comment_range(source, last, quote_last, 0)[1],
    )


def _words_on_page(page: str) -> list[tuple[str, tuple[int, int]]]:
    """Each word that the html *page* shows, and its span in the text of the page.

    A tag ends a word: nothing else is between two cells of a table's record.
    """
    words, at = [], 0
    for text in _page_texts(page):
        words += [(m[0], (at + m.start(), at + m.end())) for m in _WORD.finditer(text)]
        at += len(text)
    return words


def _without_hidden(raw: str) -> str:
    """*raw* as the page shows it, with every character that is left at its place."""
    def shown(m):
        if m["code"]:
            return m["code"]
        return (html.unescape(m[0]) if m["entity"] else "").ljust(len(m[0]))

    return _HIDDEN.sub(shown, raw)


def _in_order(ours: list[str], theirs: list[str]) -> list[tuple[int, int]] | None:
    """Pairs each of *theirs* with one of *ours*, None when one is not there.

    From the end, because the language of a fence comes before its code.
    """
    pairs, i = [], len(ours)
    for j in reversed(range(len(theirs))):
        i -= 1
        while i >= 0 and ours[i] != theirs[j]:
            i -= 1
        if i < 0:
            return None
        pairs.append((i, j))
    return pairs[::-1]


@functools.lru_cache(maxsize=64)
def _shown_words(raw: str, page: str) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Each word of a block's source that its html shows: its span in either text."""
    theirs = _words_on_page(page)
    shown = [word for word, _ in theirs]
    visible = list(_WORD.finditer(_without_hidden(raw)))
    # In a block of code, what is hidden elsewhere is on the page.
    for ours in (visible, list(_WORD.finditer(raw))):
        pairs = _in_order([m[0] for m in ours], shown)
        if pairs is not None:
            return [(ours[i].span(), theirs[j][1]) for i, j in pairs]
    # The page has a word that the source spells another way.
    matcher = difflib.SequenceMatcher(
        None, [m[0] for m in visible], shown, autojunk=False
    )
    return [
        (visible[i + n].span(), theirs[j + n][1])
        for i, j, size in matcher.get_matching_blocks()
        for n in range(size)
    ]


def carry_over_spaces(old: str, new: str, start: int, end: int) -> tuple[int, int]:
    """Where ``old[start:end]`` is in *new*, which differs only in its whitespace."""
    def solid(text):
        return len("".join(text.split()))

    at = [i for i, char in enumerate(new) if not char.isspace()]
    return at[solid(old[:start])], at[solid(old[:end]) - 1] + 1


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _copies(text: str, page: str) -> list[int]:
    """Where *text* is in the flattened *page*; copies may overlap.

    The browser finds a copy by the same rule, ``quoteSegments`` in
    static/quote_mark.js: runs of whitespace are alike.
    """
    page, text = _flat(page), _flat(text.strip())
    found, at = [], page.find(text)
    while at >= 0:
        found.append(at)
        at = page.find(text, at + 1)
    return found


def is_on_page(block: dict, text: str) -> bool:
    """True when the page of *block* shows *text*."""
    return bool(_copies(text, page_text(block)))


def _named(page: str, start: int, end: int) -> dict:
    """``page[start:end]`` as its text, and which copy of that text it is.

    A text that is not there is not marked, so a page that differs from ours can
    lose a mark and cannot put it on other words.
    """
    text = page[start:end]
    return {"text": text, "copy": _copies(text, page).index(len(_flat(page[:start])))}


def range_on_page(block: dict, start: int, end: int) -> dict | None:
    """The ``text`` and ``copy`` that ``block["raw"][start:end]`` is on the page.

    It runs from the first word of the range that the page shows to the last.
    None when the page shows none of them.
    """
    shown = [
        pair for pair in _shown_words(block["raw"], block["html"])
        if pair[0][1] > start and pair[0][0] < end
    ]
    if not shown:
        return None
    (first, _), (page_start, _) = shown[0]
    (_, last), (_, page_end) = shown[-1]
    # The range can begin or end inside a word.
    return _named(
        page_text(block),
        page_start + max(0, start - first),
        page_end - max(0, last - end),
    )


def place_on_page(block: dict, at: int) -> dict | None:
    """The same for the last words before ``block["raw"][at]``, a place in it.

    It takes the punctuation after them too, so that a mark at their end is not
    put between a word and its full stop.
    """
    before = [
        page for raw, page in _shown_words(block["raw"], block["html"]) if raw[0] < at
    ][-PLACE_WORDS:]
    if not before:
        return None
    page = page_text(block)
    end = re.compile(r"[^\w\s]*").match(page, before[-1][1]).end()
    return _named(page, before[0][0], end)


def only_copy_on_page(block: dict, raw: str, text: str) -> dict | None:
    """The ``text`` and ``copy`` of *text*, part of the source *raw*, on *block*'s page.

    None unless it is there once, and was in *raw* once.  Whole words are
    compared, so "one" is not in "none".
    """
    def words(source):
        return [m[0] for m in _WORD.finditer(source)]

    def places(inside):
        return [
            i for i in range(len(inside)) if inside[i:i + len(wanted)] == wanted
        ]

    wanted = words(text)
    shown = _words_on_page(block["html"])
    found = places([word for word, _ in shown])
    if len(found) != 1 or len(places(words(raw))) != 1:
        return None
    first, last = shown[found[0]], shown[found[0] + len(wanted) - 1]
    return _named(page_text(block), first[1][0], last[1][1])
