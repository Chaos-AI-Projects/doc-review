"""Turning a block and a selection into a character range (DR-31)."""

import pytest

from char_range import (
    _in_order,
    blocks_range,
    comment_range,
    is_on_page,
    only_copy_on_page,
    page_text,
    place_on_page,
    range_on_page,
)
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


# -- the way back: from the source to the page (DR-34) --


def _shown(source, text, copy=0, path=None):
    """What the page highlights for the *copy*-th *text* of *source*'s first block."""
    block = render_markdown_blocks(source, path)[0]
    start = -1
    for _ in range(copy + 1):
        start = block["raw"].index(text, start + 1)
    mark = range_on_page(block, start, start + len(text))
    return mark and (mark["text"], mark["copy"])


@pytest.mark.parametrize("source, text, expected", [
    ("one two three\n", "two", ("two", 0)),
    ("one two three\n", "one two three", ("one two three", 0)),
    # Markup in the source is not on the page.
    ("a **b** _c_ d\n", "b** _c", ("b c", 0)),
    ("- item one\n- item two\n", "one\n- item", ("one\nitem", 0)),
    ("AT&T &lt; x\n", "T &lt; x", ("T < x", 0)),
    # A range can begin and end inside a word.
    ("one two three\n", "e two thr", ("e two thr", 0)),
    # Every Chinese character is a word, so markup may split a clause.
    ("你**好**世界\n", "好**世", ("好世", 0)),
    ("un*able* or unable\n", "able* or", ("able or", 0)),
    # An image's text is not on the page.
    ("![cat](a.png) or dog\n", "cat](a.png) or", ("or", 0)),
    ("or dog ![cat](a.png)\n", "dog ![cat", ("dog", 0)),
    # A link's address is not on the page, even where its words are.
    ("[docs](docs/readme.md) docs\n", "docs", ("docs", 0)),
    ("see [a](foo.md) now\n", "foo", None),
    ("a --- b\n", "---", None),
    ("a-- b\n", "--", None),
    ("a --b\n", "--", None),
])
def test_a_range_is_found_on_the_page(source, text, expected):
    assert _shown(source, text) == expected


def test_the_copy_on_the_page_is_the_one_in_the_source():
    assert _shown("the cat the dog the end\n", "the", 1) == ("the", 1)
    assert _shown("the cat the dog the end\n", "the", 2) == ("the", 2)
    # The address holds the second "docs" of the source, and the page has two.
    assert _shown("[docs](docs/readme.md) docs\n", "docs", 2) == ("docs", 1)
    # Copies that overlap are counted too, and so is one inside a word.
    assert _shown("a a a\n", "a a", 1) == ("a a", 1)
    assert _shown("other the\n", "the", 1) == ("the", 1)
    assert _shown("aa a\n", "a", 2) == ("a", 2)
    # A line break and a space are the same thing.
    assert _shown("a b\nx a\nb\n", "a\nb") == ("a\nb", 1)


@pytest.mark.parametrize("source, text, copy, expected", [
    # The number of an item is not text on the page, and the item can say it.
    ("1. Phase 1\n2. Phase 2\n3. Phase 3\n", "Phase 1", 0, ("Phase 1", 0)),
    ("1. Phase 1\n2. Phase 2\n3. Phase 3\n", "Phase", 0, ("Phase", 0)),
    ("1. Phase 1\n2. Phase 2\n3. Phase 3\n", "Phase", 2, ("Phase", 2)),
    ("1. Python 3.1\n2. Python 3.2\n", "Python 3.1", 0, ("Python 3.1", 0)),
    ("1. 1 apple\n", "1 apple", 0, ("1 apple", 0)),
    ("1. Python 2\n2. Python 3\n", "Python 2", 0, ("Python 2", 0)),
    ("- a 1\n  1) b 2\n  2) c\n", "b 2", 0, ("b 2", 0)),
    ("> 1. a 2\n> 2. b\n", "a 2", 0, ("a 2", 0)),
    # Not a marker, so it is on the page.
    ("in\n2026. Then 3.5 more\n", "in\n2026", 0, ("in\n2026", 0)),
    # Neither is the name of an entity, an image's text or a fence's language.
    ("# c &lt;c c\n", "c", 1, ("c", 1)),
    ("lt &lt; and lt\n", "lt", 0, ("lt", 0)),
    ("caf&eacute; one caf&eacute; one\n", "one", 0, ("one", 0)),
    ("`&lt;` or ``a ` &gt;`` [docs](docs.md) x\n", "docs", 0, ("docs", 0)),
    ("`![alt](url)` or [docs](docs.md) x\n", "docs", 0, ("docs", 0)),
    ("`![alt](url)` or [docs](docs.md) x\n", "alt](url", 0, ("alt](url", 0)),
    # An address can hold brackets of its own.
    ("a red [car](b.org/car_(red)) c\n", "car", 0, ("car", 0)),
    ("a car ![car](car_(red).png) c\n", "car", 0, ("car", 0)),
    # One word on the page and two in the source: the words around it still pair up.
    ("[x](two.md) caf&eacute;s one two\n", "one two", 0, ("one two", 0)),
    ("cat ![cat](a.png) dog\n", "cat", 0, ("cat", 0)),
    ("```sh\nsh run\n```\n", "sh run", 0, ("sh run", 0)),
    # In code they are text.
    ("```\nlt &lt; lt\n```\n", "&lt; lt", 0, ("lt; lt", 0)),
    ("`[a](b)` b &lt; x\n", "b)` b", 0, ("b) b", 0)),
])
def test_what_only_the_source_has_is_not_taken_for_the_page(source, text, copy, expected):
    assert _shown(source, text, copy) == expected


