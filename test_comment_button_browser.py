"""Commenting on a selection, with a real mouse and a real finger (DR-36).

test_quote_mark.js covers what the form sends for a selection.  This drives the
page the way a reader does, because the traps are in the order of the events.
"""

import json
import shutil

import pytest

from renderer import render_markdown_blocks
from test_resolved_browser import Page, page, site  # noqa: F401  (fixtures)
from view_specs import source_row_specs

pytestmark = pytest.mark.skipif(
    not shutil.which("chromium"), reason="needs chromium on PATH"
)

DOC = """# Title

alpha beta gamma

![a picture](x.png)

```mermaid
graph TD; A-->B
```

delta epsilon *zeta*.

---

<!-- shows nothing -->

eta theta iota
"""

# The middle of character `at` in the text of the block at `line`, on the screen.
POINT = """((line, at) => {
    const cell = document.querySelector(`#L${line} .line-content`);
    const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode()) && at >= node.length) at -= node.length;
    const r = document.createRange();
    r.setStart(node, at);
    r.setEnd(node, at + 1);
    const box = r.getBoundingClientRect();
    return [box.left + 1, box.top + box.height / 2];
})(%d, %d)"""

# The last character of the selection, and the button: right and bottom of the
# one, all four sides of the other.
SIDES = """(() => {
    const all = getSelection().getRangeAt(0);
    const last = document.createRange();
    last.setStart(all.endContainer, all.endOffset - 1);
    last.setEnd(all.endContainer, all.endOffset);
    const end = last.getBoundingClientRect();
    const b = document.querySelector(".comment-here").getBoundingClientRect();
    return [[end.right, end.bottom], [b.left, b.top, b.right, b.bottom]];
})()"""

BUTTON = """(() => {
    const b = document.querySelector(".comment-here").getBoundingClientRect();
    return b.width ? [b.left + b.width / 2, b.top + b.height / 2] : null;
})()"""

# What the open form sends, or null.
FORM = """(() => {
    const form = document.querySelector("form.comment-form");
    if (!form) return null;
    const sent = Object.fromEntries(new FormData(form));
    return ["line_start", "line_end", "quote", "quote_first", "quote_last"].map((n) => sent[n]);
})()"""

MARKED = """Array.from(document.querySelectorAll("#source mark.comment-quote"),
    (m) => m.closest("tr").id + ":" + m.textContent)"""


class Reader:
    """A person at the page: it points, drags, taps and types."""

    def __init__(self, page, site, path="doc.md", phone=False):
        self.page, self.site, self.path = page, site, path
        url = f"{site}/view?path={path}"
        page.goto(url)
        if phone:
            page.send("Emulation.setDeviceMetricsOverride", {
                "width": 400, "height": 800, "deviceScaleFactor": 1, "mobile": True,
            })
            page.send("Emulation.setTouchEmulationEnabled", {"enabled": True})
            page.goto(url)

    def point(self, line, at):
        return self.page.evaluate(POINT % (line, at))

    def mouse(self, kind, where, clicks=1, button="left"):
        self.page.send("Input.dispatchMouseEvent", {
            "type": "mouse" + kind, "x": where[0], "y": where[1], "button": button,
            "buttons": 0 if kind == "Released" else {"left": 1, "right": 2}[button],
            "clickCount": clicks,
        })

    def click(self, where, times=1):
        for n in range(1, times + 1):
            self.mouse("Pressed", where, n)
            self.mouse("Released", where, n)
        self.settle()

    def drag(self, start, end, release=True):
        self.mouse("Pressed", start)
        self.mouse("Moved", end)
        if release:
            self.mouse("Released", end)
        self.settle()

    def tap(self, where):
        self.page.send("Input.dispatchTouchEvent", {
            "type": "touchStart", "touchPoints": [{"x": where[0], "y": where[1]}],
        })
        self.page.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        self.settle()

    def swipe(self, where, by):
        """A finger goes down at `where` and moves up or down the screen."""
        for kind, y in [("Start", 0), *(("Move", by * n / 10) for n in range(1, 11))]:
            self.page.send("Input.dispatchTouchEvent", {
                "type": "touch" + kind, "touchPoints": [{"x": where[0], "y": where[1] + y}],
            })
        self.page.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        self.settle()

    def settle(self):
        self.page.evaluate("new Promise((r) => setTimeout(r, 60))")

    def select(self, *ends):
        """As the handles of a phone do it: no pointer event reaches the page."""
        self.page.evaluate("""((a, b) => {
            const caret = (p) => document.caretRangeFromPoint(p[0] - 1, p[1]);
            const from = caret(a), to = caret(b);
            getSelection().setBaseAndExtent(from.startContainer, from.startOffset,
                                            to.startContainer, to.startOffset);
        })(%s, %s)""" % tuple(json.dumps(self.point(*end)) for end in ends))
        self.settle()

    @property
    def button(self):
        return self.page.evaluate(BUTTON)

    @property
    def form(self):
        return self.page.evaluate(FORM)

    @property
    def button_is_at_the_end(self):
        """Below the last character selected, and right of it."""
        (right, bottom), (left, top, _, _) = self.page.evaluate(SIDES)
        return (left, top) == pytest.approx((right, bottom + 6), abs=0.5)

    @property
    def hint(self):
        """Whether the pane holds what it held when the page was loaded."""
        return "Select text" in self.page.evaluate(
            "document.getElementById('sidebar').textContent") and not self.form

    @property
    def marked(self):
        return self.page.evaluate(MARKED)

    def post(self, body):
        """Type into the focused form and submit it."""
        import httpx

        self.page.send("Input.insertText", {"text": body})
        self.page.submit("form.comment-form")
        listed = httpx.get(self.site + "/api/comments", params={"path": self.path}).json()
        return next(c for c in listed if c["body"] == body)


