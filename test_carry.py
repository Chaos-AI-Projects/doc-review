"""Tests for carrying a range from one version of a document to another (DR-33)."""

import pytest

from carry import carry, weight


def _carried(old, new, text):
    """``(pieces, whole, after)`` for the range of *text* in *old*, as text."""
    assert old.count(text) == 1, "the test names one range"
    start = old.index(text)
    got = carry(old, new, start, start + len(text))
    return (
        [new[s:e] for s, e in got.pieces], got.whole,
        got.after and new[slice(*got.after)],
    )


def test_text_that_only_moved_down_survives_whole():
    old = "one two three four five six"
    assert _carried(old, "a new start\n\n" + old, "three four") == (
        ["three four"], True, "one two",
    )


def test_markup_punctuation_and_line_breaks_are_not_edits():
    assert _carried("so one two three four.", "so **one**\ntwo, `three` four!",
                    "one two three four")[:2] == (["one**\ntwo, `three` four"], True)


def test_case_is_an_edit():
    assert _carried("w one two three four", "w One two three four",
                    "one two three four")[:2] == ([], False)
    assert _carried("w x y one two three four", "w x y One two three four",
                    "one two three four")[:2] == ([], False)


def test_words_put_inside_the_range_leave_two_pieces():
    assert _carried("a b c d e f g h", "a b c d NEW e f g h", "a b c d e f g h") == (
        ["a b c d", "e f g h"], False, None,
    )


def test_words_taken_out_of_the_range():
    """One piece, and not the whole range."""
    assert _carried("a b c d e f", "a b c d", "a b c d e f")[:2] == (["a b c d"], False)


def test_stray_common_words_do_not_survive():
    old = "the cat sat on the mat and a dog ran to the door"
    new = "for the record, nobody sat with a lawyer before the end of a trial"
    assert _carried(old, new, old) == ([], False, None)


@pytest.mark.parametrize("kept, pieces", [
    ("b c d e", ["b c d e"]), ("b c d", []),
])
def test_a_run_needs_four_words_of_a_long_range(kept, pieces):
    assert _carried("a b c d e f", f"x {kept} y", "a b c d e f")[0] == pieces


@pytest.mark.parametrize("new, pieces, whole", [
    ("x two three four five", ["two three"], True),   # in a run of four
    ("x two three four y", [], False),                # in a run of three
    ("one two x three four five six", [], False),     # only half of it is in a run
])
def test_a_short_range_survives_whole_or_not_at_all(new, pieces, whole):
    assert _carried("one two three four five six", new, "two three")[:2] == (pieces, whole)


def test_part_of_a_short_range_in_a_long_run_is_nothing():
    assert _carried("a b c d e f g", "c d e f g", "b c")[0] == []


def test_a_range_that_starts_inside_a_word_covers_the_word():
    assert _carried("we are unable to go on", "but we are unable to go on",
                    "able to")[0] == ["unable to"]


def test_only_words_of_the_range_count():
    """The words on each side touch the range and are not in it."""
    assert _carried("a b c d e f", "a b c d e f", "c d") == (["c d"], True, "a b")


def test_characters_that_touch_the_range_are_not_in_it():
    """Chinese words have no space between them, so a neighbour starts at its end."""
    text = "我们一直保留字符范围不变"
    assert _carried(text, text, "字符") == (["字符"], True, "我们一直保留")


def test_a_chinese_character_weighs_half_a_word():
    assert weight("评论会移动") == 2.5
    assert weight("the 评论 moved") == 3
    old = "开头。我们保留字符范围不变。结尾。"
    # Eight characters in a row are four words; seven are not.
    assert _carried(old, "新。我们保留字符范围。", "我们保留字符范围不变")[0] == ["我们保留字符范围"]
    assert _carried(old, "新。我们保留字符范。", "我们保留字符范围不变")[0] == []


def test_kana_is_split_like_chinese():
    assert weight("ひらカナ") == 2


# -- the deletion point --

def test_the_point_is_after_the_nearest_earlier_text_that_survived():
    old = "first words that stay here\n\ngone for good now\n\nlast words that stay here"
    new = "first words that stay here\n\nlast words that stay here"
    assert _carried(old, new, "gone for good now") == (
        [], False, "first words that stay here",
    )


def test_a_stray_word_is_not_a_point():
    old = "one two three four alpha the beta gone for good now"
    new = "one two three four, but the rest is new"
    assert _carried(old, new, "gone for good now")[2] == "one two three four"


def test_no_more_than_eight_words_are_quoted():
    old = "a b c d e f g h i j gone for good now"
    assert _carried(old, "a b c d e f g h i j", "gone for good now")[2] == "c d e f g h i j"


def test_with_nothing_before_it_there_is_no_text_to_name():
    assert _carried("gone for good now one two three four", "one two three four",
                    "gone for good now") == ([], False, None)


def test_text_put_back_is_found_again():
    old = "one two three four\n\ngone for good now\n\nfive six seven eight"
    assert _carried(old, old, "gone for good now")[:2] == (["gone for good now"], True)


def test_a_range_with_no_words_has_only_a_deletion_point():
    text = "a b c d\n\n---\n\ne f g h"
    assert _carried(text, text, "---") == ([], False, "a b c d")


def test_words_repeated_in_a_long_document_still_count():
    """difflib's junk heuristic drops popular words from 200 words up."""
    old = " ".join(f"w{i % 10}" for i in range(300))
    got = carry(old, "x " + old, 0, len(old))
    assert (got.whole, got.pieces) == (True, [(2, 2 + len(old))])


def test_two_comments_on_one_version_share_a_diff(monkeypatch):
    import carry as module

    module._runs.cache_clear()
    old, new = "a b c d e f g h", "a b c d x e f g h"
    carry(old, new, 0, 3)
    carry(old, new, 4, 7)
    assert module._runs.cache_info()[:2] == (1, 1)  # hits, misses
