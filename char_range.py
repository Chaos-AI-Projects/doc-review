"""The character range a new comment is about (DR-30).

A range is a start and an end in the text of one version of a document, in
Python characters.  The browser never computes one: JavaScript counts UTF-16
units, and it sees the rendered page rather than the source.
"""

import html
import re

# The end of a markdown link.  Its address is not on the page, so words in it
# are neither a selection nor something a selection stops at.
_LINK_END = r"\]\([^()]*\)"
_LINK_END_RE = re.compile(_LINK_END)

# What may sit between two words of a selection.  The lookahead leaves one way
# to read a link's end, so a long run of them cannot backtrack.
_BETWEEN = rf"(?:{_LINK_END}|(?!\]\()[\W_])+"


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
    source: str, start: int, end: int, page_text: str,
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
    shown = len(pattern.findall(page_text))
    if len(hits) == 1 and shown <= 1:
        return hits[0]
    if len(hits) == shown and occurrence is not None and 0 <= occurrence < shown:
        return hits[occurrence]
    return None


def comment_range(
    source: str, block: dict, quote: str | None = None, occurrence: int | None = None
) -> tuple[int, int]:
    """The range of a comment on *block* of *source*.

    It is the selected words, or the whole block when nothing was selected or
    the selection cannot be placed.
    """
    start = sum(
        len(line) + 1 for line in source.split("\n")[: block["start_line"] - 1]
    )
    end = start + len(block["raw"])
    if quote:
        page_text = html.unescape(re.sub(r"<[^>]*>", "", block["html"]))
        found = _quote_range(source, start, end, page_text, quote, occurrence)
        if found:
            return found
    return start, end