@pytest.fixture
def doc(site, tmp_path):  # noqa: F811
    (tmp_path / "doc.md").write_text(DOC)
    return tmp_path


@pytest.fixture
def reader(site, doc, page):  # noqa: F811
    return Reader(page, site)


@pytest.fixture
def phone(site, doc, page):  # noqa: F811
    return Reader(page, site, phone=True)


def test_a_click_opens_no_form_and_a_selection_offers_one(reader):
    assert reader.button is None
    reader.click(reader.point(3, 2))
    assert (reader.button, reader.form) == (None, None)

    reader.drag(reader.point(3, 6), reader.point(3, 10), release=False)
    assert reader.button is None, "not under the mouse while it selects"
    reader.mouse("Released", reader.point(3, 10))
    reader.settle()
    assert reader.form is None, "the click that ends a drag opens nothing"
    assert reader.button_is_at_the_end

    reader.click(reader.button)
    assert reader.form == ["3", "3", "beta", "", ""]
    assert reader.button is None
    comment = reader.post("on a word")
    assert comment["range_text"] == "beta"
    assert reader.marked == ["L3:beta"]


def test_the_button_goes_with_the_selection(reader):
    reader.drag(reader.point(3, 6), reader.point(3, 10))
    assert reader.button
    reader.click(reader.point(17, 2))
    assert reader.button is None
    # A press that slides off the button is not a click, and does not pin it.
    reader.drag(reader.point(3, 6), reader.point(3, 10))
    reader.drag(reader.button, reader.point(17, 2))
    assert reader.form is None
    reader.click(reader.point(17, 2))
    assert reader.button is None


@pytest.mark.parametrize("kept", [True, False], ids=["reselected", "cleared"])
def test_a_scroll_that_starts_on_the_button_does_not_pin_it(site, doc, page, kept):  # noqa: F811
    (doc / "doc.md").write_text(DOC + "\nmore\n" * 200)
    phone = Reader(page, site, phone=True)
    page.evaluate("""["pointerdown", "pointerup", "pointercancel", "click"].forEach((type) =>
        document.addEventListener(type, (e) => (window.fired = window.fired || []).push(
            type + (e.target.matches(".comment-here") ? " button" : ""))))""")
    phone.select((3, 6), (3, 10))
    phone.swipe(phone.button, -100)
    assert page.evaluate("scrollY") > 0
    assert page.evaluate("fired") == ["pointerdown button", "pointercancel button"]
    if kept:
        phone.select((3, 11), (11, 13))
        assert phone.button_is_at_the_end
        phone.tap(phone.button)
        assert phone.form == ["3", "11", "gamma\n\ndelta epsilon", "gamma", "delta epsilon"]
    else:
        page.evaluate("getSelection().removeAllRanges()")
        phone.settle()
        assert phone.button is None


