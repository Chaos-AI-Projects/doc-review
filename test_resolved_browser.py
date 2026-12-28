"""Hiding resolved comments, in a real browser (DR-29).

test_resolved_switch.js covers which comments show.  This drives app.js and the
page against a running server, and is skipped where no Chromium is on PATH.
"""

import json
import shutil
import socket
import threading
import time

import pytest
import uvicorn

from fit_check import Browser
from renderer import render_markdown_blocks
from server import app, configure
from test_server import _forget_ranges
from view_specs import source_row_specs

pytestmark = pytest.mark.skipif(
    not shutil.which("chromium"), reason="needs chromium on PATH"
)

DOC = (
    "# Title\n\nalpha beta gamma\n\ndelta epsilon zeta\n\neta theta iota\n\n"
    "a block that will be deleted\n"
)
OTHER = "# Other\n\nkappa lambda mu\n\nnu xi omicron\n"

# What the reader sees: the pane, highlighted quotes, the detached section and the
# switch.  A block with comments has no mark of its own (DR-40).
SEEN = """(() => {
    const all = (sel, f) => Array.from(document.querySelectorAll(sel), f);
    const button = document.getElementById("resolved-toggle");
    return {
        blocks: all(".has-comments, .marker-btn", (el) => el.className),
        pane: all("#comment-list h3, #comment-list .comment-body", (el) => el.textContent),
        quotes: all("#source mark.comment-quote", (m) => m.textContent),
        detached: all("#detached-comments .comment-body", (b) => b.textContent),
        switch: getComputedStyle(button).display === "none" ? null : button.textContent.trim(),
    };
})()"""

CARDS = """Array.from(document.querySelectorAll("%s .comment-card"), (c) =>
    c.querySelector(".comment-body").textContent + (c.matches(".reply") ? " (indented)" : ""))"""

# A handler that throws after its work is done looks right on the page.  The
# storage of the tab outlives a navigation.
KEEP_ERRORS = """addEventListener("error", (e) => sessionStorage.setItem("uncaught",
    (sessionStorage.getItem("uncaught") || "") + e.message + "\\n"))"""


@pytest.fixture
def site(tmp_path):
    (tmp_path / "doc.md").write_text(DOC)
    (tmp_path / "other.md").write_text(OTHER)
    configure(str(tmp_path), tmp_path / "comments.db")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield "http://127.0.0.1:%d" % sock.getsockname()[1]
    server.should_exit = True
    thread.join()


class Page(Browser):
    def goto(self, url):
        if not self._session:
            self.open(url)
            # The page must work before, and without, the CDN renderer.
            self.send("Network.enable")
            self.send("Network.setBlockedURLs", {"urls": ["*cdn.jsdelivr.net*"]})
            self.send("Page.enable")
            self.send("Page.addScriptToEvaluateOnNewDocument", {"source": KEEP_ERRORS})
        # Before the navigation: its load event can arrive with its reply.
        self._events.clear()
        self.send("Page.navigate", {"url": url})
        self.wait_event("Page.loadEventFired", time.monotonic() + self.timeout)

    @property
    def errors(self):
        """What the page threw and nothing caught, in every document so far."""
        return self.evaluate("sessionStorage.getItem('uncaught')") if self._session else None

    def seen(self):
        return self.evaluate(SEEN)

    def click(self, selector):
        self.evaluate("document.querySelector(%s).click()" % json.dumps(selector))

    def submit(self, form):
        """Post a comment form, and wait until the page has drawn the answer."""
        assert self.evaluate("""new Promise((done) => {
            const form = document.querySelector(%s);
            let tries = 250;
            const look = () => !form.isConnected ? done(true)
                : tries-- ? setTimeout(look, 20) : done(false);
            form.requestSubmit();
            look();
        })""" % json.dumps(form)), "the form is still there"

    def cards(self, where):
        return self.evaluate(CARDS % where)


@pytest.fixture
def page(monkeypatch):
    # The overlord container exports a library path built against another glibc,
    # and Chromium cannot start with it.
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    with Page(shutil.which("chromium"), 60) as browser:
        yield browser
        assert browser.errors is None


@pytest.fixture
def review(site, tmp_path):
    """Every place a comment is drawn, holding resolved and open ones."""
    import httpx

    def post(line, body, path="doc.md", quote=None):
        resp = httpx.post(site + "/api/comments", json={
            "file_id": "f", "path": path, "line_start": line, "line_end": line,
            "body": body, "quote": quote,
        })
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    def resolve(cid, path="doc.md"):
        httpx.post(f"{site}/comment/{cid}/resolve", data={"path": path})

    # Line 3: a resolved root with an open reply.  Line 5: all resolved.
    # Line 7: nothing.  Line 9: detached below, one settled and one not.
    resolve(post(3, "root done", quote="alpha"))
    post(3, "reply open", quote="gamma")
    resolve(post(5, "all done", quote="epsilon"))
    resolve(post(9, "gone done"))
    post(9, "gone open")
    resolve(post(3, "other done", path="other.md", quote="lambda"), "other.md")
    post(5, "other open", path="other.md")
    _forget_ranges(tmp_path / "comments.db")  # so that what is gone detaches
    (tmp_path / "doc.md").write_text(DOC.replace("a block that will be deleted\n", ""))
    return site


