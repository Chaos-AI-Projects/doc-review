"""Comments on deleted text, in a real browser (DR-33).

test_comment_card.js covers the card's markup.  This answers one from the pane.
"""

import shutil
import time

import pytest

from test_resolved_browser import Page, page, site  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(
    not shutil.which("chromium"), reason="needs chromium on PATH"
)

BEFORE = "# Title\n\nalpha beta gamma delta\n\nthe lost beta words\n\nepsilon\n"
AFTER = "# Title\n\nalpha beta gamma delta\n\nepsilon\n"

# The open reply form: its text, the comment it sits under, and what it sends.
REPLY_FORM = """(() => {
    const form = document.querySelector("%s .block-cards form.comment-form");
    const card = form.previousElementSibling;
    const value = (name) => form.querySelector(`[name="${name}"]`).value;
    return [form.querySelector("textarea").value,
            card && card.querySelector(".comment-body").textContent,
            value("line_start"), value("line_end")];
})()"""


@pytest.fixture
def deleted(site, tmp_path):
    """Line 3 shows a comment of its own and two on text that followed it."""
    import httpx

    def post(line, body, **over):
        resp = httpx.post(site + "/api/comments", json={
            "file_id": "f", "path": "doc.md", "line_start": line, "line_end": line,
            "body": body, **over,
        })
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    (tmp_path / "doc.md").write_text(BEFORE)
    first = post(5, "lost one", quote="beta")
    post(5, "lost two")
    post(3, "still here")
    httpx.post(f"{site}/comment/{first}/resolve", data={"path": "doc.md"})
    (tmp_path / "doc.md").write_text(AFTER)
    return site


def test_its_quote_is_not_marked_in_the_block_it_is_drawn_on(deleted, page):
    page.goto(deleted + "/view?path=doc.md")
    page.click("#resolved-toggle")
    seen = page.seen()
    assert seen["pane"] == ["Line 3", "lost one", "lost two", "still here"]
    assert (seen["detached"], seen["quotes"]) == ([], ["alpha beta gamma delta"])


@pytest.mark.parametrize("phone", [False, True])
def test_it_is_answered_from_its_card(deleted, page, phone):
    import httpx

    pane = ".inline-comments" if phone else "#sidebar"
    page.goto(deleted + "/view?path=doc.md")
    if phone:
        page.send("Emulation.setDeviceMetricsOverride", {
            "width": 400, "height": 800, "deviceScaleFactor": 1, "mobile": False,
        })
        page.goto(deleted + "/view?path=doc.md")
    page.click("#resolved-toggle")
    if phone:
        page.click("#L3 mark")
    assert page.cards(pane) == ["lost one", "lost two (indented)", "still here"]
    # Opening a second form replaces the first.
    page.click(pane + " .reply-btn")
    page.evaluate(f"document.querySelectorAll('{pane} .reply-btn')[1].click()")
    assert page.evaluate(f"document.querySelectorAll('{pane} form.comment-form').length") == 1
    page.evaluate(f"document.querySelector('{pane} .block-cards textarea').value = 'draft'")
    assert page.evaluate(REPLY_FORM % pane) == ["draft", "lost two", "3", "3"]

    # The switch redraws the cards and keeps the draft where it was.
    page.click("#resolved-toggle")
    assert page.cards(pane) == ["lost two", "still here"]
    assert page.evaluate(REPLY_FORM % pane) == ["draft", "lost two", "3", "3"]

    page._events.clear()
    page.evaluate(f"document.querySelector('{pane} .block-cards form.comment-form').requestSubmit()")
    page.wait_event("Page.loadEventFired", time.monotonic() + page.timeout)
    assert page.evaluate("location.hash") == "#L3", "back at the block, not at the top"
    listed = httpx.get(deleted + "/api/comments", params={"path": "doc.md"}).json()
    answer = next(c for c in listed if c["body"] == "draft")
    parent = next(c for c in listed if c["body"] == "lost two")
    assert (answer["parent_id"], answer["deleted"]) == (parent["id"], True)
