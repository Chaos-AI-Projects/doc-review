"""What the page highlights for a comment, in a real browser (DR-34).

TestMarks in test_server.py covers what the server names, and test_quote_mark.js
how a text is found.  This checks that the reader sees it, after real edits.
"""

import shutil

import pytest

from test_resolved_browser import Page, page, site  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(
    not shutil.which("chromium"), reason="needs chromium on PATH"
)

BEFORE = """# Title

The agent wrote **two posts** in May, and it sent both of them to him.

Every word of this paragraph will go away soon.

the cat, the dog, the end

- first item here
- second item here
"""
AFTER = """# Title

In spring the agent wrote **two posts** in May.

Then it sent both of them to somebody.

the cat, the dog, the end

- first item here
- second item here
"""

# Each highlight and gap, in page order: its row, and its text or what is before it.
DRAWN = """Array.from(document.querySelectorAll("#source mark.comment-quote, #source .comment-gap"), (el) => {
    const row = el.closest("tr");
    if (el.matches("mark")) return row.id + ":" + el.textContent;
    const before = document.createRange();
    before.setStart(row.querySelector(".line-content"), 0);
    before.setEndBefore(el);
    const box = el.getBoundingClientRect();
    return row.id + ":" + before.toString().trim() + "|" + (box.width > 0 && box.height > 8 ? "" : "hidden");
})"""


@pytest.fixture
def post(site, tmp_path):
    import httpx

    (tmp_path / "doc.md").write_text(BEFORE)

    def post(line, **over):
        resp = httpx.post(site + "/api/comments", json={
            "file_id": "f", "path": "doc.md", "line_start": line, "line_end": line,
            "body": "b", **over,
        })
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    return post


def test_the_pieces_that_are_left_and_the_place_of_what_is_gone(site, page, post, tmp_path):
    import httpx

    pieces = post(3)
    gone = post(5)
    post(7, quote="the", quote_occurrence=1)
    page.goto(site + "/view?path=doc.md")
    assert page.evaluate(DRAWN) == [
        "L3:The agent wrote ", "L3:two posts", "L3: in May, and it sent both of them to him",
        "L5:Every word of this paragraph will go away soon", "L7:the"]
    (tmp_path / "doc.md").write_text(AFTER)
    page.goto(site + "/view?path=doc.md")
    drawn = [
        "L3:agent wrote ", "L3:two posts", "L3: in May",
        "L5:it sent both of them to", "L5:Then it sent both of them to|",
        "L7:the",
    ]
    assert page.evaluate(DRAWN) == drawn
    # The second "the", not the first.
    assert page.evaluate(
        "document.querySelector('#L7 mark').previousSibling.data") == "the cat, "
    # The words are as they were, so a new selection is counted as before.
    assert page.evaluate(
        "document.querySelector('#L3 .line-content').textContent.trim()"
    ) == "In spring the agent wrote two posts in May."

    # The Pyodide re-render asks for them again.
    page.evaluate("window.docReviewMarkQuotes()")
    assert page.evaluate(DRAWN) == drawn

    # A resolved comment shows neither, until the reader asks for it.
    for cid in (pieces, gone):
        httpx.post(f"{site}/comment/{cid}/resolve", data={"path": "doc.md"})
    page.goto(site + "/view?path=doc.md")
    assert page.evaluate(DRAWN) == ["L7:the"]
    page.click("#resolved-toggle")
    assert page.evaluate(DRAWN) == drawn
    page.click("#resolved-toggle")
    assert page.evaluate(DRAWN) == ["L7:the"]


def test_a_gap_does_not_move_the_text(site, page, post, tmp_path):
    """In a list, and before all the text there is."""
    post(3)
    post(9)
    (tmp_path / "doc.md").write_text("- new item\n- other item\n")
    height = "document.querySelector('#L1').getBoundingClientRect().height"
    page.goto(site + "/view?path=doc.md")
    assert page.evaluate(DRAWN) == ["L1:|"]
    with_gap = page.evaluate(height)
    page.evaluate("document.querySelector('.comment-gap').remove()")
    assert page.evaluate(height) == with_gap
