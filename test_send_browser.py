"""Add, reply and resolve without a page load, in a real browser (DR-41)."""

import json
import shutil
import time

import pytest

from fit_check import MeasureError
from renderer import render_markdown_blocks
from test_comment_button_browser import Reader
from test_pane_browser import DOC, PANE, post  # noqa: F401  (fixture)
from test_resolved_browser import Page, page, site  # noqa: F401  (fixtures)
from view_specs import source_row_specs

pytestmark = pytest.mark.skipif(
    not shutil.which("chromium"), reason="needs chromium on PATH"
)

DRAFT = "document.querySelector('%s textarea').value"
# A line of the filler, "filler number 40", with enough below it that the page
# never has to scroll up when it gets shorter.
AT = DOC[:DOC.index("filler number 40")].count("\n") + 1
# How far down the window that line is.
TOP = f"document.getElementById('L{AT}').getBoundingClientRect().top"
MESSAGE = "(document.querySelector('.form-error') || {textContent: null}).textContent"
FORMS = "document.querySelectorAll('form.comment-form').length"


@pytest.fixture(params=[False, True], ids=["desktop", "phone"])
def there(request, site, page):  # noqa: F811
    """Opens the page part-way down, and tells whether it is still that page."""
    def open_page():
        reader = Reader(page, site, phone=request.param)
        reader.phone = request.param
        page.evaluate("window.samePage = true; document.querySelector('#L%d')"
                      ".scrollIntoView({block: 'center'})" % AT)
        reader.settle()
        reader.top = page.evaluate(TOP)
        assert page.evaluate("scrollY") > 500
        return reader
    return open_page


def wait(page, condition):
    assert page.evaluate("""new Promise((done) => {
        let tries = 150;
        const look = () => (%s) ? done(true) : tries-- ? setTimeout(look, 20) : done(false);
        look();
    })""" % condition), f"never came true: {condition}"


def wait_for_load(page, condition):
    """The same across a page load, which cuts off what runs in the page."""
    for _ in range(150):
        try:
            if page.evaluate(f"!window.samePage && document.readyState === 'complete' && !!({condition})"):
                return
        except MeasureError:
            pass
        time.sleep(0.02)
    raise AssertionError(f"never loaded with: {condition}")


def fill(page, where, text):
    page.evaluate("document.querySelector(%s).value = %s" % (
        json.dumps(where + " textarea"), json.dumps(text)))


def select(reader):
    """Select the first word of the block, and open the form for it."""
    reader.select((AT, 0), (AT, 6))
    reader.settle()
    reader.page.evaluate("document.querySelector('.comment-here').click()")


def stayed(reader):
    """Whether this is the page that was opened, with its text where it was.  The
    header can get a line taller, and then the browser scrolls to make up for it."""
    same, top = reader.page.evaluate(f"[window.samePage, {TOP}]")
    return same and top == pytest.approx(reader.top, abs=1)


def warm(page, text, path="doc.md"):
    """A stub renderer that has `text` on hand, so a swap runs without the CDN."""
    page.evaluate("""window.docReviewRenderer = {
        renderBlocks: () => [], tocItemSpecs: () => [], 
        sourceRowSpecs: () => { window.rendered = (window.rendered || 0) + 1; return %s; },
        initMermaid: () => { window.diagrams = true; },
        headerFields: () => ({formFileId: "f", formPath: %s}),
        presentationSpecs: () => ({available: false, slides: []}),
    }""" % (json.dumps(source_row_specs(render_markdown_blocks(text))), json.dumps(path)))


def test_a_new_comment(there, post, page):  # noqa: F811
    for n in range(12):
        post(15 + 2 * n, f"other {n}")
    reader = there()
    select(reader)
    fill(page, "form.comment-form", "mine\nin two lines")
    page.click("form.comment-form [type=submit]")
    wait(page, "document.querySelector('#comment-list').textContent.includes('mine')")
    assert stayed(reader)
    assert page.evaluate(FORMS) == 0
    assert reader.marked[-1] == f"L{AT}:filler"
    assert page.evaluate(PANE)[-1] == "mine\nin two lines"
    if reader.phone:
        assert page.cards(".inline-comments") == ["mine\nin two lines"]
    else:
        assert page.evaluate("document.querySelector('#new-comment').textContent") == ""
        # The list is longer than the pane, and ends with the new card.
        assert page.evaluate("""(() => {
            const pane = document.querySelector("#sidebar").getBoundingClientRect();
            const last = Array.from(document.querySelectorAll("#comment-list .comment-card"))
                .pop().getBoundingClientRect();
            return last.top >= pane.top && last.bottom <= pane.bottom;
        })()""")


