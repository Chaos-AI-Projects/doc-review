"""Where a range of one version of a document is in a later one (DR-33).

One diff goes from the version a comment was written on straight to the current
text, so the stored range never moves, and text that was deleted and put back
gets its comment back.
"""

import difflib
import functools
import re
from typing import NamedTuple

# A Chinese or Japanese character is a word of its own and weighs half a one:
# \w+ alone would make one word of a whole clause.
_CJK = "぀-ヿ㐀-鿿"
_WORD = re.compile(rf"[{_CJK}]|[^\W{_CJK}]+")
_IS_CJK = re.compile(f"[{_CJK}]")

# Matching text shorter than this is a coincidence: "the" survives any rewrite.
MIN_RUN = 4

# How many words name the place where text was deleted.
AFTER_WORDS = 8


class Carried(NamedTuple):
    """What is left of a range.  Positions are characters of the new text."""

    pieces: list[tuple[int, int]]
    # All of its words are there, in one piece.
    whole: bool
    # The last words before the range that are still there, None when none are.
    after: tuple[int, int] | None


class _Word(NamedTuple):
    text: str
    start: int
    end: int


def _weight(words: list[_Word]) -> float:
    return sum(0.5 if _IS_CJK.match(word.text) else 1 for word in words)


def _words_of(text: str) -> list[_Word]:
    return [_Word(m[0], *m.span()) for m in _WORD.finditer(text)]


def weight(text: str) -> float:
    """How many words *text* holds."""
    return _weight(_words_of(text))


@functools.lru_cache(maxsize=64)
def _runs(old: str, new: str) -> tuple[list[_Word], list[tuple[list, list]]]:
    """The words of *old*, and each run of them that is in *new* too, in order.

    A run is a pair, its words in *old* and the same words in *new*.  Runs under
    MIN_RUN are left out.  Comparing words means that markup, punctuation and
    line breaks are not edits.
    """
    before, after = _words_of(old), _words_of(new)
    matcher = difflib.SequenceMatcher(
        None, [w.text for w in before], [w.text for w in after], autojunk=False
    )
    runs = [
        (before[i:i + size], after[j:j + size])
        for i, j, size in matcher.get_matching_blocks()
    ]
    return before, [run for run in runs if _weight(run[0]) >= MIN_RUN]


def carry(old: str, new: str, start: int, end: int) -> Carried:
    """Carry ``old[start:end]`` to *new*.

    Words of the range survive when MIN_RUN of them sit together in a run, or
    when a run holds the whole range.
    """
    words, runs = _runs(old, new)
    total = sum(w.end > start and w.start < end for w in words)
    pieces, whole, after = [], False, None
    for olds, news in runs:
        inside = [
            (o, n) for o, n in zip(olds, news) if o.end > start and o.start < end
        ]
        complete = bool(inside) and len(inside) == total
        if complete or _weight([o for o, _ in inside]) >= MIN_RUN:
            pieces.append((inside[0][1].start, inside[-1][1].end))
            whole = complete
        earlier = [n for o, n in zip(olds, news) if o.end <= start]
        if earlier:
            after = (earlier[-AFTER_WORDS:][0].start, earlier[-1].end)
    return Carried(pieces, whole, after)
