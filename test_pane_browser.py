"""The Comments pane and the highlights, in a real browser (DR-40).

test_comment_pane.js covers what the list holds.  This checks what a reader sees
and that the text and its card lead to each other.
"""

import json
import shutil

import pytest

from renderer import render_markdown_blocks
from test_comment_button_browser import FORM, Reader
from test_resolved_browser import Page, page, site  # noqa: F401  (fixtures)
from view_specs import source_row_specs

pytestmark = pytest.mark.skipif(
    not shutil.which("chromium"), reason="needs chromium on PATH"
)

FILLER = "\n".join(f"filler number {n}\n" for n in range(60))
# Lines 1, 3, 5, 7, 9 to 11, and 13, then the filler, and the last at 135.
DOC = f"""# Title

alpha beta gamma

![a picture](x.png)

delta epsilon

```mermaid
graph TD; A-->B
```

---

{FILLER}
the last words
"""
LAST = DOC[:DOC.index("the last")].count("\n") + 1

PANE = """Array.from(document.querySelectorAll("#comment-list h3, #comment-list .comment-body"),
    (el) => el.textContent)"""
ACTIVE = """Array.from(document.querySelectorAll(".comment-active"), (el) =>
    el.matches(".comment-card") ? el.querySelector(".comment-body").textContent
        : el.closest("tr").id + ":" + el.textContent.trim())"""
# Whether the first of these is inside the window and inside the pane.
IN_VIEW = """((sel) => {
    const el = document.querySelector(sel).getBoundingClientRect();
    const box = document.querySelector(sel).closest("#sidebar");
    const room = box ? box.getBoundingClientRect() : {top: 0, bottom: innerHeight};
    return el.height > 0 && el.top >= Math.max(0, room.top) &&
        el.bottom <= Math.min(innerHeight, room.bottom);
})(%s)"""


def in_view(page, selector):
    return page.evaluate(IN_VIEW % json.dumps(selector))


def card(cid):
    return f'#comment-list .comment-card:has([data-comment-id="{cid}"])'


@pytest.fixture
def post(site, tmp_path):  # noqa: F811
    import httpx

    (tmp_path / "doc.md").write_text(DOC)

    def post(line, body, end=None, **over):
        resp = httpx.post(site + "/api/comments", json={
            "file_id": "f", "path": "doc.md", "line_start": line, "line_end": end or line,
            "body": body, **over,
        })
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    post.resolve = lambda cid: httpx.post(
        f"{site}/comment/{cid}/resolve", data={"path": "doc.md"})
    return post


@pytest.fixture(params=[False, True], ids=["desktop", "phone"])
def anywhere(request, site, post, page):  # noqa: F811
    """Opens the page with the pane on screen."""
    def open_page():
        reader = Reader(page, site, phone=request.param)
        reader.phone = request.param
        if request.param:
            page.click("#comments-col-toggle")
        return reader
    return open_page


def test_the_pane_lists_every_open_comment(anywhere, post):
    post(LAST, "at the end")
    post(3, "on a word", quote="beta")
    post.resolve(post(7, "settled"))
    reader = anywhere()
    page = reader.page
    pane = ["Line 3", "on a word", f"Line {LAST}", "at the end"]
    assert page.evaluate(PANE) == pane
    assert in_view(page, "#comment-list h3"), "no click was needed"
    assert page.evaluate("document.querySelectorAll('.has-comments, .marker-btn').length") == 0
    assert reader.marked == ["L3:beta", f"L{LAST}:the last words"]

    page.click("#resolved-toggle")
    assert page.evaluate(PANE) == [*pane[:2], "Line 7", "settled", *pane[2:]]
    assert reader.marked == ["L3:beta", "L7:delta epsilon", f"L{LAST}:the last words"]


def test_a_document_without_comments_says_what_to_do(anywhere):
    assert anywhere().hint