def test_reply_resolve_and_unresolve(there, post, page):  # noqa: F811
    cid = post(AT, "root", quote="filler")
    other = post(AT, "other", quote="number")
    reader = there()
    where = "#sidebar"
    if reader.phone:
        page.click(f"#L{AT} mark")
        where = ".inline-comments"
    button = where + ' .reply-btn[data-comment-id="%d"]'
    page.click(button % other)
    fill(page, where, "half a tho")
    # The reader types on in this form while the answers to the others come in.
    page.evaluate("document.querySelector('%s textarea').focus()" % where)
    reader.top = page.evaluate(TOP)  # opening the form scrolled to it

    def draft_is_safe():
        return page.evaluate("""((t) => [t.value, document.activeElement === t])(
            document.querySelector('%s textarea'))""" % where) == ["half a tho", True]

    page.evaluate("document.querySelector('%s form[action=\"/comment/%d/resolve\"] button')"
                  ".click()" % (where, cid))
    wait(page, "!document.querySelector('%s').textContent.includes('root')" % where)
    assert stayed(reader)
    assert draft_is_safe()
    assert reader.marked == [f"L{AT}:number"]
    assert page.seen()["switch"] == "Show resolved (1)"
    assert page.evaluate("document.querySelector('.comment-active')") is None, "nothing is new"

    page.click("#resolved-toggle")
    page.click('%s form[action="/comment/%d/unresolve"] button' % (where, cid))
    wait(page, "document.querySelector('#resolved-toggle').textContent.includes('(0)')")
    assert stayed(reader)
    assert draft_is_safe()
    assert page.cards(where) == ["root", "other (indented)"]

    fill(page, where, "a whole thought")
    page.click(where + " form.comment-form [type=submit]")
    wait(page, FORMS + " === 0")
    assert stayed(reader)
    assert page.cards(where) == ["root", "other (indented)", "a whole thought (indented)"]


def test_a_reply_in_the_detached_section(site, post, page, tmp_path):  # noqa: F811
    post(3, "gone")
    (tmp_path / "doc.md").write_text("")
    page.goto(site + "/view?path=doc.md")
    page.click("#detached-comments .reply-btn")
    fill(page, "#detached-comments", "still true")
    page.click("#detached-comments form.comment-form [type=submit]")
    wait(page, "document.querySelector('#detached-comments').textContent.includes('still true')")
    assert page.cards("#detached-comments") == ["gone", "still true (indented)"]
    assert page.evaluate(FORMS) == 0


def test_the_panel_of_a_phone_goes_with_its_last_card(site, post, page):  # noqa: F811
    cid = post(3, "only")
    Reader(page, site, phone=True)
    page.click("#L3 mark")
    page.click(f'.inline-comments form[action="/comment/{cid}/resolve"] button')
    wait(page, "!document.querySelector('.inline-comments')")


def test_an_older_answer_never_lands_on_a_newer_one(site, post, page):  # noqa: F811
    one, two = post(3, "one"), post(7, "two")
    Reader(page, site)
    page.evaluate("""(() => {
        const real = window.fetch;
        let calls = 0;
        window.fetch = (...args) => {
            const wait = calls++ ? 0 : 500;
            return real(...args).then((r) => new Promise((ok) => setTimeout(() => ok(r), wait)));
        };
    })()""")
    for cid in (one, two):
        page.click(f'form[action="/comment/{cid}/resolve"] button')
        page.evaluate("new Promise((r) => setTimeout(r, 100))")
    page.evaluate("new Promise((r) => setTimeout(r, 1000))")
    assert page.evaluate(PANE) == []