@pytest.mark.parametrize("kept", [True, False], ids=["reselected", "cleared"])
def test_a_press_that_slides_off_the_button_does_not_pin_it(reader, kept):
    reader.select((3, 6), (3, 10))
    reader.drag(reader.button, reader.point(17, 2))
    assert reader.form is None
    if kept:
        # The keyboard selects with no pointer event.
        reader.select((17, 0), (17, 3))
        assert reader.button_is_at_the_end
        reader.click(reader.button)
        assert reader.form == ["17", "17", "eta", "", ""]
    else:
        reader.page.evaluate("getSelection().removeAllRanges()")
        reader.settle()
        assert reader.button is None


def test_a_right_click_on_the_button_does_not_pin_it(reader):
    """It is released on the button, and no click follows."""
    reader.select((3, 6), (3, 10))
    reader.mouse("Pressed", reader.button, button="right")
    reader.mouse("Released", reader.button, button="right")
    reader.settle()
    assert reader.form is None
    reader.select((17, 0), (17, 3))
    assert reader.button_is_at_the_end
    reader.click(reader.button)
    assert reader.form == ["17", "17", "eta", "", ""]


@pytest.mark.parametrize("finger", [False, True], ids=["mouse", "finger"])
def test_the_button_stays_under_the_press(site, doc, page, finger):  # noqa: F811
    """Its place follows the window, and neither end of a press may move it."""
    (doc / "doc.md").write_text(DOC + "\nmore\n" * 200)
    reader = Reader(page, site, phone=finger)
    page.evaluate("getSelection().selectAllChildren(document.getElementById('source'))")
    reader.settle()
    page.evaluate("scrollBy({top: 200, behavior: 'instant'})")
    (reader.tap if finger else reader.click)(reader.button)
    assert reader.form


@pytest.mark.parametrize("backwards", [False, True])
def test_a_selection_across_blocks(reader, backwards):
    ends = [reader.point(3, 11), reader.point(11, 13)]
    reader.drag(*(reversed(ends) if backwards else ends))
    reader.click(reader.button)
    assert reader.form == [
        "3", "11", "gamma\n\ndelta epsilon", "gamma", "delta epsilon",
    ]
    comment = reader.post("on both")
    assert comment["range_text"] == DOC[DOC.index("gamma"):DOC.index(" *zeta*")]
    assert reader.marked == ["L3:gamma", "L11:delta epsilon"]


def test_a_triple_click_is_on_its_own_block(reader):
    # The selection ends at the start of the block after.
    reader.click(reader.point(1, 2), times=3)
    reader.click(reader.button)
    assert reader.form == ["1", "1", "Title", "", ""]


def test_an_end_with_only_punctuation_is_dropped(reader):
    """It holds no word to place, so it would widen to its whole block."""
    reader.drag(reader.point(11, 18), reader.point(17, 3))
    reader.click(reader.button)
    assert reader.form == ["17", "17", "eta", "", ""]


def test_only_punctuation_is_still_a_selection(reader):
    reader.drag(reader.point(11, 18), (reader.point(11, 18)[0] + 8, reader.point(11, 18)[1]))
    # It ends after the first character of a text node.
    assert reader.button_is_at_the_end
    reader.click(reader.button)
    assert reader.form == ["11", "11", ".", "", ""]


def test_a_selection_in_several_ranges(reader):
    """Firefox makes one where the selection crosses a button."""
    assert reader.page.evaluate("""((ranges) => window.docReviewQuote.selectionParts(
        {isCollapsed: false, rangeCount: 2, getRangeAt: (i) => ranges[i]},
        document.querySelectorAll("#source .line-content"), document,
    ).map((part) => part.quote))(["#L3 p", "#L11 p"].map((sel) => {
        const range = document.createRange();
        range.selectNodeContents(document.querySelector(sel));
        return range;
    }))""") == ["alpha beta gamma", "delta epsilon zeta."]


def test_the_button_does_not_depend_on_the_last_press(reader):
    """The keyboard, or the handles of a phone, select with no pointer event."""
    def press(kind, **over):
        reader.page.evaluate("""((type, over) => document.body.dispatchEvent(
            new PointerEvent(type, {bubbles: true, ...over})))(%s, %s)"""
            % (json.dumps(kind), json.dumps(over)))

    def selects():
        reader.page.evaluate("getSelection().removeAllRanges()")
        reader.settle()
        assert reader.button is None
        reader.select((3, 6), (3, 10))
        return bool(reader.button)

    reader.select((3, 6), (3, 10))
    reader.click(reader.button)
    reader.page.click("#sidebar .cancel-btn")
    assert selects(), "after the button was used"
    # The menu of a right click can take the release.
    press("pointerdown", pointerType="mouse", button=2)
    assert selects(), "after a right click"
    # A finger selects while it is still down.
    press("pointerdown", pointerType="touch")
    assert selects(), "under a finger"
    # The browser takes over a drag of a link, and sends no release.
    press("pointerdown", pointerType="mouse")
    press("pointercancel")
    assert selects(), "after a cancelled drag"