def test_the_comments_button_on_a_phone(site, post, page):  # noqa: F811
    post(3, "one")
    Reader(page, site, phone=True)
    state = """[document.querySelector("#sidebar").offsetHeight > 0,
                document.querySelector("#comments-col-toggle").matches(".active")]"""
    assert page.evaluate(state) == [False, False]
    page.click("#comments-col-toggle")
    assert page.evaluate(state) == [True, True]
    assert page.evaluate("""document.querySelector("#sidebar").getBoundingClientRect().bottom <=
        document.querySelector("#source").getBoundingClientRect().top""")
    page.click("#comments-col-toggle")
    assert page.evaluate(state) == [False, False]
    # A phone that is turned has the column of a wide window, and it is shown.
    page.send("Emulation.setDeviceMetricsOverride", {
        "width": 1280, "height": 720, "deviceScaleFactor": 1, "mobile": False})
    assert page.evaluate(f"new Promise((r) => setTimeout(() => r({state}), 60))") == [True, True]


def test_a_card_leads_to_its_text(anywhere, post):
    first = post(3, "first")
    last = post(LAST, "last", quote="last")
    page = anywhere().page
    assert not in_view(page, f"#L{LAST}")
    page.click(card(last))
    assert in_view(page, f"#L{LAST} mark")
    assert page.evaluate(ACTIVE) == [f"L{LAST}:last", "last"]
    page.click(card(first))
    assert in_view(page, "#L3 mark")
    assert page.evaluate(ACTIVE) == ["L3:alpha beta gamma", "first"]


def test_a_card_leads_to_its_words_in_a_long_block(anywhere, post, tmp_path):
    code = "\n".join(f"call number_{n}" for n in range(200))
    (tmp_path / "doc.md").write_text(f"```\n{code}\n```\n")
    late = post(1, "late", quote="number_199")
    page = anywhere().page
    page.click(card(late))
    assert in_view(page, "#L1 mark")


def test_a_card_with_no_text_left_leads_to_its_block(anywhere, post, tmp_path):
    last = post(LAST, "rewritten", quote="last")
    text = DOC.replace("the last words", "the final words")
    (tmp_path / "doc.md").write_text(text)
    reader = anywhere()
    assert reader.marked == []
    reader.page.evaluate("document.querySelectorAll('.comment-gap').forEach((g) => g.remove())")
    reader.page.click(card(last))
    assert in_view(reader.page, f"#L{LAST}")


def test_a_button_on_a_card_and_a_selection_in_it_do_not_scroll(site, post, page):  # noqa: F811
    last = post(LAST, "copy me")
    page.goto(site + "/view?path=doc.md")
    page.click(card(last) + " .reply-btn")
    page.evaluate(f"getSelection().selectAllChildren(document.querySelector('{card(last)} .comment-body'))")
    page.click(card(last))
    assert page.evaluate("scrollY") == 0
    assert page.evaluate(ACTIVE) == []


def test_highlighted_text_leads_to_its_card(site, post, page):  # noqa: F811
    for n in range(20):
        post(15 + 2 * n, f"number {n}")
    last = post(LAST, "last", quote="last")
    reader = Reader(page, site)
    page.evaluate(f"document.querySelector('#L{LAST}').scrollIntoView()")
    at = page.evaluate("scrollY")
    assert not in_view(page, card(last))
    reader.click(reader.point(LAST, 1))
    assert page.evaluate(ACTIVE) == [], "that word is not highlighted"
    # A drag that ends on it is a selection, not a request for the card.
    reader.drag(reader.point(LAST, 0), reader.point(LAST, 6))
    assert page.evaluate(ACTIVE) == []
    # The Comment button is over the text here, at the end of the window.
    reader.click(reader.point(LAST - 2, 1))
    reader.click(reader.point(LAST, 7))
    assert in_view(page, card(last))
    assert page.evaluate(ACTIVE) == [f"L{LAST}:last", "last"]
    assert page.evaluate("scrollY") == at, "only the pane moved"
    # A column the reader has hidden comes back with it.
    page.click("#comments-col-toggle")
    reader.click(reader.point(LAST, 7))
    assert in_view(page, card(last))


def test_the_card_goes_to_the_top_of_the_pane(site, post, page):  # noqa: F811
    ids = [post(15 + 2 * n, f"number {n}") for n in range(30)]
    reader = Reader(page, site)
    reader.click(reader.point(33, 2))
    assert page.evaluate(ACTIVE) == ["L33:filler number 9", "number 9"]
    above = page.evaluate("""((card) => card.getBoundingClientRect().top -
        document.querySelector("#sidebar").getBoundingClientRect().top)(
        document.querySelector('%s'))""" % card(ids[9]))
    assert above == pytest.approx(12, abs=1)


