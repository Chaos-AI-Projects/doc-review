"""Turning a block and a selection into a character range (DR-31)."""

import pytest

from char_range import comment_range
from renderer import render_markdown_blocks


def _range(source, line=1, quote=None, occurrence=None, path=None):
    """The text of the range for a comment on the block at *line*."""
    [block] = [
        b for b in render_markdown_blocks(source, path)
        if b["start_line"] <= line <= b["end_line"]
    ]
    start, end = comment_range(source, block, quote, occurrence)
    return start, source[start:end]


DOC = "# Title\n\nFirst line,\nand its **second** line.\n\nLast.\n"


@pytest.mark.parametrize("line, expected", [
    (1, (0, "# Title")),
    (4, (9, "First line,\nand its **second** line.")),
    (6, (47, "Last.")),
])
def test_no_selection_is_the_whole_block(line, expected):
    assert _range(DOC, line) == expected


def test_offsets_count_characters_not_utf16_units():
    assert _range("\U0001f600 hi\n\nthere\n", 3) == (6, "there")


@pytest.mark.parametrize("source, quote, expected", [
    ("one two three\n", "two", (4, "two")),
    # Markup sits between the words in the source, and not in the selection.
    ("and its **second** line\n", "its second line", (4, "its **second** line")),
    ("see _foo_ bar baz\n", "foo bar", (5, "foo_ bar")),
    ("the snake_case name\n", "snake_case", (4, "snake_case")),
    # A selection can begin and end inside a word.
    ("one two three\n", "e two thr", (2, "e two thr")),
    # A soft line break reads as a space.
    ("- item one\n- item two\n", "one item", (7, "one\n- item")),
    # Punctuation at either end of a selection is not part of the match.
    ("say (hello) now\n", "(hello)", (5, "hello")),
    ("你好，世界\n", "好，世", (1, "好，世")),
    # A link's address is markup: it can be crossed, and it is no occurrence.
    ("see [the page](x/page.md) for more\n", "page for", (9, "page](x/page.md) for")),
    ("see [foo](foo.md) now\n", "foo", (5, "foo")),
    ("[a](x.md)foo\n", "foo", (9, "foo")),
    ("a [b](c) and [b2](c) d\n", "and b2", (9, "and [b2")),
])
def test_a_selection_is_found_by_its_words(source, quote, expected):
    assert _range(source, 1, quote) == expected


@pytest.mark.parametrize("occurrence, start", [(0, 0), (1, 8), (2, 16)])
def test_the_occurrence_says_which_copy(occurrence, start):
    assert _range("the cat the dog the end\n", 1, "the", occurrence) == (start, "the")


def test_the_range_is_inside_the_block_and_not_in_a_neighbour():
    assert _range("the cat\n\nthe dog\n", 3, "the") == (9, "the")
    assert _range("dog cat\n\nthe dog\n", 3, "cat") == (9, "the dog")


@pytest.mark.parametrize("source, quote, occurrence", [
    ("the cat the dog\n", "the", None),       # which one?
    ("the cat the dog\n", "the", 2),          # there are two
    ("the cat the dog\n", "the", -1),
    ("the cat\n", "a dog", None),
    ("a --- b\n", "---", None),               # no words to look for
    # The page shows "unable" once whole and once across markup, so the only
    # copy in the source is not necessarily the one that was selected.
    ("un*able* or unable\n", "unable", 0),
    ("un*able* or unable\n", "unable", None),
    # An image's text is in the source and not on the page.
    ("![cat](a.png) cat cat\n", "cat", 0),
])
def test_an_unclear_selection_is_the_whole_block(source, quote, occurrence):
    assert _range(source, 1, quote, occurrence) == (0, source.rstrip("\n"))


def test_entities_are_read_as_the_page_shows_them():
    assert _range("lt &lt; and lt\n", 1, "lt", 1) == (0, "lt &lt; and lt")
    assert _range("AT&T and T\n", 1, "T", 1) == (3, "T")


def test_a_table_record():
    assert _range("name,qty\nbolt,4\n", 2, "4", path="p.csv") == (14, "4")


def test_many_link_ends_do_not_backtrack():
    source = "a " + "](.)" * 5000 + " c\n"
    assert _range(source, 1, "a b")[0] == 0