def test_a_selection_runs_past_an_address_with_brackets():
    source = "a [car](b.org/car_(red)) c\n"
    [block] = render_markdown_blocks(source)
    start, end = comment_range(source, block, "car c", 0)
    assert source[start:end] == "car](b.org/car_(red)) c"


def test_a_call_in_code_is_not_an_address():
    source = "```js\nconst event = 1;\nrun[name](event, str(ctx));\n```\n"
    [block] = render_markdown_blocks(source)
    start, end = comment_range(source, block, "event", 1)
    assert (start, end) == (source.rindex("event"), source.rindex("event") + 5)


def test_a_text_is_on_the_page_whatever_its_spaces():
    [block] = render_markdown_blocks("a => **b** a\nc\n")
    assert [is_on_page(block, t) for t in ("=>", " a \n c ", "b", "a b")] == [
        True, True, True, False]


@pytest.mark.parametrize("raw, source, text, expected", [
    ("x his y", "none other his **y**\n", "his", ("his", 0)),
    ("x one y", "none and one\n", "one", ("one", 1)),     # the first is in "none"
    ("x one y", "none and two\n", "one", None),
    ("x one y", "one and one\n", "one", None),
    ("one one y", "one and two\n", "one", None),          # which of the two was it?
    ("x one b y", "a **one** b c\n", "one b", ("one b", 0)),
    ("\u8bf4\u4f60\u597d", "\u4f60\u597d\u4e16\u754c\n", "\u4f60\u597d", ("\u4f60\u597d", 0)),
])
def test_the_only_copy_is_counted_by_whole_words(raw, source, text, expected):
    [block] = render_markdown_blocks(source)
    found = only_copy_on_page(block, raw, text)
    assert (found and (found["text"], found["copy"])) == expected


def test_a_place_is_named_by_the_words_before_it():
    [block] = render_markdown_blocks("a b c d e f g h i **j**. k\n")
    at = block["raw"].index("**. k")
    assert place_on_page(block, at) == {"text": "c d e f g h i j.", "copy": 0}
    assert place_on_page(block, 1) == {"text": "a", "copy": 0}
    [block] = render_markdown_blocks("![cat](a.png)\n")
    assert place_on_page(block, 5) is None


def test_the_place_before_a_word_does_not_have_that_word():
    [block] = render_markdown_blocks("a b c\n")
    assert place_on_page(block, block["raw"].index("c")) == {"text": "a b", "copy": 0}


def test_words_that_touch_the_range_are_not_in_it():
    source = "\u4f60\u597d\u4e16\n"
    assert _shown(source, "\u597d") == ("\u597d", 0)


def test_words_pair_up_from_the_end():
    assert _in_order(["a", "b", "c", "a"], ["a", "c"]) == [(0, 0), (2, 1)]
    assert _in_order(["a"], ["b"]) is None
    assert _in_order(["a"], ["a", "a"]) is None


def test_a_word_that_is_everywhere_in_a_long_block_is_paired():
    """The page spells one word another way, so the words are compared as a diff."""
    assert _shown("caf&eacute;s " + "a b " * 150 + "\n", "b", 149) == ("b", 149)


def test_a_table_record_on_the_page():
    block = render_markdown_blocks("name,qty\nbolt,4\n", "p.csv")[1]
    mark = range_on_page(block, 5, 6)
    assert (mark["text"], mark["copy"]) == ("4", 0)


def test_the_text_of_the_page():
    [block] = render_markdown_blocks("a **b** &lt; [c](d.md)\n")
    assert page_text(block).strip() == "a b < c"


ACROSS = "Say the cat and the **dog**.\n\n![the dog](d.png)\n\nThe end of the end.\n"


@pytest.mark.parametrize("first, last, expected", [
    # Nothing to go by, so it is the blocks from edge to edge.
    (None, None, ACROSS.strip()),
    ("dog.", "The end", ACROSS[ACROSS.index("dog**"):ACROSS.index(" of the")]),
    # A selection that goes on starts at the last copy, and ends at the first.
    ("the dog.", "The", ACROSS[ACROSS.index("the **dog"):ACROSS.index(" end of")]),
    ("the", None, ACROSS[ACROSS.index("the **dog"):].strip()),
    (None, "end", ACROSS[:ACROSS.index(" of the")]),
    # An end that cannot be matched widens to its own block, and only that one.
    ("the fox", "The end", ACROSS[:ACROSS.index(" of the")]),
    ("dog.", "the fox", ACROSS[ACROSS.index("dog**"):].strip()),
    ("...", "?", ACROSS.strip()),
])
def test_a_selection_across_blocks_goes_from_end_to_end(first, last, expected):
    blocks = render_markdown_blocks(ACROSS, None)
    start, end = blocks_range(ACROSS, blocks[0], blocks[-1], first, last)
    assert ACROSS[start:end] == expected