def test_the_bar_where_text_was_deleted_leads_to_its_card(anywhere, post, tmp_path):
    post(3, "on what is gone")
    (tmp_path / "doc.md").write_text(DOC.replace("alpha beta gamma\n\n", ""))
    reader = anywhere()
    reader.page.click("#source .comment-gap")
    if reader.phone:
        assert reader.page.cards(".inline-comments") == ["on what is gone"]
    else:
        assert reader.page.evaluate(ACTIVE) == ["L1:", "on what is gone"]


def test_a_word_inside_a_highlighted_block_leads_to_its_own_card(site, post, page):  # noqa: F811
    """Whichever of the two was written first."""
    post(3, "word 3", quote="beta")
    post(3, "all of 3", quote="alpha beta gamma")
    post(7, "all of 7")
    post(7, "word 7", quote="epsilon")
    reader = Reader(page, site)
    for line, word, other in ((3, 7, 1), (7, 8, 1)):
        reader.click(reader.point(line, word))
        assert page.evaluate(ACTIVE)[-1] == f"word {line}"
        reader.click(reader.point(line, other))
        assert page.evaluate(ACTIVE)[-1] == f"all of {line}"


def test_an_open_reply_under_a_resolved_root_keeps_the_highlight(site, post, page):  # noqa: F811
    root = post(3, "root", quote="beta")
    post(3, "reply", parent_id=root)
    post.resolve(root)
    reader = Reader(page, site)
    assert page.evaluate(PANE) == ["Line 3", "reply"]
    assert reader.marked == ["L3:beta"]


OUTLINED = """Array.from(document.querySelectorAll("#source tr"), (row) =>
    Array.from(row.querySelectorAll(".line-content *"))
        .filter((el) => getComputedStyle(el).outlineStyle === "solid")
        .map((el) => row.id + ":" + el.localName)).flat()"""


def test_a_block_with_no_text_is_outlined(anywhere, post, tmp_path):
    post(3, "on text")
    ids = [post(line, f"on {line}") for line in (5, 9, 13)]
    page = anywhere().page
    outlined = ["L5:img", "L9:div", "L13:hr"]
    assert page.evaluate(OUTLINED) == outlined
    page.click(card(ids[2]))
    assert page.evaluate(ACTIVE) == ["L13:", "on 13"]
    # It goes with its comment, and comes back with it.
    post.resolve(ids[0])
    page.goto(page.evaluate("location.href"))
    assert page.evaluate(OUTLINED) == outlined[1:]
    page.click("#resolved-toggle")
    assert page.evaluate(OUTLINED) == outlined
    page.click("#resolved-toggle")
    assert page.evaluate(OUTLINED) == outlined[1:]
    assert page.evaluate("document.querySelectorAll('#L5 [data-comments]').length") == 0


def test_a_click_on_an_outlined_block_shows_its_card(anywhere, post):
    post(3, "on text")
    post(13, "on the separator")
    reader = anywhere()
    reader.page.click("#L13 hr")
    if reader.phone:
        assert reader.page.cards(".inline-comments") == ["on the separator"]
    else:
        assert reader.page.evaluate(ACTIVE) == ["L13:", "on the separator"]


def test_a_comment_on_deleted_text_does_not_outline_the_image_before_it(site, post, page, tmp_path):  # noqa: F811
    post(7, "on what is gone")
    (tmp_path / "doc.md").write_text("![a picture](x.png)\n")
    page.goto(site + "/view?path=doc.md")
    assert page.evaluate(PANE) == ["Line 1", "on what is gone"]
    assert page.evaluate(OUTLINED) == []