HIDDEN = {
    "blocks": [], "pane": ["Line 3", "reply open"], "quotes": ["gamma"],
    "detached": ["gone open"], "switch": "Show resolved (3)",
}
SHOWN = {
    "blocks": [], "pane": ["Line 3", "root done", "reply open", "Line 5", "all done"],
    "quotes": ["alpha", "gamma", "epsilon"],
    "detached": ["gone done", "gone open"], "switch": "Show resolved (3)",
}


def test_the_switch_hides_and_shows_every_trace(review, page):
    page.goto(review + "/view?path=doc.md")
    assert page.seen() == HIDDEN
    page.click("#resolved-toggle")
    assert page.seen() == SHOWN
    # The Pyodide re-render replaces the cells and asks for the marks again.
    page.evaluate("""document.querySelectorAll("mark").forEach((m) => m.replaceWith(m.textContent));
                     window.docReviewMarkQuotes()""")
    assert page.seen() == SHOWN
    # Remembered by the browser, for the next page.
    page.goto(review + "/view?path=doc.md")
    assert page.seen() == SHOWN
    page.click("#resolved-toggle")
    assert page.seen() == HIDDEN


def test_the_open_pane_follows_the_switch_and_keeps_the_draft(review, page):
    page.goto(review + "/view?path=doc.md")
    # Its root is hidden, so the reply is not indented under it.
    assert page.cards("#sidebar") == ["reply open"]
    page.click("#sidebar .reply-btn")
    page.evaluate("document.querySelector('#sidebar textarea').value = 'half a thought'")
    page.click("#resolved-toggle")
    assert page.cards("#sidebar") == ["root done", "reply open (indented)", "all done"]
    assert page.evaluate("document.querySelector('#sidebar textarea').value") == "half a thought"
    page.click("#resolved-toggle")
    assert page.cards("#sidebar") == ["reply open"]


def test_an_open_detached_reply_form_survives_the_switch(review, page):
    page.goto(review + "/view?path=doc.md")
    page.click("#detached-comments .reply-btn")
    page.evaluate("document.querySelector('#detached-comments textarea').value = 'draft'")
    where = """(() => {
        const form = document.querySelector("#detached-comments form.comment-form");
        const card = form.previousElementSibling;
        return [form.querySelector("textarea").value,
                card && card.querySelector(".comment-body").textContent];
    })()"""
    assert page.evaluate(where) == ["draft", "gone open"]
    page.click("#resolved-toggle")
    assert page.evaluate(where) == ["draft", "gone open"]
    # Answering a resolved comment, then hiding it, must not cost the text.
    page.evaluate("document.querySelector('#detached-comments form').remove()")
    page.click("#detached-comments .reply-btn")
    page.evaluate("document.querySelector('#detached-comments textarea').value = 'second'")
    assert page.evaluate(where) == ["second", "gone done"]
    page.click("#resolved-toggle")
    assert page.evaluate(where)[0] == "second"


def test_a_phone_panel_follows_the_switch(review, page):
    page.goto(review + "/view?path=doc.md")
    page.send("Emulation.setDeviceMetricsOverride", {
        "width": 400, "height": 800, "deviceScaleFactor": 1, "mobile": False,
    })
    page.goto(review + "/view?path=doc.md")
    page.click("#L3 mark")
    assert page.cards(".inline-comments") == ["reply open"]
    page.click("#resolved-toggle")
    assert page.cards(".inline-comments") == ["root done", "reply open (indented)"]


def test_a_soft_swap_keeps_the_choice_and_counts_the_new_file(review, page):
    """The renderer here is a stub, so the swap runs without the CDN."""
    specs = source_row_specs(render_markdown_blocks(OTHER))
    page.goto(review + "/view?path=doc.md")
    page.evaluate("""window.docReviewRenderer = {
        renderBlocks: () => [], sourceRowSpecs: () => %s, tocItemSpecs: () => [],
        headerFields: () => ({}), presentationSpecs: () => ({available: false, slides: []}),
    }""" % json.dumps(specs))
    page.click('a.file-nav-link[data-path="other.md"]')
    page.evaluate("""new Promise((done) => { const wait = () =>
        document.querySelectorAll("#source tr").length === 3 ? done() : setTimeout(wait, 20);
        wait(); })""")
    hidden = {"blocks": [], "pane": ["Line 5", "other open"], "quotes": ["nu xi omicron"],
              "detached": [], "switch": "Show resolved (1)"}
    assert page.seen() == hidden
    page.click("#resolved-toggle")
    assert page.seen() == {
        **hidden, "pane": ["Line 3", "other done", "Line 5", "other open"],
        "quotes": ["lambda", "nu xi omicron"],
    }
    # Resolving from here answers for the file swapped in.
    assert page.evaluate(
        "document.querySelector('#sidebar .comment-actions [name=path]').value"
    ) == "other.md"


def test_a_document_with_nothing_resolved_has_no_switch(site, page):
    page.goto(site + "/view?path=doc.md")
    assert page.seen()["switch"] is None