@pytest.mark.parametrize("answer, says", [
    ("Promise.resolve(new Response('', {status: 500}))", "error 500"),
    ("Promise.reject(new TypeError('Failed to fetch'))", "sign in"),
    ("Promise.resolve(new Response('<html>Sign in</html>'))", "sign in"),
])
def test_a_failure_keeps_the_text(site, post, page, answer, says):  # noqa: F811
    cid = post(3, "root")
    Reader(page, site)
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "precious")
    page.evaluate("window.realFetch = window.fetch; window.fetch = () => " + answer)
    submit = "#comment-list form.comment-form [type=submit]"
    page.click(submit)
    wait(page, MESSAGE)
    assert says in page.evaluate(MESSAGE)
    assert page.evaluate(DRAFT % "#comment-list") == "precious"
    page.evaluate("window.fetch = window.realFetch")
    page.click(submit)
    wait(page, FORMS + " === 0")
    assert page.evaluate(MESSAGE) is None
    assert page.cards("#comment-list") == ["root", "precious (indented)"]

    # A button that failed says so too, even if its card was redrawn meanwhile.
    page.evaluate("window.fetch = () => new Promise((_, no) => { window.fail = no; })")
    page.click(f'form[action="/comment/{cid}/resolve"] button')
    page.evaluate("new Promise((r) => setTimeout(r, 50))")
    page.evaluate("document.querySelector('#resolved-toggle').click(); window.fail()")
    wait(page, MESSAGE)
    assert page.evaluate(
        "document.querySelector('.form-error').closest('.comment-card').textContent"
    ).startswith("anon")


HOLD = """(() => {
    window.realFetch = window.fetch;
    window.fetch = (url, how) => how.method !== "POST" ? window.realFetch(url, how)
        : new Promise((_, no) => { window.fail = no; });
})()"""


def leave_by_a_new_comment(page):
    page.evaluate("document.querySelectorAll('.comment-form textarea').forEach((t) => t.blur())")
    Reader.select(page.reader, (3, 0), (3, 5))
    page.reader.settle()
    page.evaluate("document.querySelector('.comment-here').click()")


def leave_by_another_reply(page):
    page.evaluate("document.querySelectorAll('#comment-list .reply-btn')[1].click()")


def leave_by_another_file(page):
    page.click('a.file-nav-link[data-path="other.md"]')
    wait(page, "document.querySelectorAll('#source tr').length === 1")


@pytest.mark.parametrize("phone", [False, True], ids=["desktop", "phone"])
@pytest.mark.parametrize("leave", [
    leave_by_a_new_comment, leave_by_another_reply, leave_by_another_file])
def test_a_failure_after_the_form_has_gone(site, post, page, tmp_path, leave, phone):  # noqa: F811
    """The text comes back with the message, and can be posted from there."""
    import httpx

    root = post(3, "root")
    post(3, "second")
    (tmp_path / "other.md").write_text("# Other\n")
    page.reader = Reader(page, site, phone=phone)
    warm(page, "# Other\n", "other.md")
    if phone:
        page.click("#comments-col-toggle")
    page.click("#comment-list .reply-btn")
    if leave is leave_by_a_new_comment:  # it only takes the place of another new one
        page.click("#comment-list .cancel-btn")
        page.reader.select((7, 0), (7, 5))
        page.reader.settle()
        page.evaluate("document.querySelector('.comment-here').click()")
    form = "document.querySelector('form.comment-form')"
    page.evaluate(f"{form}.querySelector('textarea').value = 'precious'")
    page.evaluate(HOLD)
    page.evaluate(f"{form}.requestSubmit()")
    page.evaluate("new Promise((r) => setTimeout(r, 50))")
    leave(page)
    page.evaluate("window.fail(new TypeError('Failed to fetch'))")
    wait(page, MESSAGE)
    assert page.evaluate(DRAFT % ".unsent") == "precious"
    assert page.evaluate("""((box) => box.top >= 0 && box.height > 0 && box.bottom <= innerHeight)(
        document.querySelector(".unsent").getBoundingClientRect())""")
    if leave is leave_by_a_new_comment and not phone:
        # Putting it away leaves the form that took its place.
        page.evaluate("document.querySelector('#new-comment textarea').value = 'newer'")
        page.click(".unsent .cancel-btn")
        assert page.evaluate("Array.from(document.querySelectorAll('textarea'), (t) => t.value)"
                             ) == ["newer"]
        return
    page.evaluate("window.fetch = window.realFetch")
    page.click(".unsent [type=submit]")
    wait(page, "!document.querySelector('.unsent')")
    listed = httpx.get(site + "/api/comments", params={"path": "doc.md"}).json()
    assert [c["body"] for c in listed].count("precious") == 1
    assert {c["body"] for c in listed} == {"root", "second", "precious"}
    assert root


