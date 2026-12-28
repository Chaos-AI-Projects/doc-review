"""The version and the occurrence a comment form sends, in a real browser (DR-31)."""

import json
import time
import shutil

import pytest

from renderer import render_markdown_blocks
from test_resolved_browser import Page, page, site  # noqa: F401  (fixtures)
from view_specs import source_row_specs

pytestmark = pytest.mark.skipif(
    not shutil.which("chromium"), reason="needs chromium on PATH"
)

DOC = "# Title\n\nthe cat, *the* dog, the end\n"
OTHER = "# Other\n\nsee the page and the end\n"

# Select characters [from, to) of the text at `line`, and press Comment.
SELECT = """(async (line, from, to) => {
    const cell = document.querySelector(`#L${line} .line-content`);
    const at = (n) => {
        const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
        let node;
        while ((node = walker.nextNode()) && n > node.length) n -= node.length;
        return [node, n];
    };
    const sel = window.getSelection();
    sel.setBaseAndExtent(...at(%s), ...at(%s));
    // selectionchange is an event of its own, after this script.
    await new Promise((r) => setTimeout(r, 50));
    document.querySelector(".comment-here").click();
    const value = (name) =>
        document.querySelector(`#sidebar form [name="${name}"]`).value;
    return [value("quote"), value("quote_occurrence"), value("version")];
})(%d, %d, %d)"""


def _select(page, line, start, end):
    return page.evaluate(SELECT % ("from", "to", line, start, end))


def _submit(page, site, path):
    import httpx

    page.evaluate("""(() => {
        document.querySelector("#sidebar textarea").value = "b";
        document.querySelector("#sidebar form").requestSubmit();
    })()""")
    # Asked of the server, because the page loads again when the file changed.
    for _ in range(250):
        comments = httpx.get(site + "/api/comments", params={"path": path}).json()
        if comments:
            return comments[0]
        time.sleep(0.02)
    raise AssertionError("the comment never arrived")


@pytest.fixture
def docs(site, tmp_path):
    (tmp_path / "doc.md").write_text(DOC)
    (tmp_path / "other.md").write_text(OTHER)
    return tmp_path


def _version(site, path):
    import httpx

    return httpx.get(site + "/api/source", params={"path": path}).json()["version"]


def test_a_selection_sends_its_copy_and_the_version_on_screen(site, docs, page):
    version = _version(site, "doc.md")
    page.goto(site + "/view?path=doc.md")
    assert _select(page, 3, 0, 3) == ["the", "0", version]
    assert _select(page, 3, 9, 12) == ["the", "1", version]
    # Backwards, as a drag to the left makes it.
    assert _select(page, 3, 21, 18) == ["the", "2", version]
    # The Pyodide re-render replaces the cells, and the highlight splits the text.
    page.evaluate("""(() => {
        const cell = document.querySelector("#L3 .line-content");
        cell.innerHTML = cell.innerHTML.replace("cat", "<mark>cat</mark>");
    })()""")
    assert _select(page, 3, 18, 21) == ["the", "2", version]
    # The file changes under the open page.  The comment is on what he read.
    _select(page, 3, 18, 21)
    (docs / "doc.md").write_text("A new start.\n\n" + DOC)
    comment = _submit(page, site, "doc.md")
    assert comment["base_version"] == version
    assert (comment["range_start"], comment["range_end"]) == (29, 32)
    assert DOC[29:] == "the end\n"


def test_in_page_navigation_brings_the_new_version(site, docs, page):
    """The renderer here is a stub, so the swap runs without the CDN."""
    specs = source_row_specs(render_markdown_blocks(OTHER))
    page.goto(site + "/view?path=doc.md")
    page.evaluate("""window.docReviewRenderer = {
        renderBlocks: () => [], sourceRowSpecs: () => %s, tocItemSpecs: () => [],
        headerFields: () => ({formFileId: "f", formPath: "other.md"}),
        presentationSpecs: () => ({available: false, slides: []}),
    }""" % json.dumps(specs))
    page.click('a.file-nav-link[data-path="other.md"]')
    page.evaluate("""new Promise((done) => { const wait = () =>
        document.querySelector("#L3").textContent.includes("page") ? done() : setTimeout(wait, 20);
        wait(); })""")
    version = _version(site, "other.md")
    assert _select(page, 3, 17, 20) == ["the", "1", version]
    comment = _submit(page, site, "other.md")
    assert comment["base_version"] == version
    assert OTHER[comment["range_start"]:] == "the end\n"


def test_a_phone_sends_the_copy_too(site, docs, page):
    page.goto(site + "/view?path=doc.md")
    page.send("Emulation.setDeviceMetricsOverride", {
        "width": 400, "height": 800, "deviceScaleFactor": 1, "mobile": False,
    })
    page.goto(site + "/view?path=doc.md")
    page.evaluate("""document.body.id = "sidebar" """)
    assert _select(page, 3, 9, 12)[:2] == ["the", "1"]