def test_a_long_selection_in_one_block(site, doc, page):  # noqa: F811
    (doc / "doc.md").write_text("start " + "some words " * 3000 + "end\n")
    reader = Reader(page, site)
    page.evaluate("getSelection().selectAllChildren(document.querySelector('#L1 p'))")
    reader.settle()
    reader.click(reader.button)
    assert reader.form[2].endswith("words end")
    assert reader.post("on all of it")["range_text"].startswith("start some")


def test_a_block_with_no_text_has_a_plus(reader):
    adds = """Array.from(document.querySelectorAll(".add-btn"), (b) => b.closest("tr").id)"""
    assert reader.page.evaluate(adds) == ["L5", "L7", "L13"]
    # Nothing in a diagram can be selected, drawn or not.
    reader.page.evaluate("getSelection().selectAllChildren(document.querySelector('.mermaid'))")
    reader.settle()
    assert reader.button is None
    reader.page.click("#L7 .add-btn")
    assert reader.form == ["7", "9", "", "", ""]
    comment = reader.post("on the diagram")
    assert comment["range_text"].startswith("```mermaid")
    assert reader.marked == []
    assert reader.page.evaluate(adds) == ["L5", "L7", "L13"]
    assert (reader.page.cards("#sidebar"), reader.form) == (["on the diagram"], None)


def test_a_comment_across_blocks_is_answered_from_its_card(reader):
    reader.drag(reader.point(3, 11), reader.point(11, 13))
    reader.click(reader.button)
    parent = reader.post("on both")
    # Its card is on the first block.
    assert reader.page.cards("#sidebar") == ["on both"]
    assert reader.page.evaluate(
        "document.querySelector('#sidebar h3').textContent") == "Line 3"
    reader.page.click("#sidebar .reply-btn")
    answer = reader.post("answered")
    assert answer["parent_id"] == parent["id"]
    assert answer["range_text"] == parent["range_text"]


def test_the_form_brings_back_a_hidden_column(reader):
    reader.page.click("#comments-col-toggle")
    reader.drag(reader.point(3, 6), reader.point(3, 10))
    reader.click(reader.button)
    assert reader.page.evaluate(
        "document.querySelector('#sidebar textarea').getBoundingClientRect().width") > 0
    assert reader.page.evaluate(
        "document.getElementById('comments-col-toggle').matches('.active')")
    reader.page.click("#sidebar .cancel-btn")
    assert reader.hint


def test_an_end_out_of_sight_keeps_the_button_in_the_window(site, doc, page):  # noqa: F811
    (doc / "doc.md").write_text(DOC + "\nmore\n" * 200)
    reader = Reader(page, site)
    page.evaluate("getSelection().selectAllChildren(document.getElementById('source'))")
    reader.settle()
    height = page.evaluate("innerHeight")
    assert reader.button
    assert page.evaluate("document.querySelector('.comment-here').getBoundingClientRect().bottom"
                         ) == pytest.approx(height - 6, abs=0.5)


def test_an_end_at_the_edge_keeps_the_button_in_the_window(site, doc, page):  # noqa: F811
    (doc / "doc.md").write_text("word " * 60 + "\n")
    phone = Reader(page, site, phone=True)
    at_edge = max(range(4, 200, 5), key=lambda n: phone.point(1, n)[0])
    phone.select((1, 0), (1, at_edge))
    _, (_, _, button_right, _) = page.evaluate(SIDES)
    width = page.evaluate("document.documentElement.clientWidth")
    assert button_right == pytest.approx(width - 6, abs=0.5)


def test_two_cells_of_a_csv_row(site, doc, page):  # noqa: F811
    (doc / "t.csv").write_text("name,town\nann,oslo\n")
    reader = Reader(page, site, "t.csv")
    reader.drag(reader.point(2, 0), reader.point(2, 6))
    reader.click(reader.button)
    assert reader.form[2] == "ann\tosl"
    assert reader.post("on the cells")["range_text"] == "ann,osl"


def test_a_finger_on_the_button(phone):
    phone.select((3, 6), (3, 10))
    assert phone.button
    phone.tap(phone.button)
    assert phone.form == ["3", "3", "beta", "", ""]
    assert phone.post("by finger")["range_text"] == "beta"
    assert phone.marked == ["L3:beta"]