def test_what_came_back_can_be_put_away(site, post, page):  # noqa: F811
    cid = post(3, "root")
    post(3, "second")
    Reader(page, site)
    page.evaluate(HOLD)
    for button in (".comment-form [type=submit]", f'form[action="/comment/{cid}/resolve"] button'):
        if "resolve" not in button:
            page.click("#comment-list .reply-btn")
            fill(page, "#comment-list", "never mind")
        page.click(button)
        page.evaluate("new Promise((r) => setTimeout(r, 50))")
        page.evaluate("document.querySelector('#comment-list').innerHTML = ''; window.fail()")
        wait(page, "document.querySelector('.unsent')")
        page.click(".unsent .cancel-btn")
        assert page.evaluate("document.querySelector('.unsent')") is None
        page.evaluate("document.querySelector('#resolved-toggle').click()")  # draws the list again


def test_a_failed_resolve_is_told_where_it_can_be_seen(site, post, page):  # noqa: F811
    """The pane of a phone has a copy of the card, and is closed."""
    cid = post(3, "root")
    post(7, "elsewhere")
    Reader(page, site, phone=True)
    page.evaluate(HOLD)
    page.click("#L3 mark")
    page.click(f'.inline-comments form[action="/comment/{cid}/resolve"] button')
    page.evaluate("new Promise((r) => setTimeout(r, 50))")
    page.click("#L7 mark")
    page.evaluate("window.fail()")
    wait(page, MESSAGE)
    assert page.evaluate("document.querySelector('.form-error').getClientRects().length") == 1


def test_a_failed_swap_keeps_the_version_of_the_text(site, post, page, tmp_path):  # noqa: F811
    """A comment on the old text must not count its lines in the new one."""
    cid = post(3, "root")
    post(7, "second")
    Reader(page, site)
    warm(page, NEWER)
    page.evaluate("window.docReviewRenderer.sourceRowSpecs = () => { throw new Error('no'); }")
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "draft")
    version = """document.querySelector("#comment-form-tpl").content
        .querySelector("[name=version]").value"""
    before = page.evaluate(version)
    (tmp_path / "doc.md").write_text(NEWER)
    page.click(f'form[action="/comment/{cid}/resolve"] button')
    wait(page, MESSAGE)
    assert page.evaluate(version) == before


def test_a_message_in_the_box_can_be_closed(site, post, page, tmp_path):  # noqa: F811
    post(3, "root")
    post(7, "second")
    Reader(page, site)
    page.evaluate(HOLD)
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "sent late")
    page.click("#comment-list form.comment-form [type=submit]")
    page.evaluate("new Promise((r) => setTimeout(r, 50))")
    page.click("#comment-list form.comment-form .cancel-btn")
    page.evaluate("window.fail()")
    wait(page, "document.querySelector('.unsent')")
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "draft")
    (tmp_path / "doc.md").write_text(NEWER)
    page.evaluate("window.fetch = window.realFetch")
    page.click(".unsent [type=submit]")
    wait(page, "(document.querySelector('.unsent') || {textContent: ''}).textContent.includes('Saved.')")
    page.click(".unsent .cancel-btn")
    assert page.evaluate("document.querySelector('.unsent')") is None


def test_a_phone_panel_stays_on_its_own_separator(site, post, page, tmp_path):  # noqa: F811
    text = "one\n\n---\n\ntwo\n\n---\n\nthree\n"
    (tmp_path / "doc.md").write_text(text)
    cid = post(1, "root")
    Reader(page, site, phone=True)
    warm(page, "zero\n\n" + text)
    page.click("#L7 .add-btn")
    (tmp_path / "doc.md").write_text("zero\n\n" + text)
    page.evaluate("document.querySelector('form[action=\"/comment/%d/resolve\"] button').click()"
                  % cid)
    wait(page, "document.querySelector('#source').textContent.includes('zero')")
    assert page.evaluate(
        "document.querySelector('.inline-comments').previousElementSibling.id") == "L9"


@pytest.mark.parametrize("line, newer, under", [
    (3, "one\n\ntwo, edited\n\nthree\n", "L3"),
    (1, "\none, edited\n\ntwo\n\nthree\n", "L2"),
])
def test_a_phone_panel_on_an_edited_block(site, post, page, tmp_path, line, newer, under):  # noqa: F811
    (tmp_path / "doc.md").write_text("one\n\ntwo\n\nthree\n")
    cid = post(5, "root")
    reader = Reader(page, site, phone=True)
    warm(page, newer)
    reader.select((line, 0), (line, 2))
    reader.settle()
    page.evaluate("document.querySelector('.comment-here').click()")
    (tmp_path / "doc.md").write_text(newer)
    page.evaluate("document.querySelector('form[action=\"/comment/%d/resolve\"] button').click()"
                  % cid)
    wait(page, "document.querySelector('#source').textContent.includes('edited')")
    assert page.evaluate(
        "document.querySelector('.inline-comments').previousElementSibling.id") == under