def test_half_typed_forms_survive_the_switch(site, post, page):  # noqa: F811
    done = post(3, "done")
    post.resolve(done)
    post(7, "open")
    post(LAST, "also open")
    reader = Reader(page, site)
    page.click("#resolved-toggle")
    # A reply to each, and a new comment.
    page.evaluate("document.querySelectorAll('#comment-list .reply-btn').forEach((b) => b.click())")
    page.evaluate("""document.querySelectorAll("#comment-list textarea").forEach(
        (t, n) => { t.value = "reply " + n; })""")
    reader.drag(reader.point(7, 0), reader.point(7, 5))
    reader.click(reader.button)
    page.evaluate("document.querySelector('#new-comment textarea').value = 'a new one'")
    drafts = """Array.from(document.querySelectorAll("#sidebar form.comment-form"), (f) => [
        f.querySelector("textarea").value, f.previousElementSibling.textContent.includes("open")])"""
    assert page.evaluate(drafts) == [
        ["a new one", False], ["reply 0", False], ["reply 1", True], ["reply 2", True]]
    page.click("#resolved-toggle")
    # What the first answers is hidden, so its form is at the end.
    assert [d[0] for d in page.evaluate(drafts)] == ["a new one", "reply 1", "reply 2", "reply 0"]
    page.click("#resolved-toggle")
    assert [d[0] for d in page.evaluate(drafts)] == ["a new one", "reply 0", "reply 1", "reply 2"]


def test_a_new_comment_is_above_the_list_and_leaves_it(site, post, page):  # noqa: F811
    post(7, "there")
    reader = Reader(page, site)
    reader.drag(reader.point(3, 6), reader.point(7, 5))
    reader.click(reader.button)
    assert page.evaluate("document.querySelector('#new-comment h3').textContent") == "Lines 3-7"
    assert page.evaluate(PANE) == ["Line 7", "there"]
    page.click("#new-comment .cancel-btn")
    assert reader.form is None
    assert page.evaluate(PANE) == ["Line 7", "there"]
    # And the next one opens in the same place.
    reader.drag(reader.point(3, 6), reader.point(3, 10))
    reader.click(reader.button)
    assert page.evaluate("document.querySelector('#new-comment h3').textContent") == "Line 3"


def test_detached_comments_are_one_line_at_the_end(site, post, page, tmp_path):  # noqa: F811
    post(3, "gone")
    (tmp_path / "doc.md").write_text("")
    page.goto(site + "/view?path=doc.md")
    assert page.evaluate(PANE) == []
    assert page.evaluate("document.querySelector('#comment-list').textContent"
                         ) == "1 detached comment above the document"
    assert page.seen()["detached"] == ["gone"]


def test_the_browsers_own_render_gets_the_same_highlights(site, post, page):  # noqa: F811
    post(3, "whole")
    post(5, "picture")
    reader = Reader(page, site)
    before = reader.marked, page.evaluate(OUTLINED)
    page.evaluate("""((rows) => {
        rows.forEach((r) => {
            document.querySelector("#" + r.id + " .line-content").innerHTML = r.html; });
        window.docReviewMarkQuotes();
    })(%s)""" % json.dumps(source_row_specs(render_markdown_blocks(DOC))))
    assert (reader.marked, page.evaluate(OUTLINED)) == before == (
        ["L3:alpha beta gamma"], ["L5:img"])


def test_a_soft_swap_draws_the_new_list(site, post, page, tmp_path):  # noqa: F811
    """The renderer here is a stub, so the swap runs without the CDN."""
    import httpx

    other = "# Other\n\nkappa lambda\n"
    (tmp_path / "other.md").write_text(other)
    httpx.post(site + "/api/comments", json={
        "file_id": "f", "path": "other.md", "line_start": 3, "line_end": 3, "body": "there"})
    post(3, "here")
    reader = Reader(page, site)
    page.click("#comment-list .reply-btn")
    reader.drag(reader.point(7, 0), reader.point(7, 5))
    reader.click(reader.button)
    page.evaluate("""window.docReviewRenderer = {
        renderBlocks: () => [], tocItemSpecs: () => [],
        sourceRowSpecs: (...args) => { window.sent = args; return %s; },
        headerFields: () => ({formFileId: "f", formPath: "other.md"}),
        presentationSpecs: () => ({available: false, slides: []}),
    }""" % json.dumps(source_row_specs(render_markdown_blocks(other))))
    page.click('a.file-nav-link[data-path="other.md"]')
    page.evaluate("""new Promise((done) => { const wait = () =>
        document.querySelectorAll("#source tr").length === 2 ? done() : setTimeout(wait, 20);
        wait(); })""")
    assert page.evaluate(PANE) == ["Line 3", "there"]
    assert page.evaluate(FORM) is None, "a form of the file before would post to this one"
    assert reader.marked == ["L3:kappa lambda"]
    assert page.evaluate("window.sent") == [[]], "the blocks, and no comments"