def test_the_selection_is_kept_when_the_tap_clears_it(phone):
    phone.select((3, 6), (3, 10))
    phone.page.evaluate("""document.querySelector(".comment-here").addEventListener(
        "pointerup", () => getSelection().removeAllRanges())""")
    phone.page.evaluate("""(async () => {
        const button = document.querySelector(".comment-here");
        const fire = (type) => button.dispatchEvent(
            new PointerEvent(type, {bubbles: true, pointerType: "touch"}));
        fire("pointerdown");
        fire("pointerup");  // clears it, see above
        await new Promise((r) => setTimeout(r, 60));
        button.click();
    })()""")
    assert phone.form == ["3", "3", "beta", "", ""]


def test_a_phone_panel_is_below_the_selection_and_closes(phone):
    phone.select((3, 11), (11, 13))
    phone.tap(phone.button)
    where = """(() => {
        const panel = document.querySelector(".inline-comments");
        return panel && panel.previousElementSibling.id;
    })()"""
    assert phone.page.evaluate(where) == "L11"
    phone.post("on both")
    assert phone.page.cards(".inline-comments") == ["on both"], "what was just posted"
    phone.tap(phone.point(11, 2))
    assert phone.page.evaluate(where) is None

    phone.tap(phone.point(3, 2))
    assert phone.page.evaluate(where) is None, "that is not highlighted"
    width = "document.querySelector('#L3 .line-content').offsetWidth"
    full = phone.page.evaluate(width)
    phone.tap(phone.point(3, 13))
    assert phone.page.evaluate(where) == "L3"
    assert phone.page.cards(".inline-comments") == ["on both"]
    assert phone.page.evaluate(width) == full, "the panel takes no room from the text"
    phone.tap(phone.point(3, 13))
    assert phone.page.evaluate(where) is None, "a second tap puts them away"
    # Its last block shows the card too, under the text that was tapped.
    phone.tap(phone.point(11, 2))
    assert phone.page.evaluate(where) == "L11"
    assert phone.page.cards(".inline-comments") == ["on both"]
    # Unless a draft is open there.
    phone.page.click(".inline-comments .reply-btn")
    phone.tap(phone.point(11, 2))
    assert phone.page.evaluate(where) == "L11" and phone.form
    phone.page.click(".inline-comments .cancel-btn")
    phone.tap(phone.point(11, 2))
    assert phone.page.evaluate(where) is None


def test_a_soft_swap_draws_the_plus_again(site, doc, page):  # noqa: F811
    """The renderer here is a stub, so the swap runs without the CDN."""
    other = "# Other\n\n---\n"
    (doc / "other.md").write_text(other)
    specs = source_row_specs(render_markdown_blocks(other))
    reader = Reader(page, site)
    page.click("#L5 .add-btn")
    assert not reader.hint
    reader.drag(reader.point(3, 6), reader.point(3, 10))
    assert reader.button
    page.evaluate("""window.docReviewRenderer = {
        renderBlocks: () => [], sourceRowSpecs: () => %s, tocItemSpecs: () => [],
        headerFields: () => ({formFileId: "f", formPath: "other.md"}),
        presentationSpecs: () => ({available: false, slides: []}),
    }""" % json.dumps(specs))
    page.click('a.file-nav-link[data-path="other.md"]')
    page.evaluate("""new Promise((done) => { const wait = () =>
        document.querySelectorAll("#source tr").length === 2 ? done() : setTimeout(wait, 20);
        wait(); })""")
    assert reader.hint
    assert reader.button is None, "it would put words of the old file on the new one"
    page.click("#L3 .add-btn")
    assert page.evaluate(FORM)[:2] == ["3", "3"]


def test_presenting_puts_the_button_away(reader):
    reader.page.evaluate("""window.docReviewRenderer = {
        renderBlocks: () => [], sourceRowSpecs: () => [], tocItemSpecs: () => [],
        headerFields: () => ({}),
        presentationSpecs: () => ({available: true, theme: "default", slides: [
            {number: 1, layout: "default", rows: []}]}),
    }""")
    reader.page.click("#L5 .add-btn")
    assert not reader.hint
    reader.drag(reader.point(3, 6), reader.point(3, 10))
    assert reader.button
    reader.page.click("#present-toggle")
    assert reader.page.evaluate("document.body.matches('.presenting')")
    assert reader.button is None
    assert reader.hint, "the form is gone, not only hidden"