def test_an_answer_does_not_scroll_back_to_the_draft(site, post, page):  # noqa: F811
    cid = post(3, "root")
    post(7, "second")
    Reader(page, site, phone=True)
    page.click("#L7 mark")
    page.click(".inline-comments .reply-btn")
    page.evaluate("window.scrollTo(0, 1200)")
    page.evaluate("document.querySelector('form[action=\"/comment/%d/resolve\"] button').click()"
                  % cid)
    wait(page, "document.querySelector('#resolved-toggle').textContent.includes('(1)')")
    assert page.evaluate("document.activeElement.tagName") == "TEXTAREA"
    assert page.evaluate("scrollY") > 1000


def test_a_swap_that_fails_falls_back(site, post, page, tmp_path):  # noqa: F811
    post(3, "root")
    Reader(page, site)
    warm(page, NEWER)
    page.evaluate("window.samePage = true; "
                  "window.docReviewRenderer.sourceRowSpecs = () => { throw new Error('no'); }")
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "said")
    (tmp_path / "doc.md").write_text(NEWER)
    page.click("#comment-list form.comment-form [type=submit]")
    wait_for_load(page, "document.querySelector('#comment-list .comment-card')")
    assert page.cards("#comment-list") == ["root", "said (indented)"]


def test_a_selection_is_never_moved_by_an_answer(site, post, page):  # noqa: F811
    """Its Comment button would then be about other words."""
    cid = post(3, "root", quote="alpha")
    reader = Reader(page, site)
    reader.select((3, 0), (3, 9))
    reader.settle()
    assert reader.button
    page.click(f'form[action="/comment/{cid}/resolve"] button')
    wait(page, "!document.querySelector('#source mark')")
    reader.settle()
    kept = page.evaluate("getSelection().toString()")
    assert kept == "alpha bet" or (kept == "" and not page.evaluate(
        "!!document.querySelector('.comment-here').getBoundingClientRect().width"))


def test_a_double_click_posts_once(site, post, page):  # noqa: F811
    post(3, "root")
    Reader(page, site)
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "once")
    page.evaluate("""((f) => { f.requestSubmit(); f.requestSubmit(); })(
        document.querySelector("#comment-list form.comment-form"))""")
    wait(page, FORMS + " === 0")
    page.evaluate("new Promise((r) => setTimeout(r, 300))")
    assert page.cards("#comment-list") == ["root", "once (indented)"]


NEWER = "brand new line\n\n" + DOC


@pytest.mark.parametrize("phone", [False, True], ids=["desktop", "phone"])
def test_a_document_that_changed_is_swapped(site, post, page, tmp_path, phone):  # noqa: F811
    cid = post(AT, "root", quote="number")
    post(3, "old one")
    reader = Reader(page, site, phone=phone)
    warm(page, NEWER)
    page.evaluate("window.samePage = true")
    where = "#new-comment"
    if phone:
        where = ".inline-comments"
    # A draft for a new comment, on the page as it was.
    page.evaluate("document.querySelector('#L%d').scrollIntoView({block: 'center'})" % AT)
    reader.select((AT, 0), (AT, 6))
    reader.settle()
    page.evaluate("document.querySelector('.comment-here').click()")
    fill(page, where, "draft")
    page.evaluate("document.querySelector('#L%d').scrollIntoView({block: 'center'})" % AT)
    scrolled = page.evaluate("scrollY")
    (tmp_path / "doc.md").write_text(NEWER)

    page.evaluate("document.querySelector('form[action=\"/comment/%d/resolve\"] button').click()"
                  % cid)
    wait(page, "document.querySelector('#source').textContent.includes('brand new line')")
    assert page.evaluate("[window.samePage, scrollY]") == [True, scrolled]
    assert page.evaluate("[window.rendered, window.diagrams]") == [1, True]
    assert page.evaluate(MESSAGE) is None
    assert page.evaluate(PANE) == ["Line 5", "old one"]
    assert reader.marked == ["L5:alpha beta gamma"]
    assert page.evaluate(DRAFT % where) == "draft"
    if phone:
        assert page.evaluate("document.querySelector('.inline-comments')"
                             ".previousElementSibling.id") == f"L{AT + 2}"
    # It is about the text it was written on, two lines further down now.
    page.click(where + " form.comment-form [type=submit]")
    wait(page, FORMS + " === 0")
    assert reader.marked == ["L5:alpha beta gamma", f"L{AT + 2}:filler"]


def test_a_changed_document_without_a_renderer(site, post, page, tmp_path):  # noqa: F811
    cid = post(3, "root")
    other = post(7, "second")
    post(AT, "third")
    Reader(page, site)
    page.evaluate("window.samePage = true")
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "draft")
    (tmp_path / "doc.md").write_text(NEWER)
    page.click(f'form[action="/comment/{cid}/resolve"] button')
    wait(page, MESSAGE)
    assert page.evaluate(MESSAGE) == "Saved. The document changed. Reload to see it."
    assert page.evaluate("window.samePage") is True
    assert page.evaluate(DRAFT % "#comment-list") == "draft"
    # With nothing to lose, the page loads again.
    page.click("#comment-list .cancel-btn")
    page.click(f'form[action="/comment/{other}/resolve"] button')
    wait_for_load(page, "document.querySelector('#comment-list h3')")
    assert page.evaluate(PANE) == [f"Line {AT + 2}", "third"]


def test_a_saved_comment_leaves_its_form_when_the_page_cannot_follow(site, post, page, tmp_path):  # noqa: F811
    """Its text must not look unsent, or it is posted twice."""
    post(3, "root")
    post(7, "second")
    Reader(page, site)
    page.evaluate("document.querySelectorAll('#comment-list .reply-btn').forEach((b) => b.click())")
    page.evaluate("document.querySelectorAll('textarea').forEach((t, n) => { t.value = 'r' + n; })")
    (tmp_path / "doc.md").write_text(NEWER)
    page.click("#comment-list form.comment-form [type=submit]")
    wait(page, MESSAGE)
    assert page.evaluate("Array.from(document.querySelectorAll('textarea'), (t) => t.value)"
                         ) == ["r1"]
    # The page still works: the switch draws the cards again, around the draft.
    page.evaluate("document.querySelector('#resolved-toggle').click()")
    assert page.evaluate("Array.from(document.querySelectorAll('textarea'), (t) => t.value)"
                         ) == ["r1"]


def test_a_comment_that_is_saved_cannot_be_posted_again(site, post, page, tmp_path):  # noqa: F811
    """The page can take a while to load again."""
    post(3, "root")
    Reader(page, site)
    page.click("#comment-list .reply-btn")
    fill(page, "#comment-list", "once")
    (tmp_path / "doc.md").write_text(NEWER)
    # The old page goes on until the new one arrives: note what it shows then.
    page.evaluate("""addEventListener("beforeunload", () => sessionStorage.setItem("could",
        !document.querySelector("form.comment-form [type=submit]").disabled))""")
    page.evaluate("window.samePage = true")
    page.click("#comment-list form.comment-form [type=submit]")
    wait_for_load(page, "document.querySelector('#comment-list h3')")
    assert page.evaluate("sessionStorage.getItem('could')") == "false"


def test_an_answer_for_another_file_is_dropped(site, post, page, tmp_path):  # noqa: F811
    cid = post(3, "root")
    (tmp_path / "other.md").write_text("# Other\n")
    Reader(page, site)
    warm(page, "# Other\n")
    page.evaluate("""(() => {
        const real = window.fetch;
        window.fetch = (url, how) => real(url, how).then((r) => how.method !== "POST" ? r
            : new Promise((ok) => { window.answer = () => ok(r); }));
    })()""")
    page.click(f'form[action="/comment/{cid}/resolve"] button')
    page.click('a.file-nav-link[data-path="other.md"]')
    wait(page, "window.answer && document.querySelectorAll('#source tr').length === 1")
    page.evaluate("window.answer(); new Promise((r) => setTimeout(r, 200))")
    assert page.evaluate("[document.querySelector('#resolved-toggle').hidden,"
                         " JSON.parse(document.querySelector('#current-path-data').textContent)]"
                         ) == [True, "other.md"]


def test_the_forms_work_without_the_script(site, post, page):  # noqa: F811
    cid = post(3, "root")
    page.goto(site + "/view?path=doc.md")
    page.evaluate("""window.addEventListener("submit", (e) => e.stopPropagation(), true);
        window.samePage = true""")
    page.click(f'form[action="/comment/{cid}/resolve"] button')
    wait_for_load(page, "document.querySelector('#comment-list').textContent")
    assert page.evaluate(PANE) == []
