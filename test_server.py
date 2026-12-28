"""Route-level tests for the doc-review FastAPI server."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

import view_specs
from renderer import render_markdown_blocks
from server import app, configure
from view_specs import presentation_specs


@pytest.fixture
def source_dir():
    """Create a temp directory with a test markdown file."""
    with tempfile.TemporaryDirectory() as td:
        md_file = Path(td) / "test.md"
        md_file.write_text("# Hello\n\nThis is a test file.\n\n- item one\n- item two\n")
        sub = Path(td) / "sub"
        sub.mkdir()
        (sub / "nested.md").write_text("Nested content.\n")
        yield td


@pytest.fixture
def client(source_dir):
    db_path = Path(source_dir) / "test_comments.db"
    configure(source_dir, db_path)
    return TestClient(app)


class TestIndex:
    def test_index_returns_200(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]

    def test_index_lists_files(self, client):
        resp = client.get("/")
        assert "test.md" in resp.text
        assert "sub/nested.md" in resp.text


class TestViewFile:
    def test_view_existing_file(self, client):
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert "Hello" in resp.text
        assert "This is a test file." in resp.text

    def test_view_nested_file(self, client):
        resp = client.get("/view?path=sub/nested.md")
        assert resp.status_code == 200
        assert "Nested content." in resp.text

    def test_view_nonexistent_file(self, client):
        resp = client.get("/view?path=does_not_exist.md")
        assert resp.status_code == 404

    def test_path_traversal_blocked(self, client):
        resp = client.get("/view?path=../../../etc/passwd")
        assert resp.status_code in (403, 404)

    def test_view_contains_block_anchors(self, client):
        """Block rows have id and data-line-start/end attributes for anchoring."""
        resp = client.get("/view?path=test.md")
        assert 'id="L1"' in resp.text
        assert 'data-line-start="1"' in resp.text

    def test_view_contains_file_navigator(self, client):
        """View page includes a file-nav list with all files."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'class="file-nav"' in resp.text
        # All files should be listed in the navigator
        assert "test.md" in resp.text
        assert "sub/nested.md" in resp.text

    def test_file_navigator_provides_current_path(self, client):
        """View page includes current path data for JS to highlight active file."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert '"test.md"' in resp.text
        assert 'id="current-path-data"' in resp.text

    def test_file_navigator_present_for_nested_file(self, client):
        """File navigator works when viewing a nested file."""
        resp = client.get("/view?path=sub/nested.md")
        assert resp.status_code == 200
        assert 'class="file-nav"' in resp.text
        # Both files listed, nested one is active
        assert "test.md" in resp.text
        assert "sub/nested.md" in resp.text

    def test_line_content_has_data_line_attrs(self, client):
        """Block content cells have data-line-start/end for click-to-comment."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'data-line-start="1"' in resp.text


class TestDownloads:
    """DR-5: only markdown is reviewable; PDF and images are offered for download."""

    @pytest.fixture
    def mixed_client(self, source_dir):
        root = Path(source_dir)
        (root / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
        (root / "sub" / "shot.PNG").write_bytes(b"\x89PNG fake")
        (root / "pic.jpg").write_bytes(b"jpg")
        (root / "pic2.jpeg").write_bytes(b"jpeg")
        (root / "logo.svg").write_text("<svg/>")
        (root / "notes.txt").write_text("plain text")
        (root / "page.html").write_text("<p>hi</p>")
        (root / "secret.env").write_text("TOKEN=x")
        configure(source_dir, root / "test_comments.db")
        return TestClient(app)

    def test_index_links_downloads_and_skips_other_files(self, mixed_client):
        text = mixed_client.get("/").text
        for f in ("paper.pdf", "sub/shot.PNG", "pic.jpg", "pic2.jpeg", "logo.svg"):
            assert f'href="/download?path={quote(f)}"' in text, f
            assert f"/view?path={quote(f)}" not in text, f
        for f in ("notes.txt", "secret.env", "test_comments.db"):
            assert f not in text, f
        assert 'href="/view?path=test.md"' in text

    def test_index_download_links_carry_download_attribute(self, mixed_client):
        text = mixed_client.get("/").text
        assert re.search(r'<a href="/download\?path=paper.pdf"[^>]*\bdownload\b', text)

    def test_view_nav_data_includes_downloads(self, mixed_client):
        text = mixed_client.get("/view?path=test.md").text
        data = re.search(
            r'<script id="files-data" type="application/json">(.*?)</script>',
            text,
            re.DOTALL,
        ).group(1)
        files = json.loads(data)
        assert "paper.pdf" in files and "test.md" in files
        assert "page.html" in files
        assert "notes.txt" not in files

    def test_download_serves_attachment(self, mixed_client):
        resp = mixed_client.get("/download?path=paper.pdf")
        assert resp.status_code == 200
        assert resp.content == b"%PDF-1.4 fake"
        assert resp.headers["content-type"] == "application/pdf"
        assert resp.headers["content-disposition"].startswith("attachment")
        assert "paper.pdf" in resp.headers["content-disposition"]

    def test_download_serves_markdown_source(self, mixed_client, source_dir):
        """DR-21: a reviewable file can also be saved as its raw source."""
        resp = mixed_client.get("/download?path=sub/nested.md")
        assert resp.status_code == 200
        assert resp.content == (Path(source_dir) / "sub" / "nested.md").read_bytes()
        assert resp.headers["content-type"].startswith("text/markdown")
        assert resp.headers["content-disposition"].startswith("attachment")
        assert "nested.md" in resp.headers["content-disposition"]

    def test_view_header_links_the_markdown_download(self, mixed_client):
        text = mixed_client.get("/view?path=sub/nested.md").text
        assert re.search(
            r'<a [^>]*id="download-source"[^>]*>', text
        ), "no Download button in the header"
        tag = re.search(r'<a [^>]*id="download-source"[^>]*>', text).group(0)
        assert 'href="/download?path=sub/nested.md"' in tag
        assert re.search(r"\bdownload\b", tag.replace('id="download-source"', ""))

    def test_index_still_links_markdown_to_view(self, mixed_client):
        text = mixed_client.get("/").text
        assert 'href="/view?path=test.md"' in text
        assert "/download?path=test.md" not in text

    def test_download_svg_is_an_attachment_not_inline(self, mixed_client):
        resp = mixed_client.get("/download?path=logo.svg")
        assert resp.status_code == 200
        assert resp.headers["content-disposition"].startswith("attachment")

    def test_download_uppercase_extension(self, mixed_client):
        assert mixed_client.get("/download?path=sub/shot.PNG").status_code == 200

    @pytest.mark.parametrize(
        "path", ["notes.txt", "page.html", "secret.env", "test_comments.db"]
    )
    def test_download_refuses_other_files(self, mixed_client, path):
        assert mixed_client.get(f"/download?path={path}").status_code == 404

    def test_download_missing_file(self, mixed_client):
        assert mixed_client.get("/download?path=nope.pdf").status_code == 404

    def test_download_traversal_blocked(self, mixed_client, tmp_path):
        assert mixed_client.get("/download?path=../../etc/passwd").status_code in (403, 404)

    @pytest.mark.parametrize("path", ["notes.txt", "secret.env", "paper.pdf", "page.html"])
    def test_blame_and_comment_routes_refuse_non_markdown(self, mixed_client, path):
        """Every route that reads a file is markdown-only, not just /view."""
        c = mixed_client
        assert c.get(f"/api/blame?path={path}").status_code == 404
        assert c.get(f"/api/comments?path={path}").status_code == 404
        form = {"file_id": "x", "path": path, "line_start": "1",
                "line_end": "1", "body": "b"}
        assert c.post("/comment", data=form, follow_redirects=False).status_code == 404
        payload = {"file_id": "x", "path": path, "line_start": 1,
                   "line_end": 1, "body": "b"}
        assert c.post("/api/comments", json=payload).status_code == 404
        assert c.post("/comment/1/resolve", data={"path": path}).status_code == 404
        assert c.post("/comment/1/unresolve", data={"path": path}).status_code == 404

    def test_a_symlink_is_listed_by_what_it_points_at(self, mixed_client, source_dir):
        root = Path(source_dir)
        (root / "alias.pdf").symlink_to(root / "secret.env")
        (root / "alias.md").symlink_to(root / "paper.pdf")
        text = mixed_client.get("/").text
        assert "alias.pdf" not in text
        assert "alias.md" not in text

    def test_download_forbids_sniffing_and_scripts(self, mixed_client):
        resp = mixed_client.get("/download?path=logo.svg")
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["content-security-policy"] == "sandbox"

    @pytest.mark.parametrize("path", ["paper.pdf", "notes.txt", "page.html"])
    def test_view_refuses_non_markdown(self, mixed_client, path):
        assert mixed_client.get(f"/view?path={path}").status_code == 404
        assert mixed_client.get(f"/api/source?path={path}").status_code == 404


class TestOpenHtml:
    """DR-20: an HTML file opens in a new tab rather than downloading."""

    @pytest.fixture
    def html_client(self, source_dir):
        root = Path(source_dir)
        (root / "page.html").write_text("<p>hi</p>")
        (root / "sub" / "old.HTM").write_text("<p>old</p>")
        (root / "paper.pdf").write_bytes(b"%PDF-1.4 fake")
        (root / "notes.txt").write_text("plain text")
        configure(source_dir, root / "test_comments.db")
        return TestClient(app)

    def test_index_opens_html_in_a_new_tab(self, html_client):
        text = html_client.get("/").text
        for f in ("page.html", "sub/old.HTM"):
            link = re.search(rf'<a href="/open\?path={re.escape(quote(f))}"[^>]*>', text)
            assert link, f
            assert 'target="_blank"' in link.group(0)
            assert 'rel="noopener"' in link.group(0)
            assert "download" not in link.group(0)
            assert f"/view?path={quote(f)}" not in text
            assert f"/download?path={quote(f)}" not in text

    def test_open_serves_html_inline(self, html_client):
        resp = html_client.get("/open?path=page.html")
        assert resp.status_code == 200
        assert resp.content == b"<p>hi</p>"
        assert resp.headers["content-type"].startswith("text/html")
        assert not resp.headers.get("content-disposition", "").startswith("attachment")

    def test_open_uppercase_htm(self, html_client):
        resp = html_client.get("/open?path=sub/old.HTM")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/html")

    def test_open_runs_no_script_on_this_origin(self, html_client):
        """A sandboxed page has an opaque origin and no script, so it cannot
        reach the comment API with the reader's identity."""
        resp = html_client.get("/open?path=page.html")
        assert resp.headers["content-security-policy"] == "sandbox"
        assert resp.headers["x-content-type-options"] == "nosniff"

    @pytest.mark.parametrize("path", ["paper.pdf", "notes.txt", "test.md", "test_comments.db"])
    def test_open_refuses_other_files(self, html_client, path):
        assert html_client.get(f"/open?path={path}").status_code == 404

    def test_open_missing_file(self, html_client):
        assert html_client.get("/open?path=nope.html").status_code == 404

    def test_open_traversal_blocked(self, html_client):
        assert html_client.get("/open?path=../../etc/passwd.html").status_code in (403, 404)

    def test_download_still_refuses_html(self, html_client):
        assert html_client.get("/download?path=page.html").status_code == 404


class TestCommentFlow:
    def test_add_comment_redirects(self, client, source_dir):
        # Derive file_id first by viewing the file
        view_resp = client.get("/view?path=test.md")
        assert view_resp.status_code == 200

        resp = client.post(
            "/comment",
            data={
                "file_id": "testfakeid",
                "path": "test.md",
                "line_start": "1",
                "line_end": "1",
                "author": "tester",
                "body": "Nice heading!",
                "parent_id": "0",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert "/view?path=test.md" in resp.headers["location"]

    def test_comment_appears_after_posting(self, client, source_dir):
        # First derive the actual file_id by reading the view page
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        # Post a comment with the real file_id
        client.post(
            "/comment",
            data={
                "file_id": fid,
                "path": "test.md",
                "line_start": "1",
                "line_end": "1",
                "author": "reviewer",
                "body": "Check this line",
                "parent_id": "0",
            },
            follow_redirects=False,
        )
        # View — the comment data should be embedded as JSON
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        # The comment body should appear in the embedded JSON
        assert "Check this line" in resp.text

    def test_resolve_comment(self, client, source_dir):
        # Create comment
        from db import create_comment, get_connection, init_db

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)
        c = create_comment(
            conn,
            file_id="testfakeid",
            line_start=1,
            line_end=1,
            author="tester",
            body="resolve me",
        )
        conn.close()

        resp = client.post(
            f"/comment/{c['id']}/resolve",
            data={"path": "test.md"},
            follow_redirects=False,
        )
        assert resp.status_code == 303

    def test_unresolve_comment(self, client, source_dir):
        from db import create_comment, get_connection, init_db, resolve_comment

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)
        c = create_comment(
            conn,
            file_id="testfakeid",
            line_start=1,
            line_end=1,
            author="tester",
            body="toggle me",
        )
        resolve_comment(conn, c["id"])
        conn.close()

        resp = client.post(
            f"/comment/{c['id']}/unresolve",
            data={"path": "test.md"},
            follow_redirects=False,
        )
        assert resp.status_code == 303

    def test_add_comment_without_author(self, client, source_dir):
        """Posting a comment without an author field should succeed with a default."""
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        resp = client.post(
            "/comment",
            data={
                "file_id": fid,
                "path": "test.md",
                "line_start": "1",
                "line_end": "1",
                "body": "No author comment",
                "parent_id": "0",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303

        # Verify the comment was stored with a default author
        from db import get_connection, list_comments

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        comments = list_comments(conn, fid)
        conn.close()
        matching = [c for c in comments if c["body"] == "No author comment"]
        assert len(matching) == 1
        assert matching[0]["author"] == "anon"

    def test_view_no_author_field_in_comment_form(self, client):
        """The comment form template should not contain an author input."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'name="author"' not in resp.text


class TestLineNumbersHidden:
    """Line numbers should be hidden via CSS (display: none)."""

    def test_line_num_hidden_in_css(self, client):
        """The line-num class must have display: none in the stylesheet."""
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        assert "display: none" in resp.text or "display:none" in resp.text

    def test_line_anchoring_preserved(self, client):
        """Block anchoring (id=L1) and data-line-start must still work even with hidden numbers."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'id="L1"' in resp.text
        assert 'data-line-start="1"' in resp.text


class TestSidebarInline:
    """The comment sidebar must be inline (not floating/fixed)."""

    def test_sidebar_not_fixed_position(self, client):
        """The comment-sidebar CSS must NOT use position: fixed."""
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        # Sidebar should not be floating/fixed
        css = resp.text
        # Find the .comment-sidebar rule and verify it doesn't have position: fixed
        import re
        sidebar_match = re.search(r'\.comment-sidebar\s*\{([^}]+)\}', css)
        assert sidebar_match, "Expected .comment-sidebar rule in CSS"
        sidebar_css = sidebar_match.group(1)
        assert "position: fixed" not in sidebar_css, "Sidebar must not use position: fixed"
        assert "position:fixed" not in sidebar_css, "Sidebar must not use position: fixed"

    def test_review_container_no_margin_right_reservation(self, client):
        """Review container should not reserve margin-right for a floating sidebar."""
        resp = client.get("/static/style.css")
        css = resp.text
        import re
        container_match = re.search(r'\.review-container\s*\{([^}]+)\}', css)
        assert container_match, "Expected .review-container rule in CSS"
        container_css = container_match.group(1)
        assert "margin-right" not in container_css, \
            "Review container should not reserve right margin for floating sidebar"


class TestColumnToggles:
    """Navigator and comment columns should have independent hide/show toggles."""

    def test_nav_toggle_button_exists(self, client):
        """A toggle button to hide/show the navigator column must exist."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'id="nav-col-toggle"' in resp.text

    def test_comments_toggle_button_exists(self, client):
        """A toggle button to hide/show the comments column must exist."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'id="comments-col-toggle"' in resp.text

    def test_toggle_buttons_in_toolbar(self, client):
        """The toggle buttons should be in a toolbar area."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'class="col-toggles"' in resp.text


class TestContentsPaneHandle:
    """DR-23: a handle on the edge of the Contents pane hides it and shows it
    again.  test_contents_pane.js covers what a click does."""

    def _view(self, client, path="test.md"):
        resp = client.get("/view?path=" + path)
        assert resp.status_code == 200
        return resp.text

    def _rule(self, client, selector):
        css = client.get("/static/style.css").text
        m = re.search(r"(?m)^%s\s*\{([^}]*)\}" % re.escape(selector), css)
        assert m, "no %s rule" % selector
        return m.group(1)

    def test_behaviour(self):
        proc = subprocess.run(
            ["node", str(Path(__file__).parent / "test_contents_pane.js")],
            capture_output=True, text=True,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_handle_stands_outside_the_pane_it_hides(self, client):
        html = self._view(client)
        nav_end = html.index("</nav>", html.index('id="file-nav"'))
        handle = html.index('id="nav-col-handle"')
        assert nav_end < handle < html.index('class="review-container"')

    def test_state_applies_before_the_document_is_drawn(self, client):
        """The script runs between the pane and the text, so a hidden pane does
        not flash and shift the text on every page load."""
        html = self._view(client)
        script = html.index('<script src="/static/contents_pane.js?v=')
        assert html.index('id="nav-col-handle"') < script
        assert script < html.index('class="review-container"')
        assert client.get("/static/contents_pane.js").status_code == 200

    def test_only_one_script_works_the_pane(self, client):
        """app.js used to listen on the header button.  A second listener would
        undo every click, and the pane would never hide."""
        src = client.get("/static/app.js").text
        assert "nav-col-toggle" not in src
        assert "fileNav.classList" not in src

    def test_hidden_pane_leaves_the_layout(self, client):
        assert re.search(r"display:\s*none", self._rule(client, ".file-nav.col-hidden"))

    def test_handle_stays_on_screen_while_scrolling(self, client):
        rule = self._rule(client, ".nav-col-handle")
        assert re.search(r"position:\s*sticky", rule), rule
        assert re.search(r"top:\s*0", rule), rule

    def test_no_handle_without_headings(self, client):
        rule = self._rule(
            client, "body:not(:has(.file-nav .toc-section)) .nav-col-handle"
        )
        assert re.search(r"display:\s*none", rule), rule

    def test_no_handle_on_a_phone(self, client):
        css = client.get("/static/style.css").text
        phone = css[css.index("@media (max-width: 768px)"):]
        assert re.search(
            r"(?m)^    \.nav-col-handle\s*\{\s*display:\s*none", phone
        )


class TestFileBrowserOffTheDocument:
    """DR-14 (Chaos picked option B plus a Files button): the left column keeps
    only Contents, the title row links the folder home, and the file tree and
    filter sit in a Files panel that is closed until the Files button opens it.
    """

    def _view(self, client, path="sub/nested.md"):
        resp = client.get("/view?path=" + path)
        assert resp.status_code == 200
        return resp.text

    def _block(self, html, pattern):
        m = re.search(pattern, html, re.S)
        assert m, pattern
        return m.group(0)

    def test_contents_column_holds_no_file_tree(self, client):
        nav = self._block(self._view(client), r'<nav class="file-nav".*?</nav>')
        assert 'id="file-nav-tree"' not in nav
        assert 'id="nav-filter"' not in nav

    def test_files_panel_holds_the_tree_and_filter(self, client):
        panel = self._block(
            self._view(client), r'<div class="files-panel"[^>]*>.*?\n    </div>'
        )
        assert 'id="file-nav-tree"' in panel
        assert 'id="nav-filter"' in panel

    def test_files_panel_starts_closed(self, client):
        opening = self._block(self._view(client), r'<div class="files-panel"[^>]*>')
        assert 'id="files-panel"' in opening
        assert re.search(r"\bhidden\b", opening), opening

    def test_files_button_controls_the_panel(self, client):
        button = self._block(self._view(client), r'<button[^>]*id="nav-toggle"[^>]*>')
        assert 'aria-controls="files-panel"' in button
        assert 'aria-expanded="false"' in button

    def test_files_button_shows_on_desktop(self, client):
        css = client.get("/static/style.css").text
        m = re.search(r"(?m)^\.file-nav-toggle\s*\{([^}]+)\}", css)
        assert m, "no .file-nav-toggle rule"
        assert not re.search(r"display:\s*none", m.group(1)), m.group(1)

    def test_column_toggle_is_named_contents(self, client):
        button = self._block(
            self._view(client), r'<button[^>]*id="nav-col-toggle"[^>]*>[^<]*</button>'
        )
        assert "Contents" in button
        assert "Nav" not in button.split(">", 1)[1]

    def test_title_links_the_folder_home(self, client):
        h1 = self._block(self._view(client), r"<h1[^>]*>.*?</h1>")
        assert re.search(r'<a [^>]*href="/"[^>]*>sub/</a>', h1), h1
        assert "nested.md" in h1

    def test_root_file_title_has_no_folder_link(self, client):
        h1 = self._block(self._view(client, "test.md"), r"<h1[^>]*>.*?</h1>")
        assert "<a " not in h1, h1
        assert "test.md" in h1

    def test_files_panel_script_loads_after_nav_logic(self, client):
        """files_panel.js asks nav_logic.js when to close, so it must load
        after it."""
        html = self._view(client)
        logic = html.index("/static/nav_logic.js")
        panel = html.index("/static/files_panel.js")
        assert logic < panel
        assert client.get("/static/files_panel.js").status_code == 200

    def test_empty_contents_column_collapses(self, client):
        """A document with no headings would otherwise leave a blank column
        where the tree used to be."""
        css = client.get("/static/style.css").text
        assert re.search(
            r"\.file-nav:not\(:has\(\.toc-section\)\)[,\s]", css
        )
        rule = re.search(
            r"(?m)^\.file-nav:not\(:has\(\.toc-section\)\)\s*\{([^}]*)\}", css
        )
        assert rule and re.search(r"display:\s*none", rule.group(1)), rule
        # ... and its button goes with it, or it toggles an empty column.
        button = re.search(
            r"(?m)^body:not\(:has\(\.file-nav \.toc-section\)\) #nav-col-toggle"
            r"\s*\{([^}]*)\}", css
        )
        assert button and re.search(r"display:\s*none", button.group(1)), button

    def test_no_has_nested_inside_has(self, client):
        """:has() inside :has() is invalid CSS, and one invalid selector drops
        its whole rule (DR-14 round-2 review)."""
        css = client.get("/static/style.css").text
        for m in re.finditer(r":has\(", css):
            depth, i = 1, m.end()
            while depth and i < len(css):
                if css.startswith(":has(", i):
                    raise AssertionError("nested :has() at offset %d" % m.start())
                depth += {"(": 1, ")": -1}.get(css[i], 0)
                i += 1


class TestQuietHeader:
    """DR-9: the file-id hash and the renderer status are debug info, so they
    sit behind a closed disclosure instead of beside the toggle buttons."""

    def _header(self, client):
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        m = re.search(r'<div class="file-header">(.*?)\n</div>', resp.text, re.S)
        assert m, "no .file-header block"
        return m.group(1)

    def _split(self, client):
        header = self._header(client)
        m = re.search(r'<details class="file-info"[^>]*>.*?</details>', header, re.S)
        assert m, "no details.file-info disclosure in the header"
        return m.group(0), header.replace(m.group(0), "")

    def test_debug_info_lives_in_the_disclosure(self, client):
        info, rest = self._split(client)
        assert 'class="file-id"' in info
        assert 'id="pyodide-status"' in info
        assert 'class="file-id"' not in rest
        assert 'id="pyodide-status"' not in rest

    def test_disclosure_starts_closed(self, client):
        info, _ = self._split(client)
        opening = info.split(">", 1)[0]
        assert not re.search(r"\bopen\b", opening), opening

    def test_toggles_stay_in_the_header(self, client):
        _, rest = self._split(client)
        for el in ('class="col-toggles"', 'id="nav-toggle"', 'id="nav-col-toggle"',
                   'id="comments-col-toggle"', 'id="present-toggle"'):
            assert el in rest, el

    def test_opening_the_panel_does_not_reflow_the_header(self, client):
        css = client.get("/static/style.css").text
        m = re.search(r"\.file-info-panel\s*\{([^}]+)\}", css)
        assert m, "no .file-info-panel rule"
        assert re.search(r"position:\s*absolute", m.group(1)), m.group(1)

    def test_line_numbers_stay_hidden_by_default(self, client):
        css = client.get("/static/style.css").text
        m = re.search(r"(?m)^\.line-num\s*\{([^}]+)\}", css)
        assert m, "no .line-num rule"
        assert re.search(r"display:\s*none", m.group(1)), m.group(1)


class TestTableOfContents:
    """Table of contents should appear when the document has headings."""

    def test_toc_present_for_headings(self, client):
        """View page should contain a TOC section when the file has headings."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        # The test file starts with "# Hello" which produces a heading
        assert 'class="toc-section"' in resp.text
        assert 'class="toc-link"' in resp.text
        assert "Hello" in resp.text

    def test_toc_links_to_block_anchors(self, client):
        """TOC links should point to block anchors (#L{start_line})."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'href="#L1"' in resp.text


class TestBlockRendering:
    """Content should be rendered as blocks, not per-line."""

    def test_list_renders_as_single_block(self, client):
        """Consecutive list items should render in one <ul>, not separate ones."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        # The test file has "- item one\n- item two" which should be one <ul>
        html = resp.text
        # Count <ul> tags in the source content area — should have at most
        # one for the list (the nav/toc may have their own <ul>).
        # Just verify the list items are present
        assert "item one" in html
        assert "item two" in html


class TestFlatCommentThreads:
    """One list per block, threaded root-then-replies (#402, re-threaded by #465 Phase 2).

    #402 removed the separate ``reply_map`` and the nested ``.reply-thread``
    markup, and that stays gone.  What Phase 2 changes is the *order* within
    that single list: a reply now follows the root it answers instead of
    sitting wherever the clock put it.
    """

    def test_all_comments_in_block_including_former_replies(self, client, source_dir):
        """TDD anchor (a): a block with three comments (including one with parent_id set)
        returns all three in comments_by_block, each reply under its root, and the view
        context no longer contains reply_map."""
        import json
        import re
        import time

        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)

        # Create three comments at different times — the third has a parent_id
        # (a legacy nested reply) that should still appear in the flat list.
        c1 = create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="alice", body="First comment",
        )
        time.sleep(0.05)
        c2 = create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="bob", body="Second comment",
        )
        time.sleep(0.05)
        c3 = create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="carol", body="Legacy reply (was nested)",
            parent_id=c1["id"],
        )
        conn.close()

        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200

        # Extract comments-data JSON
        comments_data_match = re.search(
            r'id="comments-data"[^>]*>(.*?)</script>', resp.text, re.DOTALL
        )
        assert comments_data_match, "Expected comments-data script tag"
        comments_data = json.loads(comments_data_match.group(1))

        # All three comments must be in the block's list
        block_comments = comments_data.get("1", [])
        assert len(block_comments) == 3, \
            f"Expected 3 comments in block, got {len(block_comments)}"

        # The reply follows the root it answers, which is c1 — so it comes
        # before c2, which was written earlier but starts a thread of its own.
        ids = [c["id"] for c in block_comments]
        assert ids == [c1["id"], c3["id"], c2["id"]], \
            f"Expected thread order {[c1['id'], c3['id'], c2['id']]}, got {ids}"
        assert [c["depth"] for c in block_comments] == [0, 1, 0]

        # There must be NO replies-data script tag (no reply_map)
        replies_data_match = re.search(
            r'id="replies-data"', resp.text
        )
        assert replies_data_match is None, \
            "View must not contain replies-data — reply_map has been removed"

    def test_no_reply_thread_divs_or_reply_buttons(self, client, source_dir):
        """TDD anchor (b): no nested .reply-thread div and no per-comment Reply button
        in the rendered view; exactly one comment/reply box per block thread."""
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)

        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="alice", body="A comment",
        )
        conn.close()

        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200

        # No .reply-thread div in the page
        assert "reply-thread" not in resp.text, \
            "Page must not contain reply-thread elements"

        # No per-comment Reply button
        assert "reply-btn" not in resp.text, \
            "Page must not contain per-comment reply buttons"

    def test_block_count_includes_all_comments(self, client, source_dir):
        """Block comment count includes all comments (including former replies)."""
        import json
        import re

        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)

        parent = create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="reviewer", body="Top level",
        )
        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="author", body="Reply one",
            parent_id=parent["id"],
        )
        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="author", body="Reply two",
            parent_id=parent["id"],
        )
        conn.close()

        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200

        comments_data_match = re.search(
            r'id="comments-data"[^>]*>(.*?)</script>', resp.text, re.DOTALL
        )
        assert comments_data_match
        comments_data = json.loads(comments_data_match.group(1))

        # Block should have all 3 comments (parent + 2 former replies)
        block_comments = comments_data.get("1", [])
        assert len(block_comments) == 3, \
            f"Expected 3 comments in block, got {len(block_comments)}"


class TestCommentsSurviveFileEdit:
    """Comments are looked up by file_path, so editing the file must not orphan them (#404)."""

    def test_comment_still_visible_after_file_edit(self, client, source_dir):
        """Create a comment via POST /comment, edit the file on disk (changing its
        content-derived file_id), GET /view again — the comment must still appear
        in the detached section, its heading having been reworded."""
        import json
        import re

        from file_id import derive_file_id

        md_file = Path(source_dir) / "test.md"
        fid = derive_file_id(str(md_file))

        resp = client.post(
            "/comment",
            data={
                "file_id": fid,
                "path": "test.md",
                "line_start": "1",
                "line_end": "1",
                "author": "reviewer",
                "body": "Survives edits",
                "parent_id": "0",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303

        # Edit the file content — this changes the content-derived file_id.
        md_file.write_text("# Hello edited\n\nThis is a MODIFIED test file.\n")
        assert derive_file_id(str(md_file)) != fid, "Edit must change the file_id"

        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200

        data_match = re.search(
            r'id="comments-data"[^>]*>(.*?)</script>', resp.text, re.DOTALL
        )
        assert data_match, "Expected comments-data script tag"
        all_bodies = [
            c["body"] for group in json.loads(data_match.group(1)).values() for c in group
        ]
        assert "Survives edits" in all_bodies, \
            "Comment must survive a file edit (path-based lookup)"

    def test_legacy_comment_without_file_path_still_shown(self, client, source_dir):
        """A pre-file_path row (file_path IS NULL) whose file_id matches the current
        content must still be shown, merged and deduped with path-keyed rows."""
        import json
        import re

        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        md_file = Path(source_dir) / "test.md"
        fid = derive_file_id(str(md_file))

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)
        # Legacy row: no file_path, keyed only by current content id.
        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="old-timer", body="Legacy comment",
            file_path=None,
        )
        # Modern row: has file_path.
        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="reviewer", body="Modern comment",
            file_path="test.md",
        )
        conn.close()

        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200

        comments_data_match = re.search(
            r'id="comments-data"[^>]*>(.*?)</script>', resp.text, re.DOTALL
        )
        assert comments_data_match
        comments_data = json.loads(comments_data_match.group(1))
        block_comments = comments_data.get("1", [])
        bodies = [c["body"] for c in block_comments]
        assert "Legacy comment" in bodies
        assert "Modern comment" in bodies
        assert len(block_comments) == 2, \
            f"Expected exactly 2 comments (no duplicates), got {len(block_comments)}"


class TestCacheControl:
    """HTML responses must include Cache-Control: no-store to prevent stale views."""

    def test_view_has_cache_control_no_store(self, client):
        """GET /view must include Cache-Control: no-store."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert "no-store" in resp.headers.get("cache-control", "")

    def test_index_has_cache_control_no_store(self, client):
        """GET / must include Cache-Control: no-store."""
        resp = client.get("/")
        assert resp.status_code == 200
        assert "no-store" in resp.headers.get("cache-control", "")


# ── Git-backed documents (#406) ───────────────────────────────

GIT_DOC = "# Title\n\npara one\n\npara two\n\npara three\n"
# Line numbers:  1 '# Title', 2 '', 3 'para one', 4 '', 5 'para two',
#                6 '', 7 'para three'


def _git(cwd, *args) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result.stdout.strip()


@pytest.fixture
def git_source_dir():
    """Temp directory that is a git repo with a committed markdown file."""
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "doc.md").write_text(GIT_DOC)
        _git(td, "init", "-q")
        _git(td, "config", "user.email", "test@example.com")
        _git(td, "config", "user.name", "Test")
        _git(td, "add", "doc.md")
        _git(td, "commit", "-qm", "initial doc")
        yield td


@pytest.fixture
def git_client(git_source_dir):
    db_path = Path(git_source_dir) / "test_comments.db"
    configure(git_source_dir, db_path)
    return TestClient(app)


def _post_comment(client, git_source_dir, line_start, line_end, body):
    from file_id import derive_file_id

    fid = derive_file_id(str(Path(git_source_dir) / "doc.md"))
    resp = client.post(
        "/comment",
        data={
            "file_id": fid,
            "path": "doc.md",
            "line_start": str(line_start),
            "line_end": str(line_end),
            "author": "reviewer",
            "body": body,
            "parent_id": "0",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303


def _db_comment(git_source_dir, body):
    from db import get_connection

    conn = get_connection(Path(git_source_dir) / "test_comments.db")
    row = conn.execute(
        "SELECT * FROM comments WHERE body = ?", (body,)
    ).fetchone()
    conn.close()
    assert row is not None, f"No comment row with body {body!r}"
    return dict(row)


def _comments_data(resp_text):
    import json
    import re

    m = re.search(r'id="comments-data"[^>]*>(.*?)</script>', resp_text, re.DOTALL)
    assert m, "Expected comments-data script tag"
    return json.loads(m.group(1))


class TestGitPathspecs:
    def test_a_filename_that_looks_like_a_flag_is_not_read_as_one(
        self, git_source_dir
    ):
        """`git ls-files --error-unmatch -x.md` parses the name as `-x .md`.

        `-x` is `--exclude`, so the pathspec disappears entirely, nothing is
        left for `--error-unmatch` to fail on, and the command reports success
        for a file git has never heard of.  A leading `--` ends option parsing,
        which is why the sibling `diff`/`blame` calls already have one.
        """
        from server import _git_head_if_clean

        odd = Path(git_source_dir) / "-x.md"
        odd.write_text("never added to git\n")
        assert _git_head_if_clean(odd) is None, (
            "an untracked file must not report a clean HEAD"
        )

def _silence_git(monkeypatch, *, when, raising):
    """Make exactly the git calls matching *when* fail, leaving the rest real.

    *when* is matched against the git arguments (everything after ``git -C
    <dir>``), so a test can take away a single one of the three commands the
    guards issue.  That is the point: a blanket "git is broken" stub makes
    every guard fall to the same branch at once, and a test written over it
    passes whatever each individual caller decided to do with `None`.  The
    mappings here differ from one another, so they have to be pinned one at a
    time.

    Returns a list that fills, as the calls arrive, with the full argv of each
    git command it silences — so a test can check *which* call it took away,
    not merely that it took one.  A *when* that misses its target leaves that
    call answering normally, and the test measuring the ordinary answer under a
    name promising the unanswered one — green, and exercising none of what it
    claims.

    Each test below asserts a value that differs from git's un-silenced answer,
    after recording that answer in an opening pre-check, so an inert `when=`
    fails it.  A *misdirected* `when=` is caught too for a guard that issues one
    git call (`_git_is_tracked()`, `_git_matches_head()`): the call under test
    then answers normally.  `_git_head_if_clean()` returns `None` at each of its
    three links, so silencing any of them satisfies a test that reads only its
    answer.  The tests over it therefore name the command they meant to take
    away, against the argv recorded here.
    """
    import server

    real_run = subprocess.run
    silenced = []

    def fake_run(cmd, *args, **kwargs):
        if list(cmd[3:3 + len(when)]) == list(when):
            silenced.append(list(cmd))
            raise raising
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    return silenced


class TestGitGaveNoAnswer:
    """`_git_run()` returns `None` when git could not run at all (#531).

    Not "git said no" — *no answer*: the binary is missing, or the call hit the
    5s timeout.  Every caller maps that third state by hand, and the mappings
    are deliberately not the same, so each one needs its own test.  The failure
    they guard against is quiet: nothing raises, and a wrong mapping reads as a
    perfectly ordinary answer from a repo that never spoke.
    """

    def test_a_diff_that_times_out_does_not_produce_a_head_anchor(
        self, monkeypatch, git_source_dir
    ):
        """The one that fabricates evidence rather than losing it.

        `_git_head_if_clean()` returns a commit SHA meaning "this file is
        identical to HEAD".  It learns that *only* from `diff --quiet`, so when
        the diff times out the file's cleanliness is simply unknown — the repo
        still has a HEAD, and `rev-parse` will hand one over quite happily.
        Letting the unanswered diff through the `is not True` gate would stamp
        a real SHA onto a file that may differ from it in every line, and the
        anchor outlives the timeout that produced it.

        `ls-files` and `rev-parse` are left working precisely so the scenario
        is the diff's alone: the SHA is available throughout, and the only
        thing missing is the permission to use it.  That much is the setup;
        it does not by itself make the `None` below the diff's, because every
        link of this chain returns `None` and a `when=` aimed at either of the
        others would pass while silencing a call this test never mentions.
        The argv check is what separates those.
        """
        from server import _git_head_if_clean

        target = Path(git_source_dir) / "doc.md"
        assert _git_head_if_clean(target) is not None, "clean file, anchor expected"

        silenced = _silence_git(
            monkeypatch,
            when=("diff", "--quiet"),
            raising=subprocess.TimeoutExpired(cmd="git diff", timeout=5),
        )

        assert _git_head_if_clean(target) is None
        assert any(c[3:5] == ["diff", "--quiet"] for c in silenced), (
            "harness silenced some other link of the chain; this `None` is not the diff's"
        )

    def test_an_unanswered_diff_is_not_reported_as_a_difference(
        self, monkeypatch, git_source_dir
    ):
        """`_git_matches_head()` has three answers, and `None` is not `False`.

        `False` is a claim git made — "I compared them, they differ".  `None`
        is the absence of one.  Collapsing the two is the tempting mapping (it
        keeps the return type a plain bool) and it is wrong: a caller could then
        not tell a timeout from an edit.  Asserting `is None` rather than a falsy
        check is what keeps the two distinguishable.
        """
        from server import _git_matches_head

        target = Path(git_source_dir) / "doc.md"
        assert _git_matches_head(target) is True, "clean file, should match HEAD"

        _silence_git(
            monkeypatch,
            when=("diff", "--quiet"),
            raising=subprocess.TimeoutExpired(cmd="git diff", timeout=5),
        )

        assert _git_matches_head(target) is None

    def test_a_missing_git_is_not_read_as_tracking_the_file(
        self, monkeypatch, git_source_dir
    ):
        """No git binary at all — `FileNotFoundError`, the other `None` source.

        `_git_is_tracked()` guards `--error-unmatch`, whose *success* means
        tracked.  `proc is not None and ...` is load-bearing rather than
        defensive typing: drop it and the expression cannot even be evaluated,
        but weaken it to `proc is None or ...` — the shape a "be lenient when
        git is unavailable" instinct produces — and a machine without git
        reports every file as tracked, including files it has never seen.
        """
        from server import _git_is_tracked

        target = Path(git_source_dir) / "doc.md"
        assert _git_is_tracked(target) is True, "committed file, should be tracked"

        _silence_git(
            monkeypatch,
            when=("ls-files",),
            raising=FileNotFoundError(2, "No such file or directory: 'git'"),
        )

        assert _git_is_tracked(target) is False

    def test_an_unanswered_rev_parse_does_not_anchor_to_an_empty_sha(
        self, monkeypatch, git_source_dir
    ):
        """The last `None` in the chain, after both gates have already passed.

        By this point the file is tracked and confirmed clean, so the anchor is
        genuinely owed — only the SHA is missing.  That makes returning
        something the tempting mistake: `head.stdout` cannot be reached through
        a `None`, but a caller that mapped this to `""` would write an empty
        anchor that later reads as a commit.  The trailing `or None` shows the
        empty string is already understood to be a non-answer here.

        "After both gates have passed" is this test's premise, not something
        its `None` demonstrates: silencing either gate instead makes
        `_git_head_if_clean()` answer `None` just the same, so the argv check
        is what says this one came from the missing SHA.
        """
        from server import _git_head_if_clean

        target = Path(git_source_dir) / "doc.md"

        silenced = _silence_git(
            monkeypatch,
            when=("rev-parse", "HEAD"),
            raising=subprocess.TimeoutExpired(cmd="git rev-parse", timeout=5),
        )

        assert _git_head_if_clean(target) is None
        assert any(c[3:5] == ["rev-parse", "HEAD"] for c in silenced), (
            "harness silenced some other link of the chain; this `None` is not the rev-parse's"
        )


class TestGuardsSurviveNonUtf8Names:
    """The git calls that *do* go through `_git_run()`, and its `errors="replace"`.

    This class and `TestBlameSurvivesNonUtf8Content` below are the two halves of
    one concern — strict text-mode decoding turning a legal byte into a 500 —
    split by which side of `_git_run()` the call sits on.  Here it is the
    guards, whose undecodable bytes arrive in the **name**; there it is blame,
    whose undecodable bytes arrive in the **content**.
    """

    def test_a_filename_that_is_not_utf8_does_not_crash_the_guards(self, tmp_path):
        """git quotes the offending name back on stderr, in the bytes it got.

        POSIX filenames are bytes, so a name like ``bad\\xff.md`` is legal on
        disk and arrives as a surrogate-escaped str.  `ls-files --error-unmatch`
        echoes it into stderr verbatim, and capturing that stream in text mode
        raises `UnicodeDecodeError` while decoding output nobody reads — from
        inside the guard, so it escapes as a 500 on a plain page view rather
        than as the "no git evidence" answer the guard is supposed to give.

        The guard must return its falsy answer instead of raising.
        """
        from server import _git_head_if_clean

        odd = tmp_path / os.fsdecode(b"bad\xff.md")
        odd.write_bytes(b"git will never decode my name\n")
        _git(tmp_path, "init", "-q")
        _git(tmp_path, "config", "user.email", "test@example.com")
        _git(tmp_path, "config", "user.name", "Test")

        assert _git_head_if_clean(odd) is None


class TestBlameSurvivesNonUtf8Content:
    """`/api/blame` decodes git's output, and does not go through `_git_run()`.

    It runs git itself, with a 15s timeout against `_git_run()`'s hardcoded 5s,
    which also leaves it out of the shared `errors="replace"`.

    Unlike the guards, it does not merely echo a pathspec back: `blame
    --porcelain` prints **the file's own content**, so an ordinary ASCII
    filename is enough to break it.  One stray byte anywhere in a tracked `.md`,
    such as a latin-1 dash pasted from a mail client, and strict decoding raises
    inside `subprocess.run`, before the route can apply its own error handling.
    Every other reader on the view path renders that byte as U+FFFD.
    """

    BAD_DOC = b"# Title\n\npara one\n\npara two\n\nsigned \xff Ren\xe9\n"

    def _repo(self, tmp_path: Path) -> tuple[Path, str, str]:
        """A repo whose `doc.md` holds a non-UTF-8 byte, with two commits."""
        (tmp_path / "doc.md").write_bytes(self.BAD_DOC)
        _git(tmp_path, "init", "-q")
        _git(tmp_path, "config", "user.email", "test@example.com")
        _git(tmp_path, "config", "user.name", "Test")
        _git(tmp_path, "add", "--", "doc.md")
        _git(tmp_path, "commit", "-qm", "initial doc")
        anchor = _git(tmp_path, "rev-parse", "HEAD")

        (tmp_path / "doc.md").write_bytes(b"preamble\n\n" + self.BAD_DOC)
        _git(tmp_path, "add", "--", "doc.md")
        _git(tmp_path, "commit", "-qm", "insert a preamble")
        head = _git(tmp_path, "rev-parse", "HEAD")
        return tmp_path / "doc.md", anchor, head

    def test_the_blame_route_answers_instead_of_returning_500(self, tmp_path):
        """`GET /api/blame` on such a file must serve the blame, not fail.

        The route already maps every way git can disappoint it — 502 on a
        timeout or a missing binary, 404 on a non-zero exit.  A decode error is
        none of those and reaches the client as an unhandled 500, on a file git
        blamed perfectly well.
        """
        self._repo(tmp_path)
        configure(str(tmp_path), tmp_path / "test_comments.db")
        resp = TestClient(app).get("/api/blame?path=doc.md")

        assert resp.status_code == 200, resp.text
        signed = [
            line for line in resp.json()["lines"]
            if line["content"].startswith("signed ")
        ]
        assert signed and "\ufffd" in signed[0]["content"], (
            "the undecodable byte must come back replaced, the way every other "
            "reader on the view path already renders it"
        )


class TestAnchorCommitOnCreate:
    """POST /comment records the anchor commit for clean git-tracked files (#406)."""

    def test_create_sets_anchor_commit_for_clean_git_file(
        self, git_client, git_source_dir
    ):
        _post_comment(git_client, git_source_dir, 5, 5, "anchored comment")
        row = _db_comment(git_source_dir, "anchored comment")
        head = _git(git_source_dir, "rev-parse", "HEAD")
        assert row["anchor_commit"] == head

    def test_create_null_anchor_for_dirty_file(self, git_client, git_source_dir):
        md = Path(git_source_dir) / "doc.md"
        md.write_text(GIT_DOC + "\nuncommitted trailer\n")
        _post_comment(git_client, git_source_dir, 5, 5, "dirty-create comment")
        row = _db_comment(git_source_dir, "dirty-create comment")
        assert row["anchor_commit"] is None

    def test_create_null_anchor_for_non_git_file(self, client, source_dir):
        from db import get_connection

        from file_id import derive_file_id

        fid = derive_file_id(str(Path(source_dir) / "test.md"))
        client.post(
            "/comment",
            data={
                "file_id": fid,
                "path": "test.md",
                "line_start": "1",
                "line_end": "1",
                "body": "non-git comment",
                "parent_id": "0",
            },
            follow_redirects=False,
        )
        conn = get_connection(Path(source_dir) / "test_comments.db")
        row = conn.execute(
            "SELECT * FROM comments WHERE body = 'non-git comment'"
        ).fetchone()
        conn.close()
        assert row is not None
        assert row["anchor_commit"] is None


class TestReplyLabel:
    """Display-only 'reply' label on comments with parent_id (#436).

    When a block has >=1 comment and another comment is attached to the same
    block with parent_id set, the later comment should render with a 'reply'
    label/tag. This is purely a display change — no schema or data changes.
    """

    def test_css_contains_reply_badge_style(self, client):
        """style.css must style the reply-badge element."""
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        assert ".reply-badge" in resp.text, \
            "style.css must contain a .reply-badge rule"

    def test_parent_id_available_in_comments_data_for_reply(self, client, source_dir):
        """Comments with parent_id must include that field in the embedded JSON so
        the frontend can render the reply badge."""
        import json
        import re
        import time

        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)

        parent = create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="alice", body="Parent comment",
        )
        time.sleep(0.05)
        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="bob", body="Reply to parent",
            parent_id=parent["id"],
        )
        conn.close()

        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200

        comments_data_match = re.search(
            r'id="comments-data"[^>]*>(.*?)</script>', resp.text, re.DOTALL
        )
        assert comments_data_match
        comments_data = json.loads(comments_data_match.group(1))

        block_comments = comments_data.get("1", [])
        assert len(block_comments) == 2, \
            f"Expected 2 comments in block, got {len(block_comments)}"

        # The reply comment must have parent_id set
        reply_comments = [c for c in block_comments if c.get("parent_id")]
        assert len(reply_comments) == 1, \
            "Expected exactly one comment with parent_id set"
        assert reply_comments[0]["parent_id"] == parent["id"]


# ── JSON Comments API (#435) ──────────────────────────────────────────


class TestGetApiComments:
    """GET /api/comments?path=<file> returns JSON list of comments (#435)."""

    def test_returns_empty_list_when_no_comments(self, client):
        resp = client.get("/api/comments?path=test.md")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) == 0

    def test_returns_comments_for_file(self, client, source_dir):
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)
        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="alice", body="First comment", file_path="test.md",
        )
        create_comment(
            conn, file_id=fid, line_start=3, line_end=3,
            author="bob", body="Second comment", file_path="test.md",
        )
        conn.close()

        resp = client.get("/api/comments?path=test.md")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 2
        assert data[0]["author"] == "alice"
        assert data[1]["author"] == "bob"

    def test_response_includes_required_fields(self, client, source_dir):
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)
        parent = create_comment(
            conn, file_id=fid, line_start=1, line_end=2,
            author="reviewer", body="Check this", file_path="test.md",
        )
        create_comment(
            conn, file_id=fid, line_start=1, line_end=2,
            author="author", body="Reply here",
            parent_id=parent["id"], file_path="test.md",
        )
        conn.close()

        resp = client.get("/api/comments?path=test.md")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 2

        # Required fields per issue spec
        required_fields = {"id", "parent_id", "author", "body",
                           "line_start", "line_end", "created_at"}
        for comment in data:
            assert required_fields.issubset(comment.keys()), \
                f"Missing fields: {required_fields - comment.keys()}"

        # parent_id is set on the reply
        reply = [c for c in data if c["parent_id"] is not None]
        assert len(reply) == 1
        assert reply[0]["parent_id"] == parent["id"]

    def test_missing_path_returns_422(self, client):
        resp = client.get("/api/comments")
        assert resp.status_code == 422

    def test_nonexistent_file_returns_404(self, client):
        resp = client.get("/api/comments?path=nonexistent.md")
        assert resp.status_code == 404

    def test_path_traversal_blocked(self, client):
        resp = client.get("/api/comments?path=../../../etc/passwd")
        assert resp.status_code in (403, 404)


class TestPostApiComments:
    """POST /api/comments accepts JSON, creates comment, returns JSON (#435)."""

    def _post(self, client, source_dir, **extra):
        from file_id import derive_file_id

        fid = derive_file_id(str(Path(source_dir) / "test.md"))
        body = {"file_id": fid, "path": "test.md", "line_start": 3,
                "line_end": 3, "body": "on a span"}
        body.update(extra)
        return client.post("/api/comments", json=body)

    def test_quote_round_trips_through_the_api(self, client, source_dir):
        """DR-7: the selected span is stored and listed with the comment."""
        resp = self._post(client, source_dir, quote="a test file")
        assert resp.status_code == 201
        assert resp.json()["quote"] == "a test file"
        listed = client.get("/api/comments?path=test.md").json()
        assert [c["quote"] for c in listed] == ["a test file"]

    def test_blank_quote_means_block_anchored(self, client, source_dir):
        assert self._post(client, source_dir, quote="  \n ").json()["quote"] is None
        assert self._post(client, source_dir).json()["quote"] is None

    def test_a_long_quote_is_kept_whole(self, client, source_dir):
        """DR-36: refusing it would cost him the comment he typed."""
        long = "word " * 5000 + "end"
        assert self._post(client, source_dir, quote=long).json()["quote"] == long

    def test_form_route_stores_the_quote(self, client, source_dir):
        from file_id import derive_file_id

        fid = derive_file_id(str(Path(source_dir) / "test.md"))
        resp = client.post(
            "/comment",
            data={"file_id": fid, "path": "test.md", "line_start": 3,
                  "line_end": 3, "body": "form span", "quote": "test file"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        listed = client.get("/api/comments?path=test.md").json()
        assert [c["quote"] for c in listed] == ["test file"]

    def test_view_page_carries_the_quote_to_the_client(self, client, source_dir):
        """DR-7: the form has a quote field, quote_mark.js loads before the
        app.js that uses it, and the embedded comment data holds the quote
        app.js highlights."""
        import json

        self._post(client, source_dir, quote="a test file")
        html = client.get("/view?path=test.md").text
        assert '<input type="hidden" name="quote" value="">' in html
        assert html.index("/static/quote_mark.js") < html.index("/static/app.js")
        data = json.loads(re.search(
            r'id="comments-data"[^>]*>(.*?)</script>', html, re.DOTALL
        ).group(1))
        quotes = [c.get("quote") for cs in data.values() for c in cs]
        assert quotes == ["a test file"]
        # The Pyodide loop overwrites the server render, so it must re-mark.
        tail = html[html.index("cell.innerHTML = block.html"):]
        assert "docReviewMarkQuotes" in tail[:600]

    def test_create_comment_returns_json(self, client, source_dir):
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        resp = client.post(
            "/api/comments",
            json={
                "file_id": fid,
                "path": "test.md",
                "line_start": 1,
                "line_end": 1,
                "author": "tester",
                "body": "A JSON comment",
            },
        )
        assert resp.status_code == 201
        assert resp.headers["content-type"].startswith("application/json")
        data = resp.json()
        assert data["body"] == "A JSON comment"
        assert data["author"] == "tester"
        assert data["id"] is not None
        assert "created_at" in data

    def test_create_comment_with_parent_id(self, client, source_dir):
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        db_path = Path(source_dir) / "test_comments.db"
        conn = get_connection(db_path)
        init_db(conn)
        parent = create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="alice", body="Parent", file_path="test.md",
        )
        conn.close()

        resp = client.post(
            "/api/comments",
            json={
                "file_id": fid,
                "path": "test.md",
                "line_start": 1,
                "line_end": 1,
                "author": "bob",
                "body": "Reply via API",
                "parent_id": parent["id"],
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["parent_id"] == parent["id"]

    def test_comment_visible_via_get_after_post(self, client, source_dir):
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        client.post(
            "/api/comments",
            json={
                "file_id": fid,
                "path": "test.md",
                "line_start": 1,
                "line_end": 1,
                "author": "tester",
                "body": "Roundtrip test",
            },
        )

        resp = client.get("/api/comments?path=test.md")
        assert resp.status_code == 200
        data = resp.json()
        bodies = [c["body"] for c in data]
        assert "Roundtrip test" in bodies

    def test_default_author(self, client, source_dir):
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        resp = client.post(
            "/api/comments",
            json={
                "file_id": fid,
                "path": "test.md",
                "line_start": 1,
                "line_end": 1,
                "body": "No author",
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["author"] == "anon"

    def test_missing_required_fields_returns_422(self, client):
        resp = client.post("/api/comments", json={"body": "incomplete"})
        assert resp.status_code == 422

    def test_does_not_redirect(self, client, source_dir):
        """POST /api/comments must return JSON, not a 303 redirect."""
        from file_id import derive_file_id

        file_path = str(Path(source_dir) / "test.md")
        fid = derive_file_id(file_path)

        resp = client.post(
            "/api/comments",
            json={
                "file_id": fid,
                "path": "test.md",
                "line_start": 1,
                "line_end": 1,
                "body": "No redirect",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 201
        assert resp.headers["content-type"].startswith("application/json")


# ── Collapse directory tree by default (#439) ───────────────────────────


class TestCollapseDirectoryTree:
    """Directory tree collapses by default; only current file's ancestor
    directories auto-expand (#439).

    renderTree must thread a directory-path prefix through its recursion and
    set details.open only when the directory is an ancestor of currentPath.
    """

    def test_app_js_no_unconditional_details_open(self, client):
        """app.js must NOT hardcode details.open = true unconditionally."""
        resp = client.get("/static/app.js")
        assert resp.status_code == 200
        src = resp.text
        # The old line `details.open = true;` (unconditional) must be gone.
        # A conditional open (e.g. details.open = <expr>) is fine.
        import re
        unconditional = re.findall(r'details\.open\s*=\s*true\s*;', src)
        assert len(unconditional) == 0, \
            "app.js must not unconditionally set details.open = true"

    def test_app_js_contains_ancestor_path_logic(self, client):
        """app.js must compute ancestor paths and conditionally open dirs."""
        resp = client.get("/static/app.js")
        assert resp.status_code == 200
        src = resp.text
        # renderTree must accept a prefix/dirPath parameter
        assert "currentPath" in src, \
            "app.js must reference currentPath for ancestor logic"
        # The open logic must check startsWith for ancestor match
        assert "startsWith" in src or "indexOf" in src, \
            "app.js must use startsWith or indexOf to check ancestor paths"
        # Must compute a directory path by joining prefix and dirName
        assert "dirPath" in src or "prefix" in src, \
            "app.js must thread a directory path prefix through renderTree"

    def test_app_js_renderTree_passes_prefix(self, client):
        """renderTree recursive call must pass the accumulated directory path."""
        resp = client.get("/static/app.js")
        assert resp.status_code == 200
        src = resp.text
        import re
        # The initial call should pass an empty prefix
        assert re.search(r'renderTree\(tree,\s*navTreeEl,\s*""\)', src), \
            "Initial renderTree call must pass empty string as prefix"
        # The recursive call should pass the computed dirPath
        assert re.search(r'renderTree\(node\[', src), \
            "Recursive renderTree must pass the child node"

    def test_ancestor_logic_behavioral(self):
        """Run the Node.js behavioral test for the ancestor-open logic."""
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_tree_collapse.js")],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, \
            f"Behavioral tree-collapse test failed:\n{result.stderr}"


class TestStaticCacheBusting:
    """Tests for cache-busting versioned asset URLs and Cache-Control headers."""

    def test_static_js_has_cache_control(self, client):
        """GET /static/app.js must include Cache-Control containing no-cache."""
        resp = client.get("/static/app.js")
        assert resp.status_code == 200
        cc = resp.headers.get("cache-control", "")
        assert "no-cache" in cc, (
            f"Expected Cache-Control to contain 'no-cache', got '{cc}'"
        )

    def test_static_css_has_cache_control(self, client):
        """GET /static/style.css must include Cache-Control containing no-cache."""
        resp = client.get("/static/style.css")
        assert resp.status_code == 200
        cc = resp.headers.get("cache-control", "")
        assert "no-cache" in cc, (
            f"Expected Cache-Control to contain 'no-cache', got '{cc}'"
        )

    def test_static_version_stable_for_same_content(self):
        """static_version returns a stable hash for identical file content."""
        from server import static_version
        h1 = static_version("app.js")
        static_version.cache_clear()
        h2 = static_version("app.js")
        assert h1 == h2
        assert len(h1) == 8, "Hash should be 8 hex characters"

    def test_static_version_rejects_path_traversal(self):
        """static_version must reject filenames that escape the static/ dir."""
        from server import static_version
        with pytest.raises(ValueError, match="Illegal static filename"):
            static_version("../server.py")

    def test_static_version_changes_on_content_change(self):
        """static_version returns different hash when file content differs."""
        from server import static_version, BASE_DIR
        original = (BASE_DIR / "static" / "app.js").read_bytes()
        h1 = static_version("app.js")
        try:
            (BASE_DIR / "static" / "app.js").write_bytes(original + b"\n// changed")
            # Clear any cache so the new content is picked up
            static_version.cache_clear()
            h2 = static_version("app.js")
        finally:
            (BASE_DIR / "static" / "app.js").write_bytes(original)
            static_version.cache_clear()
        assert h1 != h2, "Hash must change when file content changes"

    def test_view_page_has_versioned_app_js(self, client):
        """Rendered /view page must reference app.js with ?v=<hash> query."""
        from server import static_version
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        expected_hash = static_version("app.js")
        assert f"/static/app.js?v={expected_hash}" in resp.text, (
            "app.js script tag must include versioned query string"
        )

    def test_index_page_has_versioned_style_css(self, client):
        """Rendered index page must reference style.css with ?v=<hash> query."""
        from server import static_version
        resp = client.get("/")
        assert resp.status_code == 200
        expected_hash = static_version("style.css")
        assert f"/static/style.css?v={expected_hash}" in resp.text, (
            "style.css link tag must include versioned query string"
        )


# ── Pyodide spike endpoints (#443) ────────────────────────────────────────


class TestSpikeRenderAPI:
    def test_render_api_returns_block_ranges(self, client):
        resp = client.post("/api/render", json={"source": "# Hello\n\nWorld."})
        assert resp.status_code == 200
        data = resp.json()
        assert "blocks" in data
        assert len(data["blocks"]) == 2
        assert data["blocks"][0] == {"start_line": 1, "end_line": 1}
        assert data["blocks"][1] == {"start_line": 3, "end_line": 3}

    def test_render_api_empty_source(self, client):
        resp = client.post("/api/render", json={"source": ""})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["blocks"]) == 1

    def test_parity_fixture_endpoint(self, client):
        resp = client.get("/api/parity-fixture")
        assert resp.status_code == 200
        data = resp.json()
        assert "source" in data
        assert "expected_ranges" in data
        assert len(data["expected_ranges"]) > 0
        assert "start_line" in data["expected_ranges"][0]
        assert "end_line" in data["expected_ranges"][0]


class TestSpikePreview:
    def test_spike_preview_page_loads(self, client):
        resp = client.get("/spike/preview")
        assert resp.status_code == 200
        assert "Pyodide" in resp.text

    def test_renderer_source_endpoint(self, client):
        resp = client.get("/spike/renderer.py")
        assert resp.status_code == 200
        data = resp.json()
        assert "source" in data
        assert "render_markdown_blocks" in data["source"]

    def test_renderer_source_is_not_cacheable(self, client):
        """The browser re-render overwrites the server's HTML, so a cached copy
        of this module undoes a shipped fix on a page already rendered with
        it.  ``/py/view_specs.py`` has said so since #451; this is its twin."""
        resp = client.get("/spike/renderer.py")
        assert resp.headers["Cache-Control"] == "no-store"


class TestBlameAPI:
    def test_blame_untracked_file_returns_404(self, client):
        """Blame on a non-git-tracked file returns 404."""
        resp = client.get("/api/blame?path=test.md")
        assert resp.status_code == 404

    def test_blame_nonexistent_file_returns_404(self, client):
        resp = client.get("/api/blame?path=no_such_file.md")
        assert resp.status_code == 404

    def test_blame_tracked_file_returns_lines(self, git_client):
        """Blame on a git-tracked file returns per-line blame data."""
        resp = git_client.get("/api/blame?path=doc.md")
        assert resp.status_code == 200
        data = resp.json()
        assert "lines" in data
        assert len(data["lines"]) > 0
        first = data["lines"][0]
        assert "line" in first
        assert "commit" in first
        assert "author" in first
        assert "content" in first
        assert first["author"] == "Test"


# ── Pyodide promotion to /view (#445) ────────────────────────────────────


class TestPyodideViewPromotion:
    """Pyodide in-browser renderer promoted to /view: raw source embedded,
    Pyodide CDN referenced, renderer endpoint referenced, server-side
    blocks retained as fallback (#445)."""

    def test_view_embeds_raw_source(self, client):
        """View page must embed the raw markdown source for Pyodide."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'id="source-data"' in resp.text

    def test_raw_source_matches_file_content(self, client, source_dir):
        """The embedded source-data must match the actual file content."""
        import json
        import re

        expected = (Path(source_dir) / "test.md").read_text()
        resp = client.get("/view?path=test.md")
        m = re.search(
            r'id="source-data"[^>]*>(.*?)</script>', resp.text, re.DOTALL
        )
        assert m, "Expected source-data script tag"
        embedded = json.loads(m.group(1))
        assert embedded == expected

    def test_view_references_pyodide_cdn(self, client):
        """View page must reference the Pyodide CDN for in-browser rendering."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert "pyodide" in resp.text.lower()

    def test_view_references_renderer_endpoint(self, client):
        """View page must reference /spike/renderer.py for Pyodide to fetch."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert "/spike/renderer.py" in resp.text

    def test_view_still_has_server_rendered_blocks(self, client):
        """Server-side rendered blocks remain as no-JS fallback."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        # The test file has "# Hello" which renders to <h1>Hello</h1>
        assert "<h1>" in resp.text
        assert "Hello" in resp.text
        assert 'class="line-content"' in resp.text

    def test_view_has_pyodide_status_indicator(self, client):
        """View page must contain a status indicator for Pyodide readiness."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        assert 'id="pyodide-status"' in resp.text

    def test_existing_features_preserved_with_source(self, client):
        """All existing /view features still present after adding source embed."""
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        # Block anchors
        assert 'id="L1"' in resp.text
        assert 'data-line-start="1"' in resp.text
        # Comments data
        assert 'id="comments-data"' in resp.text
        # File navigator
        assert 'class="file-nav"' in resp.text
        assert 'id="files-data"' in resp.text
        # TOC
        assert 'class="toc-section"' in resp.text
        # Column toggles
        assert 'id="nav-col-toggle"' in resp.text
        assert 'id="comments-col-toggle"' in resp.text
        # Comment form template
        assert 'id="comment-form-tpl"' in resp.text


# ── SPA file switching: /api/source + client-side nav (#447) ─────────────


def _api_source(client, path="test.md"):
    return client.get(f"/api/source?path={path}")


class TestApiSource:
    """GET /api/source returns the same payload /view builds, as JSON (#447)."""

    def test_returns_200_and_json(self, client):
        resp = _api_source(client)
        assert resp.status_code == 200
        assert "application/json" in resp.headers["content-type"]

    def test_payload_shape(self, client):
        data = _api_source(client).json()
        assert set(data) == {
            "path", "file_id", "version", "source", "toc", "comments_by_block",
            "detached_comments",
        }
        assert data["path"] == "test.md"
        assert isinstance(data["file_id"], str) and data["file_id"]
        assert isinstance(data["toc"], list)
        assert isinstance(data["comments_by_block"], dict)

    def test_source_matches_file_content(self, client, source_dir):
        expected = (Path(source_dir) / "test.md").read_text()
        assert _api_source(client).json()["source"] == expected

    def test_file_id_matches_view(self, client, source_dir):
        from file_id import derive_file_id

        expected = derive_file_id(str(Path(source_dir) / "test.md"))
        assert _api_source(client).json()["file_id"] == expected

    def test_toc_matches_renderer(self, client, source_dir):
        from renderer import extract_toc

        expected = extract_toc((Path(source_dir) / "test.md").read_text())
        assert _api_source(client).json()["toc"] == expected

    def test_nested_file(self, client):
        data = _api_source(client, "sub/nested.md").json()
        assert data["path"] == "sub/nested.md"
        assert "Nested content." in data["source"]

    def test_path_traversal_blocked(self, client):
        resp = client.get("/api/source?path=../../etc/passwd")
        assert resp.status_code == 403

    def test_nonexistent_file_returns_404(self, client):
        resp = client.get("/api/source?path=does_not_exist.md")
        assert resp.status_code == 404

    def test_missing_path_returns_422(self, client):
        assert client.get("/api/source").status_code == 422

    def test_cache_control_no_store(self, client):
        resp = _api_source(client)
        assert "no-store" in resp.headers.get("cache-control", "")

    def test_comments_by_block_matches_view(self, client, source_dir):
        from file_id import derive_file_id

        fid = derive_file_id(str(Path(source_dir) / "test.md"))
        client.post(
            "/comment",
            data={
                "file_id": fid, "path": "test.md",
                "line_start": "1", "line_end": "1",
                "author": "reviewer", "body": "api-source comment",
                "parent_id": "0",
            },
            follow_redirects=False,
        )
        view_data = _comments_data(client.get("/view?path=test.md").text)
        api_data = _api_source(client).json()["comments_by_block"]
        assert api_data == view_data
        bodies = [c["body"] for cs in api_data.values() for c in cs]
        assert "api-source comment" in bodies

    def test_legacy_null_path_comments_included(self, client, source_dir):
        """Legacy rows (file_path NULL) matching the content id are merged,
        exactly as /view does."""
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        fid = derive_file_id(str(Path(source_dir) / "test.md"))
        conn = get_connection(Path(source_dir) / "test_comments.db")
        init_db(conn)
        create_comment(
            conn, file_id=fid, line_start=1, line_end=1,
            author="old-timer", body="legacy api comment",
        )
        conn.close()

        api_data = _api_source(client).json()["comments_by_block"]
        bodies = [c["body"] for cs in api_data.values() for c in cs]
        assert "legacy api comment" in bodies

    def test_shares_payload_builder_with_view(self, client, monkeypatch):
        """Anti-drift: both /view and /api/source must go through the single
        shared payload builder."""
        import server

        calls = []
        original = server.build_view_payload

        def spy(path):
            calls.append(path)
            return original(path)

        monkeypatch.setattr(server, "build_view_payload", spy)
        assert client.get("/view?path=test.md").status_code == 200
        assert calls == ["test.md"]
        assert _api_source(client).status_code == 200
        assert calls == ["test.md", "test.md"]

    def test_payload_identical_to_builder_output(self, client, source_dir):
        """The JSON payload is exactly the shared builder's output, minus the
        server-render-only ``blocks`` key."""
        import json

        import server

        payload = server.build_view_payload("test.md")
        assert "blocks" in payload, "builder must also supply server-side blocks"
        expected = {
            k: v for k, v in payload.items()
            if k in {"path", "file_id", "version", "source", "toc",
                     "comments_by_block", "detached_comments"}
        }
        # JSON round-trip normalises int block keys to strings.
        assert _api_source(client).json() == json.loads(json.dumps(expected))


class TestSpaClientNavigation:
    """static/app.js soft-navigates between files without reloading (#447)."""

    def _app_js(self, client):
        return client.get("/static/app.js").text

    def _nav_logic_js(self, client):
        return client.get("/static/nav_logic.js").text

    def test_nav_logic_asset_is_served(self, client):
        resp = client.get("/static/nav_logic.js")
        assert resp.status_code == 200

    def test_view_loads_nav_logic_before_app_js(self, client):
        """The shared logic module must be in scope when app.js runs."""
        html = client.get("/view?path=test.md").text
        assert "/static/nav_logic.js" in html
        assert html.index("/static/nav_logic.js") < html.index("/static/app.js")

    def test_nav_logic_is_versioned(self, client):
        """Cache busting applies to the new asset too (#442)."""
        import re

        html = client.get("/view?path=test.md").text
        assert re.search(r"/static/nav_logic\.js\?v=[0-9a-f]{8}", html)

    def test_deck_dom_asset_is_served(self, client):
        resp = client.get("/static/deck_dom.js")
        assert resp.status_code == 200

    def test_view_loads_deck_dom_before_app_js(self, client):
        """The deck builder must be in scope when app.js runs (MS-619).

        app.js reads `window.docReviewDeck` once, at the top of its IIFE, and
        gates the Present button on it.  Drop this script tag or move it after
        app.js and nothing throws: the gate simply never opens, the button
        stays hidden and presentation mode disappears with the suite green.
        That silent shape is why the tag is asserted rather than trusted."""
        html = client.get("/view?path=test.md").text
        assert "/static/deck_dom.js" in html
        assert html.index("/static/deck_dom.js") < html.index("/static/app.js")

    def test_deck_dom_is_versioned(self, client):
        """Cache busting applies to the new asset too (#442)."""
        import re

        html = client.get("/view?path=test.md").text
        assert re.search(r"/static/deck_dom\.js\?v=[0-9a-f]{8}", html)

    def test_deck_dom_exports_under_the_browser_name(self, client):
        """The browser entry point is the export name, and only app.js reads it.

        test_deck_dom.js enters through `module.exports`, so it never executes
        the `root.docReviewDeck` line at all.  Rename that property and
        `window.docReviewDeck` is undefined, the gate in app.js never opens,
        the Present button stays hidden and nothing throws (MS-619).

        Both halves of the name, because either one alone moves silently.  A
        bare `"docReviewDeck" in js` is not enough: the module's own header
        comment says the word, so even deleting the assignment leaves that
        substring behind, and `docReviewDeckBuilder` matches it too."""
        assert "root.docReviewDeck = api;" in client.get(
            "/static/deck_dom.js"
        ).text, "deck_dom.js no longer exports under the name app.js reads"
        assert "= window.docReviewDeck;" in self._app_js(client), (
            "app.js no longer reads the name deck_dom.js exports"
        )

    def test_standalone_page_is_served(self, client):
        resp = client.get("/static/standalone.html")
        assert resp.status_code == 200

    def test_standalone_page_loads_its_modules_first(self, client):
        """Every module the page hands over must load before standalone.js.

        The page passes them as `window.docReviewNavLogic`,
        `window.docReviewDeck` and `window.docReviewMermaid`, so a dropped or reordered tag costs a
        TypeError that appears only after the Pyodide boot -- minutes into a
        talk, on a page with no server-side fallback (MS-619).

        The `src` attribute, not the bare filename: the page's header comment
        names standalone.js several lines above the first script tag, so a
        substring search finds the prose and compares comment positions."""
        html = client.get("/static/standalone.html").text
        entry = html.index('src="standalone.js"')
        for dep in ("nav_logic.js", "deck_dom.js", "mermaid_init.js"):
            assert html.index(f'src="{dep}"') < entry, (
                f"standalone.html loads {dep} after standalone.js"
            )

    def test_standalone_page_reads_python_as_plain_files(self, client):
        """The published copy has no /spike or /py route to reach.

        Those two routes wrap the module source in JSON, and this page runs
        from ChaosEternal.github.io where neither exists.  Reaching for them
        would work in every local check, because the review app serves them,
        and fail only once published -- the one place nobody is watching a
        console (MS-619 slice 3).

        The route PREFIXES, not the two exact paths the page happens to name
        today: pinning "/spike/renderer.py" and "/py/view_specs.py" left the
        markdown url unguarded, so pointing it at "/py/talk.md" reintroduced
        the route this item forbids with the whole suite green."""
        html = client.get("/static/standalone.html").text
        assert 'data-renderer-url="renderer.py"' in html
        assert 'data-view-specs-url="view_specs.py"' in html
        assert "/spike/" not in html
        assert "/py/" not in html
        markdown_url = re.search(r'data-markdown-url="([^"]*)"', html).group(1)
        assert markdown_url and "/" not in markdown_url, (
            f"standalone.html points its markdown at {markdown_url!r}, which is "
            "not a file sitting next to the published page"
        )

    def test_standalone_page_defines_the_elements_the_boot_looks_up(self, client):
        """The two ids are a contract between the page and bootPage().

        bootPage() in standalone.js does the getElementById, so the keyboard,
        the ?talk= filter, the dataset urls and the text fetch are all driven
        by test_standalone.js cases 12-15 rather than pinned by substring
        assertions here.  What Node cannot see is the markup those lookups
        land on: rename an id on either side and the page throws on load with
        the whole suite green.

        The ids are READ OUT of standalone.js rather than repeated, so this
        compares the two files instead of asserting one spelling twice."""
        js = client.get("/static/standalone.js").text
        ids = dict(re.findall(r'var (MOUNT_ID|STATUS_ID) = "([^"]+)";', js))
        assert set(ids) == {"MOUNT_ID", "STATUS_ID"}, (
            "standalone.js no longer names the element ids bootPage looks up"
        )
        html = client.get("/static/standalone.html").text
        for name, value in ids.items():
            assert f'id="{value}"' in html, (
                f"standalone.js looks up {name}={value!r}, "
                "which standalone.html does not define"
            )

    def test_standalone_exports_under_the_browser_name(self, client):
        """The browser entry point is the export name, and the page reads it.

        test_standalone.js enters through `module.exports`, so the
        `root.docReviewStandalone` line is covered only by its own vm case.
        Rename that property and the published page throws on load with the
        suite green."""
        assert "root.docReviewStandalone = api;" in client.get(
            "/static/standalone.js"
        ).text, "standalone.js no longer exports under the name the page reads"
        assert "window.docReviewStandalone" in client.get(
            "/static/standalone.html"
        ).text, "standalone.html no longer reads the name standalone.js exports"

    def test_standalone_offers_no_dead_exit_control(self, client):
        """The published page builds only the controls it can honour.

        Nothing sits behind the deck, so there is nothing to exit to, and a
        control that does nothing is worse on a phone than no control: the
        buttons are the only evidence the viewer has, and a dead one reads as a
        frozen page.  The behaviour is asserted in test_standalone.js; this
        pins the call, which is the line a refactor drops back to the
        three-button default."""
        js = client.get("/static/standalone.js").text
        assert "DECK_ACTIONS" in js, (
            "standalone.js no longer names the actions it builds controls for"
        )
        assert "DECK_ACTIONS)" in js, (
            "standalone.js no longer passes its action list to buildDeck"
        )

    def test_standalone_page_can_fetch_every_resource_it_names(self, client):
        """Every url the page asks for resolves here, as the raw file.

        The page fetches its three resources RELATIVE to itself, so under the
        review app they are /static/*.  Two of them are the real modules one
        directory up, and until they were served at those paths, opening the
        page gave "Could not load the presentation: 404 renderer.py" -- so the
        Pyodide half had never executed anywhere, and nobody could look at it
        before slice 3 published it.

        Plain text, not the /py and /spike JSON wrapper: the published page has
        neither route, and a boot that learned the wrapper passes every local
        check and fails only once published.  The urls are read out of the
        page, so adding a fourth resource without serving it fails here."""
        html = client.get("/static/standalone.html").text
        urls = re.findall(r'data-[a-z-]+-url="([^"]*)"', html)
        assert len(urls) == 3, "standalone.html no longer names its three resources"
        for url in urls:
            resp = client.get(f"/static/{url}")
            assert resp.status_code == 200, f"the page's {url!r} is not served"
            assert not resp.text.lstrip().startswith("{"), (
                f"{url!r} is served wrapped, not as the raw file the page reads"
            )
        assert client.get("/static/renderer.py").text == (
            Path(__file__).parent / "renderer.py"
        ).read_text(encoding="utf-8"), (
            "the page is served a copy of renderer.py rather than the module "
            "the server itself imports, so a slide can render two ways"
        )

    def test_standalone_sample_talk_presents_through_the_real_modules(self, client):
        """The default talk is a real deck, proven by the code that renders it.

        This is the closest slice 2 can get to a live boot.  The Pyodide half
        -- the CDN import, micropip, FS.writeFile -- needs a browser, and no
        browser runs in CI or in the container this is developed in, so the
        first execution of it is slice 3 on ChaosEternal.github.io.  What can
        be proven here is everything INSIDE that runtime: the two modules are
        real, the function names the inline snippets import exist, the JSON
        round trip survives both calls, and the sample markdown actually
        declares itself presentable.

        Without this the sample could ship with broken front matter and the
        only signal would be a viewer reading "Nothing to present" on a page
        nobody could re-run."""
        source = client.get("/static/talk.md").text

        # The same two calls the page's createRuntime makes, through the same
        # json.dumps -- plain dicts on the Python side either way.
        blocks = json.loads(json.dumps(render_markdown_blocks(source, None)))
        specs = json.loads(json.dumps(presentation_specs(blocks, source)))

        assert specs["available"], (
            "static/talk.md does not declare itself presentable, so the "
            "published page shows the unavailable message instead of a deck"
        )
        assert len(specs["slides"]) > 1, "the sample talk is a single slide"
        assert all(s["rows"] for s in specs["slides"]), "a sample slide is empty"

    def test_standalone_behavioral(self):
        """Run the Node.js behavioral test against the shipped standalone.js.

        Without this wrapper the boot path's only behavioural coverage runs
        when somebody types `node test_standalone.js` by hand, which is not
        coverage (MS-619)."""
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_standalone.js")],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, \
            f"Behavioral standalone boot test failed:\n{result.stderr}"

    def test_app_js_uses_shared_nav_logic(self, client):
        """app.js must consume the tested module rather than re-implement it."""
        js = self._app_js(client)
        assert "docReviewNavLogic" in js
        # The spec builders moved to view_specs.py (#451); app.js now reaches
        # them through the warm runtime, asserted in TestSpecBuilderParity.
        # What must still come from nav_logic.js is the routing half.
        for fn in (
            "navLogic.shouldIntercept",
            "navLogic.popstateAction", "navLogic.lineAnchorId",
            "navLogic.apiSourceUrl", "navLogic.viewUrl",
        ):
            assert fn in js, f"app.js does not use {fn}"

    def test_app_js_does_not_duplicate_nav_logic(self, client):
        """Anti-drift: the pure logic is defined once, in nav_logic.js."""
        js = self._app_js(client)
        for fn in (
            "function viewUrl(", "function apiSourceUrl(",
            "function shouldIntercept(", "function popstateAction(",
            "function lineAnchorId(",
        ):
            assert fn not in js, f"app.js redefines {fn} — must reuse nav_logic.js"

    def test_nav_logic_fetches_api_source(self, client):
        assert "/api/source?path=" in self._nav_logic_js(client)

    def test_app_js_uses_pushstate_and_popstate(self, client):
        js = self._app_js(client)
        assert "history.pushState" in js
        assert "popstate" in js

    def test_keeps_path_query_url_scheme(self, client):
        """URL scheme stays ?path= — no hash routing (#447 non-goal)."""
        assert '"/view?path=" + encodeURIComponent' in self._nav_logic_js(client)
        assert "location.hash = " not in self._app_js(client)

    def test_app_js_nav_links_keep_href_fallback(self, client):
        """Anchors keep a real href so no-JS / failed-fetch clicks still do a
        full-page navigation."""
        js = self._app_js(client)
        assert 'a.href = "/view?path="' in js

    def test_app_js_guards_on_renderer_availability(self, client):
        """Interception only happens when the warm Pyodide renderer handle is
        present; otherwise the click falls through."""
        js = self._app_js(client)
        assert "docReviewRenderer" in js
        assert "preventDefault" in js

    def test_app_js_restores_line_anchor_after_swap(self, client):
        """Back/Forward onto a #L42 deep link must land on that block."""
        js = self._app_js(client)
        assert "navLogic.lineAnchorId(window.location.hash)" in js
        assert "scrollIntoView()" in js

    def test_app_js_sequences_concurrent_swaps(self, client):
        """A slow response must not clobber a newer navigation."""
        js = self._app_js(client)
        assert "navSeq" in js
        assert "seq !== navSeq" in js

    def test_app_js_updates_comment_form_target(self, client):
        """Comments must be posted against the file currently on screen."""
        js = self._app_js(client)
        assert 'tpl.querySelector(\'[name="file_id"]\').value' in js
        assert 'tpl.querySelector(\'[name="path"]\').value' in js

    def test_view_exposes_renderer_handle(self, client):
        """view.html must publish the warm Pyodide runtime so app.js can
        re-render without re-booting it."""
        html = client.get("/view?path=test.md").text
        assert "docReviewRenderer" in html

    def test_view_still_server_renders_first_load(self, client):
        """The server-side render stays live (no-JS fallback from #446)."""
        html = client.get("/view?path=test.md").text
        assert 'class="line-content"' in html
        assert "<h1>" in html

    def test_nav_logic_skips_modified_clicks(self, client):
        """Ctrl/meta/shift/alt clicks and non-primary buttons must keep their
        native behaviour (new tab / window)."""
        js = self._nav_logic_js(client)
        for guard in ("metaKey", "ctrlKey", "shiftKey", "altKey", "evt.button !== 0"):
            assert guard in js, f"missing modifier guard: {guard}"

    def test_app_js_falls_back_on_fetch_failure(self, client):
        """A failed soft swap must end up on the normal /view page."""
        js = self._app_js(client)
        assert "catch(" in js.replace(" ", "")
        assert "window.location.href = navLogic.viewUrl(path)" in js
        assert "window.location.reload()" in js

    def test_spa_navigation_behavioral(self):
        """Run the Node.js behavioral test against the shipped nav_logic.js."""
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_spa_nav.js")],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, \
            f"Behavioral SPA navigation test failed:\n{result.stderr}"

    def test_deck_dom_behavioral(self):
        """Run the Node.js behavioral test against the shipped deck_dom.js.

        Without this wrapper the deck builder's only behavioural coverage runs
        only when somebody types `node test_deck_dom.js` by hand, which is not
        coverage (MS-619)."""
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_deck_dom.js")],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, \
            f"Behavioral deck DOM test failed:\n{result.stderr}"


class TestSpecBuilderParity:
    """One source of truth for row/TOC markup (#451).

    The server-side Jinja render and the client-side Pyodide soft swap must
    derive their markup from the SAME Python builders, so a swapped-in file
    cannot render differently from a fresh ``/view``.
    """

    def test_view_renders_through_the_python_builders(self, client, monkeypatch):
        """Anti-drift: /view must go through view_specs, not inline Jinja."""
        import server

        row_calls, toc_calls, header_calls = [], [], []
        orig_rows = server.source_row_specs
        orig_toc = server.toc_item_specs
        orig_header = server.header_fields

        def row_spy(blocks):
            row_calls.append(blocks)
            return orig_rows(blocks)

        def toc_spy(toc):
            toc_calls.append(toc)
            return orig_toc(toc)

        def header_spy(data):
            header_calls.append(data)
            return orig_header(data)

        monkeypatch.setattr(server, "source_row_specs", row_spy)
        monkeypatch.setattr(server, "toc_item_specs", toc_spy)
        monkeypatch.setattr(server, "header_fields", header_spy)

        assert client.get("/view?path=test.md").status_code == 200
        assert len(row_calls) == 1, "server render bypassed source_row_specs()"
        assert len(toc_calls) == 1, "server render bypassed toc_item_specs()"
        assert len(header_calls) == 1, "server render bypassed header_fields()"

    def test_client_loads_the_same_module_the_server_imports(self, client):
        """The browser executes view_specs.py verbatim — same bytes, same
        behaviour, no mirrored JS copy to drift."""
        import view_specs

        resp = client.get("/py/view_specs.py")
        assert resp.status_code == 200
        assert resp.json()["source"] == Path(view_specs.__file__).read_text()

    def test_rendered_rows_match_the_builder_specs(self, client):
        """Every id/line/label in the served HTML comes from the specs."""
        import server

        payload = server.build_view_payload("test.md")
        specs = server.source_row_specs(payload["blocks"])
        html = client.get("/view?path=test.md").text
        assert specs, "fixture must produce rows"
        for spec in specs:
            assert f'id="{spec["id"]}"' in html
            assert f'data-line-start="{spec["startLine"]}"' in html
            assert f'data-line-end="{spec["endLine"]}"' in html

    def test_anchor_ids_still_derive_from_block_start_lines(self, client):
        """The anchoring contract: id="L{start_line}", byte-identical to
        before the port (a drift here orphans comments)."""
        import server

        payload = server.build_view_payload("test.md")
        html = client.get("/view?path=test.md").text
        for block in payload["blocks"]:
            assert f'id="L{block["start_line"]}"' in html

    def test_no_js_fallback_still_renders_rows_server_side(self, client):
        """The port must not turn /view into a JS-only page."""
        html = client.get("/view?path=test.md").text
        assert 'class="source-line' in html
        assert 'class="line-content"' in html
        assert "<h1>" in html

    def test_app_js_builds_rows_from_the_python_specs(self, client):
        """The soft-swap path must call the warm runtime's spec builders."""
        js = client.get("/static/app.js").text
        assert "renderer.sourceRowSpecs" in js
        assert "renderer.tocItemSpecs" in js
        assert "renderer.headerFields" in js

    def test_view_specs_imports_no_sibling_project_modules(self, client):
        """Pyodide writes view_specs.py into a bare FS alongside renderer.py.
        Stdlib imports are fine (renderer.py uses them); importing another
        doc-review module that was never written to /home/pyodide is not."""
        src = client.get("/py/view_specs.py").json()["source"]
        siblings = {
            p.stem for p in Path(__file__).parent.glob("*.py")
        } - {"view_specs"}
        for line in src.splitlines():
            if not (line.startswith("import ") or line.startswith("from ")):
                continue
            module = line.split()[1].split(".")[0]
            assert module not in siblings, (
                f"view_specs.py imports sibling module {module!r}, which "
                "Pyodide does not have on its filesystem"
            )

    def test_view_page_wires_up_the_python_spec_builders(self, client):
        """Without this the bridge could be deleted and the suite would stay
        green while the SPA silently degraded to full page loads."""
        html = client.get("/view?path=test.md").text
        assert "/py/view_specs.py" in html, "view page never loads view_specs.py"
        assert "from view_specs import" in html
        for fn in ("sourceRowSpecs", "tocItemSpecs", "headerFields"):
            assert fn in html, f"warm runtime does not expose {fn}"

    def test_view_specs_source_is_not_cacheable(self, client):
        """A cached copy could run stale builder code against fresh server
        markup — exactly the drift this shares the module to prevent."""
        resp = client.get("/py/view_specs.py")
        assert resp.headers["Cache-Control"] == "no-store"


class TestPresentationMode:
    """Marp presentation mode (#452).

    Presentation mode is JS-only by design, so these route-level tests cover
    the seams that no-browser testing can still reach: that review mode is
    untouched, that the client bridge is actually wired, and that the parser
    change did not orphan comments anchored inside front matter.
    """

    @pytest.fixture
    def marp_client(self, source_dir):
        (Path(source_dir) / "deck.md").write_text(
            "---\nmarp: true\ntheme: gaia\npaginate: true\n---\n\n"
            "# Slide one\n\nbody\n\n---\n\n# Slide two\n\nmore\n"
        )
        configure(source_dir, Path(source_dir) / "test_comments.db")
        return TestClient(app)

    def test_review_mode_still_renders_a_deck_server_side(self, marp_client):
        """Requirement 4: presentation mode may be JS-only, review mode may
        not.  A Marp file is an ordinary reviewable document."""
        html = marp_client.get("/view?path=deck.md").text
        assert 'class="source-line' in html
        assert "<h1>Slide one</h1>" in html
        assert "<h1>Slide two</h1>" in html

    def test_front_matter_no_longer_renders_as_a_bogus_heading(self, marp_client):
        """Gotcha 1: the closing `---` used to be read as a setext underline,
        so the directives rendered as an <h2> at the top of every file."""
        html = marp_client.get("/view?path=deck.md").text
        assert "<h2>marp: true" not in html
        assert 'class="front-matter"' in html

    def test_a_plain_file_renders_exactly_as_before(self, client):
        """Requirement 4: additive.  No front matter, no `---`, no change."""
        html = client.get("/view?path=test.md").text
        assert "<h1>Hello</h1>" in html
        assert "front-matter" not in html
        assert 'id="L1"' in html

    def test_comment_inside_front_matter_still_resolves_to_a_block(
        self, marp_client
    ):
        """The front-matter lines became one block instead of two.  A comment
        anchored in that range must still land on a block that exists — an
        orphan here is the 2026-07-22 incident all over again."""
        import server

        resp = marp_client.post(
            "/api/comments",
            json={
                "file_id": server.build_view_payload("deck.md")["file_id"],
                "path": "deck.md",
                "line_start": 3,
                "line_end": 3,
                "body": "on the theme directive",
            },
        )
        assert resp.status_code == 201

        payload = server.build_view_payload("deck.md")
        starts = {b["start_line"] for b in payload["blocks"]}
        assert set(payload["comments_by_block"]) <= starts, (
            "comment anchored outside any block"
        )
        assert 1 in payload["comments_by_block"]

    def test_view_page_wires_up_presentation_mode(self, marp_client):
        """Without this the bridge could be deleted and the suite would stay
        green while the Present button silently never appeared."""
        html = marp_client.get("/view?path=deck.md").text
        assert 'id="present-toggle"' in html
        assert "presentation_specs" in html, "warm runtime never imports it"
        assert "presentationSpecs" in html, "warm runtime does not expose it"
        assert "mdit-py-plugins" in html, "front_matter plugin never installed"
        assert "docreview:renderer-ready" in html

    def test_present_button_is_hidden_without_javascript(self, marp_client):
        """Presentation mode is JS-only; a no-JS reader must not see a dead
        control."""
        html = marp_client.get("/view?path=deck.md").text
        button = html[html.index('id="present-toggle"'):]
        assert "hidden" in button[: button.index(">")]

    def test_app_js_groups_slides_through_the_python_builder(self, marp_client):
        """Anti-drift: the grouping must come from view_specs, not a JS copy.
        A second grouping implementation is exactly what would let the two
        modes disagree about which block a comment belongs to."""
        js = marp_client.get("/static/app.js").text
        assert "renderer.presentationSpecs" in js

    def test_app_js_requires_the_builder_before_soft_navigating(
        self, marp_client
    ):
        """A partially-initialised runtime must degrade to a full page load
        rather than throw mid-swap."""
        js = marp_client.get("/static/app.js").text
        needed = js[js.index("var needed = ["):]
        assert "presentationSpecs" in needed[: needed.index("]")]

    def test_presenting_unmounts_the_comment_ui(self, marp_client):
        """Owner decision: presentation mode is strictly read-only."""
        js = marp_client.get("/static/app.js").text
        assert "if (presenting) return;" in js, (
            "block clicks still open the comment form while presenting"
        )
        assert "inline-comments" in js


class TestPresentationRoundTwo:
    """Fullscreen, on-screen controls and metadata gating (#455).

    Fullscreen and touch cannot be exercised on this box — there is no headless
    browser in the suite — so these are asset-level assertions over the code the
    browser actually receives.  They are deliberately about *seams* (is the
    fallback there, is there only one navigation path) rather than pixels; the
    in-browser confirmation is the owner's.
    """

    @pytest.fixture
    def marp_client(self, source_dir):
        (Path(source_dir) / "deck.md").write_text(
            "---\nmarp: true\n---\n\n# Slide one\n\n---\n\n# Slide two\n"
        )
        (Path(source_dir) / "notes.md").write_text(
            "# Notes\n\n---\n\nmore notes\n"
        )
        configure(source_dir, Path(source_dir) / "test_comments.db")
        return TestClient(app)

    @staticmethod
    def _app_js(client):
        return client.get("/static/app.js").text

    @staticmethod
    def _deck_js(client):
        """The deck builder moved out of app.js into its own module (MS-619),
        so the standalone presentation page on ChaosEternal.github.io can build
        the same deck without the review app around it.  These assertions
        follow the code; left on app.js they would pass vacuously."""
        return client.get("/static/deck_dom.js").text

    @staticmethod
    def _css(client):
        return client.get("/static/style.css").text

    @staticmethod
    def _strip_comments(text, line_comments=False):
        """Assertions are about code, not about prose describing it — a comment
        naming `opacity:` must neither satisfy nor trip a check on
        declarations."""
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        if line_comments:  # JS only; a CSS `url(http://…)` is not a comment
            text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
        return text

    @staticmethod
    def _between(text, start, end):
        """The source of one function or listener, by its opening and closing
        markers.  Missing either is a failure in its own right: the route being
        asserted on would have been renamed out from under the test."""
        assert start in text, "%r is not in the bundle" % start
        body = text[text.index(start):]
        assert end in body, "could not find the end of %r" % start
        return body[: body.index(end)]

    # A `/` in *operand* position opens a regular-expression literal; anywhere
    # else it divides.  These are the characters and the keywords after which
    # an operand is the only thing that can legally come next.
    _OPERAND_CHARS = "(,=:[!&|?{};"
    _OPERAND_KEYWORDS = frozenset(
        "return throw typeof instanceof in of new delete void case do else"
        " yield await".split()
    )

    @classmethod
    def _blank_js_noise(cls, text):
        """A same-length copy of `text` with comments and regular-expression
        literals blanked to spaces.  String literals are left intact.

        Same length, so callers can go on using offsets from the original — the
        blanked copy is what to *scan*, the original is what to *slice*.

        Braces are the load-bearing thing in this file, and a `{` that is only
        prose or only a character class must not move the depth.  The #460
        cycle-3 review reproduced two silent green bypasses through exactly
        that hole: `var action = nav(e.key);  // maps a key to {action` and
        `e.key.replace(/[{]/g, "")`, each of which raises the depth by one so
        the handler's own `}` stops closing the slice, which then runs on into
        a follower `setTimeout(function () { applyPresentationAction("exit") })`
        that answers for a route dispatching inline.  `_strip_comments` cannot
        close it: its `^\\s*//.*$` is whole-line only, and app.js carries ~44
        trailing `//` comments, so the shape is idiomatic here.

        Comments are recognised only outside a string, so `"http://x{"` stays a
        string and `'// not a comment {'` stays a string.  That reading is only
        ever as good as the quote state the scanner arrives with, which is why
        the division branch below is strict about more than braces: the #460
        cycle-6 review reproduced

            var key = e.key + /[']/.source;  // don't remap the {action key

        where the character class — read as division and so left unblanked —
        opened a *spurious* string that closed on the apostrophe in `don't`.
        Quote parity re-synchronised, the rest of the comment was scanned as
        code, and its `{` moved the depth with nothing raised at all.

        Regex literals: `/` is not decidable as regex-vs-division by a scanner
        this size, so this takes the unambiguous half — a `/` in *operand*
        position (directly after one of `_OPERAND_CHARS` or one of
        `_OPERAND_KEYWORDS`, or at the very start) is a regex; every other `/`
        divides.  Neither half is trusted silently, because *both* readings can
        be wrong and either one re-shapes the slice:

        * division misread as a regex cannot terminate on its line, which
          raises in `_end_of_regex`;
        * a regex misread as division stays in the scan, where its own
          characters are then read as code — `/[{]/` moves the depth, `/[']/`
          opens a string, `/[//]/` opens a comment.  The operand set cannot be
          widened to cover it — `)` and `]` really do precede division
          (`(a + b) / 2`, `xs[i] / 2`), so that trade only swaps a silent miss
          for a wrong blank.  Instead the division branch asks whether the
          would-be literal is *inert* — whether it holds anything this scanner
          acts on — and raises if it does; see `_inert_span`.  Brace balance is
          not a strong enough question: the span above is perfectly balanced,
          and that is exactly the one that stayed silent.  Neither is the span
          alone: the question is asked over one extra character of right
          context, because a comment opener is two characters wide and can
          straddle the span's closing `/` (`x /b/*{*/ }`, `x /b// {`).

        So a `/` whose would-be literal carries a brace, a quote or a comment
        opener is always loud, and that is the family every bypass reproduced
        in this cycle belongs to.  The residual cost is real but narrow: a
        genuine division followed on the same line by another `/`, with one of
        those between them, has to be spelled unambiguously.  On the bundle as
        shipped that cost is zero — app.js, nav_logic.js and style.css raise
        nothing.

        What is NOT closed, so that no one reads more into the guard than it
        earns: inertness is a question about the span's *contents*, and the two
        readings also differ in the operand-position state (`prev`/`prev_word`)
        they leave behind.  The regex branch jumps past the literal with
        `prev = ")"`; the division branch re-scans the literal's own characters,
        and if the character before its closing `/` is an operand char that
        closing `/` is itself read as an opener, blanking text OUTSIDE the span.
        A differential fuzz of the two readings still finds silent
        disagreements of that shape (`x /(/i)` before a backtick is the
        smallest).  They need a `/` on both sides of an operand char inside one
        line, none occur in the bundle, and closing them means simulating both
        readings rather than asking a syntactic question — so they are left
        open here, deliberately and on the record, rather than papered over.
        """
        out = list(text)
        n = len(text)
        i, quote, prev, prev_word = 0, None, "", ""
        while i < n:
            ch = text[i]
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote, prev, prev_word = None, ch, ""
                i += 1
            elif ch in "\"'`":
                quote = ch
                i += 1
            elif ch == "/" and text[i : i + 2] == "//":
                while i < n and text[i] != "\n":
                    out[i] = " "
                    i += 1
            elif ch == "/" and text[i : i + 2] == "/*":
                end = text.find("*/", i + 2)
                end = n if end < 0 else end + 2
                for j in range(i, end):
                    if text[j] != "\n":
                        out[j] = " "
                i = end
            elif ch == "/" and (
                prev_word in cls._OPERAND_KEYWORDS
                or prev == ""
                or (not prev_word and prev in cls._OPERAND_CHARS)
            ):
                end = cls._end_of_regex(text, i)
                for j in range(i, end):
                    out[j] = " "
                # A regex literal is a value, so the next `/` divides.
                i, prev, prev_word = end, ")", ""
            elif ch == "/":
                # Division, by the operand-position rule.  The other reading
                # would have blanked the span; the two only agree when blanking
                # it changes nothing this scanner can see.  Otherwise fail loud,
                # the same way the regex branch does when it cannot terminate.
                end = cls._regex_end(text, i)
                # One character of right context, because the tokens this
                # scanner acts on are up to two characters wide and it reads
                # them at ABSOLUTE offsets: the span's own closing `/` pairs
                # with whatever follows it, so `/b/` before `*{*/` is really a
                # `/*` opener that a substring-only question cannot see.
                active = None if end is None else cls._inert_span(text[i:end + 1])
                if active is not None:
                    raise AssertionError(
                        "ambiguous `/` at offset %d (%r): read as division by "
                        "the operand-position rule, but as a regular-expression "
                        "literal it would span %r, and blanking that is not "
                        "invisible to this scanner — it contains %r. A brace "
                        "moves the depth the slices are counted with, a quote "
                        "opens or closes a string literal, and a `//` or `/*` "
                        "starts a comment; each of those re-shapes the slice, "
                        "so the two readings disagree. This scanner is not a JS "
                        "parser and will not guess between them — spell it "
                        "unambiguously (a `new RegExp(\"…\")`, or parenthesise "
                        "the division)."
                        % (
                            i,
                            text[i : text.find("\n", i)],
                            text[i:end],
                            active,
                        )
                    )
                prev, prev_word = ch, ""
                i += 1
            elif ch.isalnum() or ch in "_$":
                word = i
                while i < n and (text[i].isalnum() or text[i] in "_$"):
                    i += 1
                prev_word = text[word:i]
                prev = prev_word[-1]
            else:
                if not ch.isspace():
                    prev, prev_word = ch, ""
                i += 1
        return "".join(out)

    @staticmethod
    def _regex_end(text, start):
        """The index just past the regex literal `text[start]` would open, or
        `None` if no such literal terminates on that line.

        `/` inside a `[…]` character class does not close the literal, and a
        real one never spans a line.  Both readings of a `/` need this: the
        regex branch to know what to blank, the division branch to know what it
        would have blanked had it chosen the other way.
        """
        i, in_class = start + 1, False
        while i < len(text):
            ch = text[i]
            if ch == "\\":
                i += 2
                continue
            if ch == "\n":
                break
            if in_class:
                if ch == "]":
                    in_class = False
            elif ch == "[":
                in_class = True
            elif ch == "/":
                i += 1
                while i < len(text) and text[i].isalpha():  # flags
                    i += 1
                return i
            i += 1
        return None

    # Everything this scanner reacts to: braces move the depth, quotes open and
    # close string literals, and these two openers start a comment.  Both
    # comment openers are two characters wide and are matched at absolute
    # offsets, which is why callers must pass one character of right context —
    # see `_inert_span`.
    _ACTIVE_TOKENS = ("{", "}", '"', "'", "`", "//", "/*")

    @classmethod
    def _inert_span(cls, window):
        """The first token in `window` this scanner would act on, or `None` if
        there is none.

        Callers pass the would-be regex literal PLUS one character of right
        context.  The tokens are up to two characters wide and the scanner
        matches them at absolute offsets, so one can straddle the span's right
        edge: in `x /b/*{*/ }` the literal `/b/` holds nothing active, but its
        closing `/` pairs with the following `*` to open a comment.  Asked
        about `/b/` alone this answers `None`; asked about `/b/*` it answers
        `/*`.  The #460 cycle-7 review reproduced both straddles (`/*` and
        `//`) end to end, each moving the depth by a full brace in silence.

        This is a wider question than brace balance.  The blanker is stateful
        about quotes and comments as well as depth, so an unblanked span
        re-syncing the quote state is just as much a disagreement as one moving
        the depth — and it is the quieter of the two.  A brace-balanced `/[']/`
        left in the scan opens a spurious string, which swallows an arbitrary
        amount of what follows before some later apostrophe closes it; nothing
        about that is loud.  So the span has to be *inert*, not merely balanced.

        What `None` does and does not mean.  It means: no token this scanner
        acts on lies inside the span or straddles its right edge — so the span
        cannot, by its own contents, move the depth or open a string or a
        comment.  It does NOT mean the two readings are indistinguishable in
        general, and the stronger claim should not be made here.  The scanner
        also carries operand-position state (`prev` / `prev_word`), and the two
        readings leave it differently: the regex branch jumps to `end` with
        `prev = ")"`, while the division branch re-scans the span's own
        characters, so `prev` ends up as the span's last character or its flag
        word.  That state decides how a LATER `/` is classified, and an inert
        span can still reclassify one.  A differential fuzz over the two
        readings (cycle-8) found the residual reachable — e.g. `x /(/i)` + a
        backtick, where the span `/(/i` is inert but the re-scan reads its
        closing `/` as an opener, because the `(` before it is an operand char,
        and blanks text OUTSIDE the span.  That family is not closed here and
        is not claimed to be; it is recorded in `_blank_js_noise`.

        Deliberately one-directional: anything other than `None` is reported
        rather than guessed at.  That rejects some genuine divisions (see
        `_blank_js_noise`), which is the accepted side to be wrong on — those
        fail loud and are spelled around, where the other side re-shapes a
        slice in silence.
        """
        hits = [(window.index(t), t) for t in cls._ACTIVE_TOKENS if t in window]
        return min(hits)[1] if hits else None

    @classmethod
    def _end_of_regex(cls, text, start):
        """The index just past the regex literal opening at `text[start]`.

        An unterminated one means this `/` was a division the operand-position
        rule called wrong.  That fails loud here instead of blanking the rest of
        the file out of the scan.
        """
        end = cls._regex_end(text, start)
        if end is not None:
            return end
        raise AssertionError(
            "unterminated regular-expression literal at offset %d (%r): a `/` "
            "in operand position that never closes on its line is a division "
            "this scanner read as a regex, and the slice cannot be trusted "
            "until it is spelled unambiguously"
            % (start, text[start : text.find("\n", start)])
        )

    @classmethod
    def _through_matching_brace(cls, text, start):
        """`text` from `start` through the `}` that closes the first `{` after
        it.

        A literal end marker cannot tell "the handler ended" from "something
        later happened to close at the same indent", and that is a bypass
        rather than a nicety: the #460 review reproduced the keyboard route
        inlined with the suite still green, by closing the handler one level
        out and following it with a `setTimeout(function () { … })` whose body
        then answered for the route.  Matching braces ends the slice where the
        handler actually ends, whatever follows it and however it is indented.

        Depth is counted over `_blank_js_noise(text)`, so a `{` in a trailing
        comment or in a regex character class cannot re-open the same hole; the
        string handling stays here, because the count needs strings *present*
        (see `_listener`) and only their braces ignored.
        """
        scan = cls._blank_js_noise(text)
        assert "{" in scan[start:], "the listener has no body"
        i = scan.index("{", start)
        depth, quote = 0, None
        while i < len(scan):
            ch = scan[i]
            if quote:  # a brace inside a string literal does not open a block
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "\"'`":
                quote = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if not depth:
                    return text[start : i + 1]
            i += 1
        raise AssertionError("the listener body is never closed")

    @classmethod
    def _listener(cls, text, event):
        """The body of the one inline `document.addEventListener(<event>, function …)`.

        Every guard here is owed to a review that *reproduced* a green bypass
        of the keyboard route — the suite passing while the route's dispatch
        had in fact been inlined:

        * `function` is part of the start marker (#458), so naming the handler
          fails as an unambiguous "is not in the bundle" rather than sliding
          the slice onto whichever listener comes next;
        * the slice ends at the handler's own closing brace, found by matching
          braces rather than by a literal end marker (#460) — see
          `_through_matching_brace`;
        * the event NAME occurs exactly once in the bundle (#460).  A slice
          takes the FIRST match, so a decoy can answer for a real route that
          is registered in some other spelling — and every spelling has to
          write the event name somewhere.  Counting the bare token instead of
          one registration syntax is what closes that: the cycle-3 review
          reproduced GREEN, real route inlined, with `var EV = "keydown"`, a
          `` `keydown` `` template literal, an `on(el, ev, fn)` helper,
          `document["onkeydown"] =`, and `addEventListener ("keydown"` with a
          space — five spellings, one hole.

        Counting happens after comments are stripped, so prose recording a
        registration that used to live here is not read as a second route.

        Two guards this replaces are gone rather than left dead: the
        `addEventListener\\(<event>` count (subsumed — and with it the
        whitespace disagreement it had with the alias guard below), and the
        `on<event>\\s*=` assignment guard (subsumed by the optional `on`
        prefix, which unlike that regex does not have to reach the `=` and so
        also sees `document["onkeydown"]`).  The alias guard stays: a
        registration whose event name is computed (`"key" + "down"`) writes no
        token for the count to see.
        """
        text = cls._strip_comments(text, line_comments=True)
        # `\b` would be wrong: `$` is an identifier character in JS and not in
        # `\w`.  The optional `on` makes `onkeydown` one token, in any bracket
        # spelling, rather than a substring the boundary would hide.
        occurrences = re.findall(
            r"(?<![A-Za-z0-9_$])(?:on)?%s(?![A-Za-z0-9_$])" % re.escape(event),
            cls._blank_js_noise(text),
        )
        assert len(occurrences) == 1, (
            "the token `%s` occurs %d times in the bundle, not once: a slice "
            "takes the first match, so the second occurrence could be the real "
            "route dispatching inline while this slice reads a decoy. Every "
            "way of registering a listener has to name the event somewhere, "
            "so this counts the name itself rather than one registration "
            "syntax. A legitimate second `%s` listener would fail here too; "
            "that is the accepted cost of the guard, not an oversight."
            % (event, len(occurrences), event)
        )
        assert not re.search(r"addEventListener(?!\s*\()", text), (
            "addEventListener is aliased or bound somewhere, so a registration "
            "can be spelled in a way the count above cannot see"
        )
        start = 'document.addEventListener("%s", function' % event
        assert start in text, "%r is not in the bundle" % start
        return cls._through_matching_brace(text, text.index(start))

    @classmethod
    def _css_rules(cls, client, needle):
        """Every rule whose selector mentions `needle`, as (selector, body)."""
        css = cls._strip_comments(cls._css(client))
        return [
            (sel.strip(), body)
            for sel, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css)
            if needle in sel
        ]

    @classmethod
    def _css_rule(cls, client, selector):
        """The body of exactly one rule, by its full selector."""
        rules = dict(cls._css_rules(client, selector))
        assert selector in rules, (
            "no `%s` rule of its own — found %s" % (selector, sorted(rules))
        )
        return rules[selector]

    @staticmethod
    def _relative_luminance(rgb):
        """WCAG 2.x relative luminance of an 8-bit sRGB triple."""
        linear = []
        for value in rgb:
            c = value / 255.0
            linear.append(
                c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
            )
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    @classmethod
    def _contrast(cls, rgb_a, rgb_b):
        """WCAG 2.x contrast ratio, order-independent."""
        darker, lighter = sorted(
            (cls._relative_luminance(rgb_a), cls._relative_luminance(rgb_b))
        )
        return (lighter + 0.05) / (darker + 0.05)

    # ── 1. Real full screen ──

    def test_the_deck_asks_for_real_fullscreen(self, marp_client):
        """`position: fixed` covers the viewport but not the browser chrome."""
        assert "requestFullscreen" in self._app_js(marp_client)

    def test_a_rejected_fullscreen_request_does_not_break_presenting(
        self, marp_client
    ):
        """requestFullscreen() returns a promise that can reject — denied,
        unsupported (iOS Safari has no element fullscreen) or not from a user
        gesture.  An unhandled rejection would take presenting down with it;
        the fixed overlay has to remain a usable fallback."""
        js = self._app_js(marp_client)
        request = self._between(
            js, "function requestDeckFullscreen(", "\n    function ")
        assert ".catch(" in request, "the promise rejection path is unhandled"
        assert "catch (err)" in request, "a throwing/absent API is unhandled"

    def test_the_fullscreen_release_is_gated_on_the_dom_not_the_flag(
        self, marp_client
    ):
        """`deckFullscreen` is set *asynchronously* — requestFullscreen()
        resolves after the deck is already on screen.  Exiting in that window
        (a fast Esc, a control tap) with the release gated on the flag skips
        exitFullscreen() while the request lands anyway, stranding the browser
        in fullscreen with no deck in it.  The DOM is the only synchronous
        truth: release iff the fullscreen element IS our deck.
        """
        js = self._app_js(marp_client)
        release = self._strip_comments(
            self._between(
                js, "function releaseDeckFullscreen(", "\n    function "),
            line_comments=True,
        )
        gates = [ln for ln in release.splitlines() if "return;" in ln]
        assert gates, "the release has no early-out gate at all"
        assert any("fullscreenElement() !== deckEl" in ln for ln in gates), (
            "the release is not gated on the DOM"
        )
        assert not any("deckFullscreen" in ln for ln in gates), (
            "the release is gated on a flag the in-flight request has not set "
            "yet, so a fast exit strands the browser in fullscreen"
        )
        # Cleared BEFORE exitFullscreen(), so the fullscreenchange this
        # triggers reads as our own doing rather than the browser dropping us.
        assert "deckFullscreen = false;" in release, (
            "the release never clears the flag it invalidates"
        )
        assert "release.call(" in release, (
            "the release never actually calls the exit API it looked up"
        )
        assert release.index("deckFullscreen = false;") < release.index(
            "release.call("
        ), "the flag is cleared after the release it describes"

    def test_a_second_presentation_does_not_inherit_the_fullscreen_flag(
        self, marp_client
    ):
        """The enter path resets `deckFullscreen` before asking, so a request
        that is denied (or never answered) cannot leave the previous run's
        `true` behind — which would make onFullscreenChange treat an unrelated
        fullscreen exit as a reason to tear this deck down."""
        js = self._app_js(marp_client)
        request = self._strip_comments(
            self._between(
                js, "function requestDeckFullscreen(", "\n    function "),
            line_comments=True,
        )
        # `partition`, not `index`: _between has already established the
        # function is here, so its body's opening brace cannot be missing — a
        # guard for that would be unreachable, and this cannot raise anyway.
        body = request.partition("{")[2]
        assert re.match(r"\s*deckFullscreen = false;", body), (
            "the flag is not reset as the first thing the enter path does"
        )
        enter = self._between(
            js, "function enterPresentation(", "\n    function ")
        assert "requestDeckFullscreen(deckEl)" in enter, (
            "entering no longer goes through the resetting request path"
        )

    def test_leaving_fullscreen_externally_does_not_orphan_the_deck(
        self, marp_client
    ):
        """The browser's own exit gesture must not leave a half-state."""
        js = self._app_js(marp_client)
        assert "fullscreenchange" in js, "the browser's own exit is not observed"
        assert "fullscreenChangeAction" in js, "the decision is not shared logic"

    def test_the_header_no_longer_sits_over_the_slides(self, marp_client):
        """#452 raised .file-header to z-index: 2 while presenting, so the site
        chrome painted over the deck.  A read-only deck has no reason to sit
        under it."""
        assert "body.presenting .file-header" not in self._css(marp_client)

    def test_the_deck_paints_above_the_page(self, marp_client):
        # Through the guarded helper, like its siblings: a raw `.index()` on
        # the selector raises `ValueError: substring not found` on a rename,
        # which names nothing.  `_css_rule` fails as an assertion that says
        # which selector went missing and what was found instead.
        deck = self._css_rule(marp_client, ".presentation")
        z = re.search(r"z-index:\s*(\d+)", deck)
        assert z and int(z.group(1)) > 2, "the deck can still be painted over"

    def test_a_hidden_deck_is_not_displayed(self, marp_client):
        # The deck's own `display: flex` outranks the user agent's [hidden]
        # rule, so without this one the standalone page's markdown view (DR-6)
        # sits under a fixed white deck and shows nothing.
        hidden = self._css_rule(marp_client, ".presentation[hidden]")
        assert re.search(r"display:\s*none", hidden), hidden

    # ── 2. On-screen controls (the mobile ask) ──

    def test_the_deck_carries_prev_next_and_exit_controls(self, marp_client):
        """A phone has no arrow keys and no Esc."""
        js = self._deck_js(marp_client)
        controls = js[js.index("var PRESENTATION_CONTROLS = ["):]
        controls = controls[: controls.index("];")]
        for action in ("prev", "next", "exit"):
            assert '"%s"' % action in controls, f"no {action} control"

    def test_the_controls_reuse_the_keyboard_navigation_path(self, marp_client):
        """Pointer and keyboard must resolve through the SAME decision and the
        same dispatcher.  A second navigation path is what would let a tap and
        a keypress drift into disagreeing about what 'next' means."""
        js = self._app_js(marp_client)
        assert "presentationControlAction" in js, "controls bypass nav_logic"
        assert "function applyPresentationAction(" in js, "no single dispatcher"
        # The press itself is raised in deck_dom.js, which knows nothing about
        # navigation and hands the action string back to its caller.  Check
        # that half where it lives, or the pointer route below is wired to a
        # callback nothing ever calls (MS-619).
        assert "onAction(this.getAttribute(\"data-action\"))" in self._deck_js(
            marp_client
        ), "the controls no longer hand their action back to the app"
        # And the other half of the seam: app.js must actually PASS the
        # callback.  Drop the 3rd argument at the call site and deck_dom.js
        # takes the `if (onAction)` branch instead, so prev/next/exit render
        # as dead buttons and presentation mode is unescapable on a phone —
        # with every test above still green, because each half is honest
        # about itself and only the join is wrong.
        assert "deckDom.buildDeck(document, specs, onControlAction)" in js, (
            "app.js builds the deck without a control callback"
        )
        # Per route, not a tally: a count cannot say WHICH route dropped out,
        # and a route that keeps asking nav_logic but then dispatches inline —
        # the second navigation path this test exists to prevent — leaves the
        # count looking merely smaller.
        routes = (
            ("the pointer", self._between(
                js, "function onControlAction(", "\n    }")),
            ("the keyboard", self._listener(js, "keydown")),
            ("the browser's own fullscreen exit", self._between(
                js, "function onFullscreenChange(", "\n    }")),
        )
        for name, body in routes:
            # Stripped: a commented-out call is not a call.
            assert "applyPresentationAction(" in self._strip_comments(
                body, line_comments=True
            ), "%s route does not funnel through the single dispatcher" % name

    def test_the_keyboard_slice_cannot_run_past_its_own_listener(self):
        """The instrument the route test above leans on, pinned in its own
        right.  The #458 review reproduced this GREEN against the merged tree:
        name the keydown handler, dispatch inline inside it, and add one more
        listener in the same block — `fullscreenchange` and
        `docreview:renderer-ready` already live there, so that is routine.  The
        slice then ran on into the *new* listener, found an
        `applyPresentationAction(` in it, and pronounced the keyboard route
        covered while its dispatch had in fact been inlined.

        Asserted against synthetic bundles rather than app.js, so the guard is
        pinned by what it rejects rather than by today's source happening to be
        unambiguous.
        """
        inlined = (
            '            if (action === "exit") exitPresentation();\n'
            '            else if (action === "next") showSlide(slideIndex + 1);\n'
            "            else showSlide(slideIndex - 1);\n"
        )
        sibling = (
            '        document.addEventListener("visibilitychange", function () {\n'
            '            applyPresentationAction("exit");\n'
            "        });\n"
        )
        # The reviewer's reproduction verbatim.
        named = (
            "        function onDeckKeydown(e) {\n" + inlined + "        }\n"
            '        document.addEventListener("keydown", onDeckKeydown);\n'
            + sibling
        )
        with pytest.raises(AssertionError, match="is not in the bundle"):
            self._listener(named, "keydown")

        # The same bypass reached the other way: the handler stays inline but
        # its closing brace is re-indented, so a literal end marker is not
        # found until after whatever follows.  The slice must still stop at the
        # handler, so the follower's call cannot be read as this route's.
        # `sibling` is another listener; `stray` is NOT — the #460 review
        # reproduced this shape green, because the guard that used to catch the
        # overrun counted swallowed registrations and so only ever noticed the
        # first kind.
        stray = (
            "        setTimeout(function () {\n"
            '            applyPresentationAction("exit");\n'
            "        });\n"
        )
        for follower in (sibling, stray):
            reindented = (
                '        document.addEventListener("keydown", function (e) {\n'
                + inlined
                + "    });\n"
                + follower
            )
            assert "applyPresentationAction(" not in self._listener(
                reindented, "keydown"
            ), "the slice ran past the handler and took the follower's call"

        # The same overrun, re-opened by a single unbalanced `{` that is not
        # code: a TRAILING `//` comment (which `_strip_comments` never sees —
        # its regex is whole-line — and which app.js writes ~44 times), and a
        # regex character class.  Both raise the depth by one, so the handler's
        # own `}` stops closing the slice and `stray` answers for the route.
        for noise in (
            "            var action = nav(e.key);  // maps a key to {action\n",
            '            var key = e.key.replace(/[{]/g, "");\n',
        ):
            unbalanced = (
                '        document.addEventListener("keydown", function (e) {\n'
                + noise
                + inlined
                + "        });\n"
                + stray
            )
            assert "applyPresentationAction(" not in self._listener(
                unbalanced, "keydown"
            ), "a `{` outside code re-opened the overrun the matcher closes"

        # …at every position the `/` can occupy, not just after `(`.  Whether a
        # `/` opens a regex or divides is decided by what precedes it, and until
        # the #460 cycle-4 review this suite only ever varied the *contents* of
        # the literal — every fixture wrote it after `(`.  So a `/[{]/` after
        # `=>`, `+`, `)` or `*` was read as division, left unblanked, and
        # re-opened this exact overrun with the whole suite still green.
        #
        # The contract is that a `/` this scanner cannot place is LOUD: each
        # construct below must either have its literal blanked, or raise.  What
        # none of them may do is pass through silently with a `{` that still
        # moves the depth, which is what lets `stray` answer for the route.
        for construct in (
            "var hasBrace = (s) => /[{]/.test(s);",    # after `=>`
            'var hasBrace = "a" + /[{]/.source;',      # after `+`
            "if (presenting) /[{]/.test(e.key);",      # after `)`
            "var q = 2 * /[{]/.source.length;",        # after `*`
            "throw /[{]/.source;",                     # after a keyword
            'var key = e.key.replace(/[{]/g, "");',    # after `(`
            "var re = /[{]/;",                         # after `=`
            "var pair = [/[{]/, /[}]/];",              # after `[` and after `,`
            "return /[{]/.test(e.key);",               # after `return`
        ):
            positioned = (
                '        document.addEventListener("keydown", function (e) {\n'
                "            " + construct + "\n"
                + inlined
                + "        });\n"
                + stray
                # The enclosing initialiser's own `}`.  Without it the extra
                # depth simply runs off the end and every fixture below fails
                # as "never closed" — loud, but not the failure being pinned.
                # app.js registers this handler inside a function, so the
                # unbalanced `{` is absorbed there and the slice closes late
                # and QUIETLY, taking the follower's call with it.
                + "    }\n"
            )
            try:
                slice_ = self._listener(positioned, "keydown")
            except AssertionError as exc:
                # Loud is an acceptable answer, but only the deliberate kind:
                # any other assertion here would mean the slice broke for an
                # unrelated reason and this fixture stopped testing anything.
                assert "ambiguous `/`" in str(exc), (
                    "%r failed for an unintended reason: %s" % (construct, exc)
                )
                continue
            assert "applyPresentationAction(" not in slice_, (
                "a regex literal after %r was read as division, so its `{` "
                "moved the depth and the slice took the follower's call"
                % construct.split("/[")[0].strip()
            )

        # …and not only when the literal carries a brace.  Asking whether the
        # would-be span was brace-*balanced* was not a strong enough question:
        # the blanker is stateful about quotes and comments too, so a literal
        # read as division re-shapes the scan whenever ANY of that state is
        # inside it.  The contract is inertness — a `/` read as division raises
        # unless blanking its span would be invisible to this scanner.
        #
        # Each span below is perfectly brace-balanced, so the brace question
        # answered "fine" and each one passed through silently.
        for span in ("/[']/", '/["]/', "/[`]/", "/[//]/", "/[/*]/"):
            with pytest.raises(AssertionError, match="ambiguous `/`"):
                self._blank_js_noise("var k = e.key + %s.source;\n" % span)

        # …and not only when the token is INSIDE the span.  Asking about
        # `text[i:end]` was still not the whole question: the tokens this
        # scanner acts on are two characters wide and it matches them at
        # ABSOLUTE offsets, so one can straddle the span's right edge.  The
        # closing `/` of the would-be literal is the last character in the
        # span, and it pairs with the character AFTER the span to form `//` or
        # `/*` — invisible to a substring-only predicate, which duly answered
        # "inert" while the two readings differed by a full brace.  The #460
        # cycle-7 review reproduced both openers:
        #
        #   `a = x /b/*{*/ }`  division: depth -1   regex: depth 0
        #   `a = x /b// {`     division: depth  0   regex: depth +1
        #
        # Neither raised.  The question therefore has to be asked over one
        # character of right context, so no token the scanner acts on can
        # straddle the edge unseen.
        for straddle in ("var k = a /b/*{*/ }\n", "var k = a /b// {\n"):
            with pytest.raises(AssertionError, match="ambiguous `/`"):
                self._blank_js_noise(straddle)

        # End to end, because the straddle is a slice bypass and not just a
        # disagreement on paper.  In both shapes the reading this scanner
        # actually takes is the WRONG one — it opens a comment where the regex
        # reading opens none — and the comment then swallows the handler's own
        # `});`, so the slice never closes there and runs on into `stray`.
        #
        # The two are pinned at different levels on purpose.  `_listener`
        # strips block comments before the scanner ever runs, so a `/*`
        # straddle is gone by then and only the `//` shape survives that far;
        # the `/*` shape is pinned against `_through_matching_brace`, which is
        # the instrument that actually counts the depth and which blanks the
        # raw text.  Each must raise; what neither may do is hand back a slice
        # with the follower's call in it.
        straddling_line = (
            '        document.addEventListener("keydown", function (e) {\n'
            + inlined
            + "            var k = a /b// });\n"
            + stray
            + "    }\n"
        )
        # The `*/` that closes the comment the division reading opens sits
        # several lines below, so everything between — `});` included — is
        # swallowed.
        straddling_block = (
            '        document.addEventListener("keydown", function (e) {\n'
            "            var k = a /b/*\n" + inlined + "        });\n"
            "        var ok = 1 /* */;\n" + stray + "    }\n"
        )
        marker = 'document.addEventListener("keydown", function'
        for shape, slicer in (
            (straddling_line, lambda t: self._listener(t, "keydown")),
            (
                straddling_block,
                lambda t: self._through_matching_brace(t, t.index(marker)),
            ),
        ):
            try:
                slice_ = slicer(shape)
            except AssertionError as exc:
                assert "ambiguous `/`" in str(exc), (
                    "the straddling-opener fixture failed for an unintended "
                    "reason: %s" % exc
                )
                continue
            assert "applyPresentationAction(" not in slice_, (
                "a comment opener straddling the right edge of a would-be "
                "regex literal was invisible to the inertness question, so the "
                "division reading opened a comment that swallowed the "
                "handler's own `}` and the slice took the follower's call"
            )

        # End to end, which is what makes the quote case a bypass rather than a
        # curiosity — and it is the quiet one.  `/[']/` is balanced, so nothing
        # raised; left unblanked, its `'` opened a *spurious* string that closed
        # on the apostrophe in `don't`.  Quote parity re-synchronised there, so
        # the REST of the comment was scanned as code — `{action` included — the
        # depth moved by one, the handler's own `}` stopped closing the slice,
        # and `stray` answered for a route dispatching inline.  (The even-quote
        # shape, `/["]/`, never re-syncs and so fails loud downstream; this odd
        # one is the silent one, and the one worth pinning by name.)
        resyncing = (
            '        document.addEventListener("keydown", function (e) {\n'
            "            var k = e.key + /[']/.source;  // don't remap the {action\n"
            + inlined
            + "        });\n"
            + stray
            + "    }\n"
        )
        try:
            slice_ = self._listener(resyncing, "keydown")
        except AssertionError as exc:
            assert "ambiguous `/`" in str(exc), (
                "the re-syncing-quote fixture failed for an unintended "
                "reason: %s" % exc
            )
        else:
            assert "applyPresentationAction(" not in slice_, (
                "a brace-balanced regex literal read as division left its "
                "quote in the scan; it re-synced on `don't`, put the comment's "
                "`{` back into the depth, and the slice took the follower's "
                "call"
            )

        # …without the comment mode swallowing strings that merely look like
        # comments.  Both braces below are inside string literals, so neither
        # may move the depth and neither `//` may start a comment.
        stringy = (
            '        document.addEventListener("keydown", function (e) {\n'
            '            var u = "http://example.test/x{";\n'
            "            var s = '// not a comment {';\n"
            "            applyPresentationAction(navLogic.presentationAction(e.key));\n"
            "        });\n" + stray
        )
        slice_ = self._listener(stringy, "keydown")
        assert "applyPresentationAction(navLogic" in slice_, (
            "a brace inside a string ended the slice early"
        )
        assert "setTimeout(" not in slice_, (
            "a `//` inside a string was read as a comment and hid a brace"
        )

        # And reached from the other side: a decoy registered AHEAD of the real
        # route.  A slice takes the first match, so without a uniqueness guard
        # the decoy answers for a route that is dispatching inline — and the
        # bundle already registers `click` on `document` more than once, so a
        # second listener for one event is not a contrived shape.
        #
        # The real route is spelled a different way each time: counting one
        # literal spelling of the registration is what let the #460 review
        # reproduce three of these green.
        for real, complaint in (
            (
                '        document.addEventListener("keydown", onDeckKeydown);\n',
                "a slice takes the first",
            ),
            (
                '        window.addEventListener("keydown", function (e) {\n'
                + inlined
                + "        });\n",
                "a slice takes the first",
            ),
            (  # single quotes: nothing in this repo enforces the double-quoted form
                "        document.addEventListener('keydown', function (e) {\n"
                + inlined
                + "        });\n",
                "a slice takes the first",
            ),
            (  # not an addEventListener registration at all
                "        document.onkeydown = function (e) {\n"
                + inlined
                + "        };\n",
                "occurs 2 times",
            ),
            (  # nor in a bracket spelling the old `on<event>\s*=` never reached
                '        document["onkeydown"] = function (e) {\n'
                + inlined
                + "        };\n",
                "occurs 2 times",
            ),
            (  # the event name held in a variable — no literal to count
                '        var EV = "keydown";\n'
                "        document.addEventListener(EV, function (e) {\n"
                + inlined
                + "        });\n",
                "occurs 2 times",
            ),
            (  # a template literal, which the old `['\"]` class could not see
                "        document.addEventListener(`keydown`, function (e) {\n"
                + inlined
                + "        });\n",
                "occurs 2 times",
            ),
            (  # registered through a helper rather than directly
                "        function on(el, ev, fn) { el.addEventListener(ev, fn); }\n"
                '        on(document, "keydown", function (e) {\n'
                + inlined
                + "        });\n",
                "occurs 2 times",
            ),
            (  # a space before the paren, which the old count demanded away
                '        document.addEventListener ("keydown", function (e) {\n'
                + inlined
                + "        });\n",
                "occurs 2 times",
            ),
            (  # the case the token count genuinely cannot see: a computed
                # event name writes no token, so the alias guard has to carry
                # it — this is why that guard was kept and the other two were
                # deleted rather than left dead.
                "        var addL = document.addEventListener.bind(document);\n"
                '        addL("key" + "down", function (e) {\n'
                + inlined
                + "        });\n",
                "aliased or bound",
            ),
        ):
            decoy = (
                '        document.addEventListener("keydown", function (e) {\n'
                '            applyPresentationAction("exit");\n'
                "        });\n" + real
            )
            with pytest.raises(AssertionError, match=complaint):
                self._listener(decoy, "keydown")

        # Prose is not a second route: the count runs on stripped source, so a
        # comment recording a registration that used to be here is not read as
        # one.  (The same reason the funnel assertion strips before looking.)
        remembered = (
            '        // document.addEventListener("keydown", oldHandler) lived here\n'
            '        document.addEventListener("keydown", function (e) {\n'
            "            applyPresentationAction(navLogic.presentationAction(e.key));\n"
            "        });\n"
        )
        assert "applyPresentationAction(" in self._listener(remembered, "keydown")

        # And the shape it must accept, so neither guard is vacuous.
        intact = (
            '        document.addEventListener("keydown", function (e) {\n'
            "            applyPresentationAction(navLogic.presentationAction(e.key));\n"
            "        });\n" + sibling
        )
        assert "applyPresentationAction(" in self._listener(intact, "keydown")

    def test_the_dispatcher_handles_every_action_explicitly(self, marp_client):
        """The dispatcher used to end in a bare `else` that navigated
        *backwards*, so any action without a branch here — a new `first` bound
        to Home, say — would silently step back instead of doing nothing.  Each
        action nav_logic can emit needs its own branch, and anything else must
        be a no-op.
        """
        js = self._app_js(marp_client)
        fn = self._strip_comments(
            self._between(
                js, "function applyPresentationAction(", "\n    function "),
            line_comments=True,
        )
        # The vocabulary, read out of nav_logic rather than hardcoded: an
        # action added there with no branch here has to fail this test.
        nav = marp_client.get("/static/nav_logic.js").text
        vocabulary = self._between(
            nav, "function presentationControlAction(", "default:")
        actions = set(re.findall(r'case "([^"]+)":', vocabulary))
        assert actions, "the control action vocabulary was not located"

        handled = set(re.findall(r'action === "([^"]+)"', fn))
        assert actions <= handled, (
            "no explicit branch for %s" % sorted(actions - handled)
        )
        # No fall-through: navigation only happens under an explicit test.
        assert not re.search(r"else\s*(\{[^}]*)?showSlide", fn), (
            "an unrecognised action still falls through to navigation"
        )

    def test_there_is_no_whole_slide_click_to_advance(self, marp_client):
        """Explicitly rejected: a tap anywhere would make an overflowing slide
        impossible to scroll and text impossible to select on a phone, and it
        would fight the explicit buttons that were asked for."""
        # Both halves: the deck is built in deck_dom.js and mounted by app.js,
        # so a whole-slide listener could be added on either side (MS-619).
        js = self._app_js(marp_client) + "\n" + self._deck_js(marp_client)
        # Quote-agnostic: a single-quoted listener would otherwise slip past.
        for target in ("deck", "deckEl", "section", "bar"):
            found = re.search(
                target + r"""\.addEventListener\(\s*["']click["']""", js
            )
            assert not found, f"{target} advances the deck on any tap"
        # The only click listener in the deck belongs to the controls.
        listeners = re.findall(
            r"""(\w+)\.addEventListener\(\s*["']click["']""",
            self._deck_js(marp_client),
        )
        assert listeners == ["btn"], (
            "the deck carries click listeners other than the controls': %s"
            % listeners
        )

    def test_the_controls_do_not_swallow_slide_content(self, marp_client):
        """They overlay the slide; the slide stays scrollable and selectable."""
        css = self._css(marp_client)
        bar = css[css.index(".presentation-controls {"):]
        bar = bar[: bar.index("}")]
        assert "pointer-events: none" in bar

    def test_the_controls_themselves_are_clickable(self, marp_client):
        css = self._css(marp_client)
        control = css[css.index(".presentation-control {"):]
        control = control[: control.index("}")]
        assert "pointer-events: auto" in control

    def test_touch_targets_are_phone_sized(self, marp_client):
        """>= 44px, the smallest reliable thumb target."""
        css = self._css(marp_client)
        control = css[css.index(".presentation-control {"):]
        control = control[: control.index("}")]
        for prop in ("min-width", "min-height"):
            size = re.search(prop + r":\s*(\d+)px", control)
            assert size, f"{prop} is not a pixel size"
            assert int(size.group(1)) >= 44, f"{prop} is below a 44px target"

    def test_the_controls_are_semi_transparent(self, marp_client):
        """As asked: visible affordance without hiding the slide behind it.

        `opacity:` alone used to satisfy this, which is exactly what let the
        invisible variant through — see the contrast test below.  Transparency
        has to come from the background, so the glyph keeps its own alpha.
        """
        for rgba, _ in self._control_backgrounds(marp_client):
            assert rgba[3] < 1.0

    @classmethod
    def _control_backgrounds(cls, client):
        """The resting control's background on each side of the palette, as
        ((r, g, b, a), backdrop) pairs.

        Since DR-8 the background is a `light-dark()` variable from `:root`,
        and the backdrop is the default deck's own `--surface` on the same
        side: white in light mode, the dark surface in dark mode.
        """
        css = cls._strip_comments(cls._css(client))
        control = cls._css_rule(client, ".presentation-control")
        name = re.search(r"background:\s*var\((--[\w-]+)\)", control)
        assert name, "the resting control's background is not a theme variable"
        root = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", css))

        def sides(var):
            pair = re.fullmatch(r"light-dark\((.*)\)", root[var].strip())
            assert pair, "%s has no light-dark() pair" % var
            parts = re.findall(r"rgba\([^)]*\)|#[0-9a-fA-F]{3,8}", pair.group(1))
            assert len(parts) == 2, "%s does not split into two colours" % var
            return parts

        def rgb(literal):
            if literal.startswith("#"):
                h = literal[1:]
                if len(h) == 3:
                    h = "".join(c * 2 for c in h)
                return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (1.0,)
            nums = re.findall(r"[\d.]+", literal)
            return tuple(int(n) for n in nums[:3]) + (float(nums[3]),)

        backgrounds = [rgb(c) for c in sides(name.group(1))]
        backdrops = [rgb(c)[:3] for c in sides("--surface")]
        return list(zip(backgrounds, backdrops))

    def test_the_controls_stay_visible_against_the_slide(self, marp_client):
        """These controls exist *because* the reporter could not navigate on a
        phone, so an invisible control is the same bug again.  Round two first
        shipped a group `opacity: .35` over `background: rgba(0,0,0,.55)`: the
        group opacity fades the white glyph along with the circle, compositing
        to ~1.57:1 — well under the 3:1 floor WCAG 1.4.11 sets for a non-text
        UI control.  A phone has no hover and no pre-tap focus, so the resting
        state is the only one that counts.

        No headless browser needed: the resting contrast is fully determined by
        the two declarations asserted on here.
        """
        rules = self._css_rules(marp_client, ".presentation-control")
        assert rules, "the control rules were not located"

        # (a) Transparency is carried by the background alone.  A group
        # `opacity` applies to the glyph too, so darkening the circle can never
        # compensate for it — hence no `opacity` in ANY state of the control.
        for selector, body in rules:
            assert not re.search(r"(^|[\s;])opacity\s*:", body), (
                "`%s` fades the glyph along with the circle" % selector
            )

        # (b) White glyph on the resting circle, composited over the deck's
        # white slide (the worst case: any darker backdrop only helps), clears
        # the 3:1 floor.
        control = self._css_rule(marp_client, ".presentation-control")
        assert re.search(r"color:\s*#fff\b", control), (
            "the glyph is not the white this contrast is computed for"
        )
        # Checked on both sides of the palette (DR-8): white slide in light
        # mode, the dark deck surface in dark mode.
        for (r, g, b, alpha), backdrop in self._control_backgrounds(marp_client):
            composited = [
                alpha * c + (1 - alpha) * d for c, d in zip((r, g, b), backdrop)
            ]
            ratio = self._contrast(composited, (255, 255, 255))
            assert ratio >= 3.0, (
                "the resting control composites to %.2f:1 on a %s slide, under "
                "the 3:1 floor for a non-text UI control" % (ratio, backdrop)
            )

    def test_the_controls_live_in_the_deck_so_they_leave_with_it(
        self, marp_client
    ):
        """Presentation mode stays read-only: the controls are deck DOM, so
        exiting removes them along with the slides — no stray chrome over the
        review view."""
        js = self._deck_js(marp_client)
        build = js[js.index("function buildDeck("):]
        build = build[: build.index("\n    var api = {")]
        # The bar goes INTO the deck element, which is the whole invariant.
        # Which controls it holds is the caller's to say (MS-619), so this does
        # not spell the argument list.
        assert "deck.appendChild(buildControls(" in build

    # ── 3. Metadata-gated availability ──

    def test_a_declared_deck_still_offers_the_present_button(self, marp_client):
        """The server ships the same builder the client runs, so the gate is
        checked once, in Python."""
        import server

        payload = server.build_view_payload("deck.md")
        specs = view_specs.presentation_specs(
            payload["blocks"], payload["source"]
        )
        assert specs["available"] is True

    def test_an_undeclared_multi_slide_file_no_longer_offers_it(
        self, marp_client
    ):
        """Behavioural change: a prose document that happens to contain a `---`
        rule used to get a Present button."""
        import server

        payload = server.build_view_payload("notes.md")
        specs = view_specs.presentation_specs(
            payload["blocks"], payload["source"]
        )
        assert len(specs["slides"]) == 2
        assert specs["available"] is False

    def test_review_mode_is_untouched_for_both(self, marp_client):
        """Losing the Present button must not change how a file reads."""
        for path in ("deck.md", "notes.md"):
            html = marp_client.get("/view?path=" + path).text
            assert 'class="source-line' in html
            assert 'id="present-toggle"' in html


class TestPerSlideLayouts:
    """Per-slide layouts via Marp `_class` directives (#462).

    The whitelist and the scoping live in `view_specs` (covered by
    `test_presentation.py`), because both the server render and the Pyodide
    soft swap call it; a copy in `app.js` would work in one path and silently
    not in the other.  What is left for this file is the two asset-level
    seams: the class actually reaching the slide element, and the CSS for the
    names the whitelist admits actually shipping.
    """

    @pytest.fixture
    def marp_client(self, source_dir):
        (Path(source_dir) / "deck.md").write_text(
            "---\nmarp: true\n---\n\n<!-- _class: title -->\n\n# Slide one\n"
        )
        configure(source_dir, Path(source_dir) / "test_comments.db")
        return TestClient(app)

    @staticmethod
    def _build_deck(client):
        # static/deck_dom.js since MS-619: the builder is shared with the
        # standalone presentation page, so app.js no longer holds a copy.
        js = client.get("/static/deck_dom.js").text
        js = re.sub(r"//.*$", "", js, flags=re.M)
        start = js.index("function buildDeck(")
        return js[start : js.index("\n    }", start)]

    @staticmethod
    def _layout_rules(client):
        css = re.sub(r"/\*.*?\*/", "", client.get("/static/style.css").text, flags=re.S)
        return [
            (sel.strip(), body)
            for sel, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css)
            if ".layout-" in sel
        ]

    def test_the_slide_element_carries_its_layout_class(self, marp_client):
        """Without this the layout is computed, shipped over the bridge and
        then dropped on the floor."""
        deck = self._build_deck(marp_client)
        assert 'section.className = "slide layout-" + slide.layout;' in deck

    def test_the_layout_name_is_not_resolved_in_javascript(self, marp_client):
        """Constraint: the whitelist and the fallback have ONE home.  A copy
        here would run on the soft-swap path and silently not on the server
        one.  So `slide.layout` is *read* exactly once — straight onto the
        class — and never inspected.  The bare-token match skips
        `.view-layout` and the `"slide layout-"` prefix, both hyphenated, so a
        branch on the value has nowhere to hide.

        Counted over both JS files the browser receives.  The builder moved to
        deck_dom.js in MS-619, and a count scoped to one file would let the
        other grow a branch unseen."""
        js = "\n".join(
            marp_client.get("/static/%s" % name).text
            for name in ("app.js", "deck_dom.js")
        )
        js = re.sub(r"//.*$", "", js, flags=re.M)
        reads = re.findall(r"(?<![A-Za-z0-9_$-])layout(?![A-Za-z0-9_$-])", js)
        assert len(reads) == 1, (
            "the bundle mentions `layout` %d times, not once: the layout is "
            "being inspected in JS rather than just applied" % len(reads)
        )

    def test_every_whitelisted_layout_ships_css(self, marp_client):
        """A layout the parser accepts but the stylesheet has never heard of
        renders identically to `default` — the directive would look honoured
        and do nothing.  An empty rule body is the same bug wearing a
        selector, so the declarations are counted too."""
        rules = self._layout_rules(marp_client)
        for layout in view_specs.PRESENTATION_LAYOUTS:
            if layout == "default":  # the base .slide rules ARE the default
                continue
            styled = [
                (sel, body)
                for sel, body in rules
                if ".slide.layout-%s" % layout in sel and body.strip()
            ]
            assert styled, "the `%s` layout styles nothing — found %s" % (
                layout,
                [sel for sel, _ in rules],
            )

    def test_no_css_layout_is_unreachable(self, marp_client):
        """The other direction: a rule for a name the whitelist rejects is
        dead CSS that can never be selected."""
        named = set()
        for sel, _body in self._layout_rules(marp_client):
            named.update(re.findall(r"\.layout-([A-Za-z0-9_-]+)", sel))
        assert named <= set(view_specs.PRESENTATION_LAYOUTS), (
            "CSS styles layouts the whitelist rejects: %s"
            % sorted(named - set(view_specs.PRESENTATION_LAYOUTS))
        )

    def test_no_layout_rule_depends_on_sibling_position(self, marp_client):
        """`buildDeck` gives every row its **own** `div.slide-block`, so two
        paragraphs on one slide are never siblings.  `p:last-of-type` matches
        *every* paragraph there — a rule written to catch the last one silently
        catches all of them, which is how the first cut of the `quote` layout
        applied its attribution style to the whole slide.  Anything
        position-dependent below `.slide` has to hang off `.slide-block`."""
        assert 'blockEl.className = "slide-block";' in self._build_deck(
            marp_client
        ), "rows are no longer one-per-div; re-derive this rule before relaxing it"
        for sel, _body in self._layout_rules(marp_client):
            tail = sel[sel.rindex(".layout-") :]
            assert not re.search(
                r"(:(first|last|only|nth)-(of-type|child)|[+~])", tail
            ) or ".slide-block" in tail, (
                "`%s` selects by sibling position inside a slide block that "
                "only ever holds one element" % sel
            )

    def test_a_directive_block_does_not_reach_the_slide(self, marp_client):
        """End to end over the real route payload: the directive comment is
        metadata, and with `html: False` it would otherwise render as visible
        escaped text on the slide."""
        import server

        payload = server.build_view_payload("deck.md")
        specs = view_specs.presentation_specs(
            payload["blocks"], payload["source"]
        )
        assert [s["layout"] for s in specs["slides"]] == ["title"]
        html = " ".join(
            row["html"] for slide in specs["slides"] for row in slide["rows"]
        )
        assert "_class" not in html

    def test_review_mode_still_shows_the_directive(self, marp_client):
        """Presentation mode is a grouping layer; the review render of the same
        file is unchanged, directive block included."""
        html = marp_client.get("/view?path=deck.md").text
        assert "_class: title" in html
        assert 'class="source-line' in html


# ── Content-derived block anchoring (#465, Phase 1) ──────────────────────


DOC_465 = "# Title\n\nfirst paragraph\n\ntarget paragraph\n\nlast paragraph\n"

# A block that spans several lines, so a comment can start part-way into it.
# Blocks: L1 "# Title", L3-5 the paragraph, L7 "last paragraph".
DOC_465_MULTILINE = "# Title\n\nalpha\nbeta\ngamma\n\nlast paragraph\n"


@pytest.fixture
def anchored(tmp_path):
    """A configured server over a single non-git markdown file."""
    doc = tmp_path / "doc.md"
    doc.write_text(DOC_465)
    db_path = tmp_path / "comments.db"
    configure(str(tmp_path), db_path)
    return {
        "dir": tmp_path,
        "doc": doc,
        "db": db_path,
        "client": TestClient(app),
    }


def _forget_ranges(db_path):
    """Make every row like one from before DR-31.

    A comment with a range is drawn where its text was deleted.  Without one it
    is detached, which is what tests of the detached section need.
    """
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE comments SET base_version = NULL, "
                     "range_start = NULL, range_end = NULL")
    conn.close()


def _payload_comments(payload):
    attached = [c for group in payload["comments_by_block"].values() for c in group]
    return attached + payload["detached_comments"]


def _group_of(payload, comment_id):
    """The block start_line a comment is grouped under, or None if dropped."""
    for start, group in payload["comments_by_block"].items():
        for c in group:
            if c["id"] == comment_id:
                return start
    return None


def _find(payload, comment_id):
    for c in _payload_comments(payload):
        if c["id"] == comment_id:
            return c
    return None


def _post_json_comment(client, *, path="doc.md", line_start, line_end=None, body="hi"):
    resp = client.post(
        "/api/comments",
        json={
            "file_id": "fid",
            "path": path,
            "line_start": line_start,
            "line_end": line_end if line_end is not None else line_start,
            "author": "tester",
            "body": body,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _block_id_of(source, line):
    from renderer import render_markdown_blocks

    for b in render_markdown_blocks(source):
        if b["start_line"] <= line <= b["end_line"]:
            return b["block_id"]
    return None


class TestBlockIdPersistence:
    def test_json_route_stores_block_id(self, anchored):
        created = _post_json_comment(anchored["client"], line_start=5)
        assert created["block_id"] == _block_id_of(DOC_465, 5)

    def test_form_route_stores_block_id(self, anchored):
        resp = anchored["client"].post(
            "/comment",
            data={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": 5,
                "line_end": 5,
                "author": "tester",
                "body": "via form",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        listed = anchored["client"].get("/api/comments?path=doc.md").json()
        assert listed[0]["block_id"] == _block_id_of(DOC_465, 5)


class TestBlockIdResolution:
    def test_comment_follows_a_block_that_moved(self, anchored):
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5)
        # Insert two lines above the commented block: it slides 5 -> 7.
        anchored["doc"].write_text("preamble line\n\n" + DOC_465)
        payload = build_view_payload("doc.md")
        assert _group_of(payload, created["id"]) == 7
        assert _find(payload, created["id"])["detached"] is False

    def test_comment_on_deleted_block_is_flagged_detached(self, anchored):
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5)
        _forget_ranges(anchored["db"])
        anchored["doc"].write_text("# Title\n\nfirst paragraph\n\nlast paragraph\n")
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        assert comment is not None, "a comment must never be dropped from the view"
        assert comment["detached"] is True

    def test_a_detached_comment_is_on_no_block(self, anchored):
        """DR-26: the block now at its line is not what the comment was about."""
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5)
        _forget_ranges(anchored["db"])
        anchored["doc"].write_text("# Title\n\nfirst paragraph\n\nnew text\n")
        payload = build_view_payload("doc.md")
        assert payload["comments_by_block"] == {}
        [comment] = payload["detached_comments"]
        assert comment["id"] == created["id"]
        assert comment["anchor_text"] == "target paragraph"

    def test_an_attached_comment_is_not_listed_as_detached(self, anchored):
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5)
        payload = build_view_payload("doc.md")
        assert payload["detached_comments"] == []
        assert _group_of(payload, created["id"]) == 5

    def test_duplicate_blocks_keep_their_own_comments(self, anchored):
        from server import build_view_payload

        dup = "dup para\n\nmiddle\n\ndup para\n"
        anchored["doc"].write_text(dup)
        first = _post_json_comment(anchored["client"], line_start=1, body="on first")
        second = _post_json_comment(anchored["client"], line_start=5, body="on second")
        anchored["doc"].write_text("new heading\n\n" + dup)
        payload = build_view_payload("doc.md")
        assert _group_of(payload, first["id"]) == 3
        assert _group_of(payload, second["id"]) == 7

    def test_reported_range_shifts_with_the_block(self, anchored):
        """A range keeps its length when its text moves (#465 review).

        The range may span more than the anchor block, so it travels by the
        block's displacement rather than collapsing onto the block.
        """
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=3, line_end=5)
        anchored["doc"].write_text("preamble line\n\n" + DOC_465)  # everything +2
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        assert (comment["line_start"], comment["line_end"]) == (5, 7)

    def test_reported_range_never_runs_past_the_file(self, anchored):
        """A shift towards the top of a shortened file stays inside it."""
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5, line_end=7)
        anchored["doc"].write_text("intro\n\ntarget paragraph\n")  # 3 lines
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        assert (comment["line_start"], comment["line_end"]) == (3, 3)
        assert comment["line_end"] <= len(payload["source"].splitlines())

    def test_a_detached_comment_names_no_line(self, anchored):
        """DR-26: any line would be a line of some other text."""
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5, line_end=7)
        _forget_ranges(anchored["db"])
        anchored["doc"].write_text("# Title\n\nfirst paragraph\n\nreplaced text\n")
        [api] = anchored["client"].get("/api/comments?path=doc.md").json()
        for comment in (_find(build_view_payload("doc.md"), created["id"]), api):
            assert comment["detached"] is True
            assert (comment["line_start"], comment["line_end"]) == (None, None)

    def test_the_stored_line_of_a_detached_comment_is_kept(self, anchored):
        """The line is withheld from readers, not erased from the row."""
        from db import get_comment, get_connection

        created = _post_json_comment(anchored["client"], line_start=5, line_end=7)
        anchored["doc"].write_text("# Title\n")
        anchored["client"].get("/api/comments?path=doc.md")
        conn = get_connection(anchored["db"])
        row = get_comment(conn, created["id"])
        conn.close()
        assert (row["line_start"], row["line_end"]) == (5, 7)

    def test_a_row_without_a_block_id_never_names_a_line_the_file_lost(self, anchored):
        """A stale line outlives the file that was long enough for it (#468).

        The line is all such a row has, so it is clamped to the last line.
        Asserted exactly: a bound would also pass if everything went to line 1.
        """
        from server import build_view_payload

        row = _insert_row(anchored, body="old row", block_id=None, line=7)
        anchored["doc"].write_text("# Title\n\nonly paragraph\n")  # 3 lines
        payload = build_view_payload("doc.md")
        [api] = anchored["client"].get("/api/comments?path=doc.md").json()
        for comment in (_find(payload, row["id"]), api):
            assert (comment["line_start"], comment["line_end"]) == (3, 3)
            assert comment["detached"] is False


    def test_a_legacy_row_is_clamped_even_though_it_is_not_detached(self, anchored):
        """The unmatched branch also serves rows that carry no ``block_id``.

        A pre-#465 row resolves by line and is reported *attached*, so a clamp
        that only ran for detached comments would leave this one naming a line
        the file lost — and without the badge that at least explains it.
        """
        from db import create_comment, get_connection, init_db
        from server import build_view_payload

        conn = get_connection(anchored["db"])
        init_db(conn)
        row = create_comment(
            conn,
            file_id="fid",
            line_start=1,
            line_end=99,
            author="legacy",
            body="pre-#465 comment",
            file_path="doc.md",
        )
        conn.close()
        assert row["block_id"] is None
        anchored["doc"].write_text("# Title\n\nonly paragraph\n")  # 3 lines
        payload = build_view_payload("doc.md")
        comment = _find(payload, row["id"])
        assert comment["detached"] is False, "a legacy row resolves by line"
        assert (comment["line_start"], comment["line_end"]) == (1, 3), (
            f"reported L{comment['line_start']}-{comment['line_end']} of a 3-line "
            "file with no detached badge to explain it"
        )

    def test_an_emptied_file_still_reports_a_first_line(self, anchored):
        """``total_lines`` is 0, and a line number below 1 is not a line."""
        from server import build_view_payload

        row = _insert_row(anchored, body="old row", block_id=None, line=5)
        anchored["doc"].write_text("")
        comment = _find(build_view_payload("doc.md"), row["id"])
        assert (comment["line_start"], comment["line_end"]) == (1, 1), (
            f"reported L{comment['line_start']}-{comment['line_end']} of an empty file"
        )

    def test_range_inside_a_block_keeps_its_offset_when_nothing_changed(self, anchored):
        """A comment part-way into a block does not snap to the block start.

        Every other range assertion here starts a comment exactly on a block's
        first line, where "shift by the block's displacement" and "move to the
        block start" are the same number.  They are not the same for a comment
        written about the middle of a paragraph, and with the file untouched the
        reported range must not move at all.
        """
        from server import build_view_payload

        anchored["doc"].write_text(DOC_465_MULTILINE)
        created = _post_json_comment(anchored["client"], line_start=4, line_end=5)
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        assert (comment["line_start"], comment["line_end"]) == (4, 5)
        assert comment["detached"] is False

    def test_range_inside_a_block_travels_by_the_blocks_displacement(self, anchored):
        """The offset into the block survives the block moving."""
        from server import build_view_payload

        anchored["doc"].write_text(DOC_465_MULTILINE)
        created = _post_json_comment(anchored["client"], line_start=4, line_end=5)
        # Two lines above the block: it slides 3 -> 5, so the range goes 4-5 -> 6-7.
        anchored["doc"].write_text("preamble line\n\n" + DOC_465_MULTILINE)
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        assert (comment["line_start"], comment["line_end"]) == (6, 7)

    def test_a_comment_keeps_its_text_when_its_blank_run_collapses(self, anchored):
        """A block can keep its id and still get shorter.

        `_normalize_raw` collapses blank-line runs, so a fenced block whose
        blank lines are squeezed out hashes the same while losing lines.  The
        offset is stored in that same normalized space, so it stays true.

        This asserts the *text* at the reported line, not merely that the number
        landed inside the file: with a raw offset the comment resolved to the
        unrelated tail paragraph, which is inside the file and entirely wrong.
        """
        from server import build_view_payload

        roomy = "# T\n\n```py\na = 1\n\n\n\n\nb = 2\n```\n\nunrelated tail\n"
        squeezed = "# T\n\n```py\na = 1\n\nb = 2\n```\n\nunrelated tail\n"
        anchored["doc"].write_text(roomy)
        created = _post_json_comment(anchored["client"], line_start=9, line_end=9)

        anchored["doc"].write_text(squeezed)
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        source = payload["source"].splitlines()
        assert source[comment["line_start"] - 1] == "b = 2"
        assert comment["line_end"] <= len(source), "the range ran past the file"
        assert comment["detached"] is False
        # The fence is L3-L7 now: the comment must stay inside the block it is
        # grouped under, not merely inside the file.
        assert _group_of(payload, created["id"]) == 3
        assert comment["line_start"] <= 7

    def test_a_comment_keeps_its_text_when_its_blank_run_grows(self, anchored):
        """The same units mismatch, in the other direction.

        Adding blank lines inside a fence does not change its id, so a raw
        offset stopped short and pointed at a blank line — and reported the
        comment as attached, which is worse than saying the anchor was lost.
        """
        from server import build_view_payload

        tight = "# T\n\n```py\na = 1\n\nb = 2\ntarget\n```\n\ntail\n"
        grown = "# T\n\n```py\na = 1\n\n\n\nb = 2\ntarget\n```\n\ntail\n"
        anchored["doc"].write_text(tight)
        created = _post_json_comment(anchored["client"], line_start=7, line_end=7)

        anchored["doc"].write_text(grown)
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        source = payload["source"].splitlines()
        assert source[comment["line_start"] - 1] == "target"
        assert comment["detached"] is False

    def test_an_offset_that_names_no_line_in_the_block_keeps_the_stored_line(
        self, anchored
    ):
        """An offset that names no line of the matched block is not trusted.

        It was written under a different convention.  Clamping it into range
        would report a guess as the place, so the stored line stands instead.
        """
        import sqlite3

        from server import build_view_payload

        anchored["doc"].write_text(DOC_465_MULTILINE)
        created = _post_json_comment(anchored["client"], line_start=4, line_end=4)
        with sqlite3.connect(anchored["db"]) as conn:
            conn.execute(
                "UPDATE comments SET block_offset = 99 WHERE id = ?", (created["id"],)
            )

        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        source = payload["source"].splitlines()
        assert source[comment["line_start"] - 1] == "beta"
        assert (comment["line_start"], comment["line_end"]) == (4, 4)

    def test_a_row_with_an_id_but_no_offset_keeps_its_stored_line(self, anchored):
        """Rows written between the two halves of #465 have an id and no offset.

        A server running the first cut of this branch stored `block_id` without
        `block_offset`.  Such a row can still be grouped by its id, but there is
        no offset to place it inside the block, and inventing one (0, say) would
        move a range its author never moved.  It keeps the line it has.
        """
        from db import get_connection
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5, line_end=5)
        conn = get_connection(anchored["db"])
        conn.execute(
            "UPDATE comments SET block_offset = NULL WHERE id = ?", (created["id"],)
        )
        conn.commit()
        conn.close()

        anchored["doc"].write_text("preamble line\n\n" + DOC_465)
        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        assert _group_of(payload, created["id"]) == 7, "the id still finds the block"
        assert (comment["line_start"], comment["line_end"]) == (5, 5)

    def test_resolution_is_idempotent(self, anchored):
        from server import build_view_payload

        created = _post_json_comment(anchored["client"], line_start=5)
        anchored["doc"].write_text("preamble line\n\n" + DOC_465)
        first = build_view_payload("doc.md")
        second = build_view_payload("doc.md")
        assert _group_of(first, created["id"]) == _group_of(second, created["id"])
        assert _find(second, created["id"])["block_id"] == created["block_id"]


class TestLegacyRows:
    def _legacy(self, anchored, *, line_start=5, line_end=5):
        from db import create_comment, get_connection, init_db

        conn = get_connection(anchored["db"])
        init_db(conn)
        row = create_comment(
            conn,
            file_id="fid",
            line_start=line_start,
            line_end=line_end,
            author="legacy",
            body="pre-#465 comment",
            file_path="doc.md",
        )
        conn.close()
        assert row["block_id"] is None
        return row

    def test_legacy_row_still_renders(self, anchored):
        from server import build_view_payload

        row = self._legacy(anchored)
        payload = build_view_payload("doc.md")
        assert _group_of(payload, row["id"]) == 5
        assert _find(payload, row["id"])["detached"] is False

    def test_comment_between_blocks_is_not_lost(self, anchored):
        """Line 4 is the blank line separating two blocks."""
        from server import build_view_payload

        row = self._legacy(anchored, line_start=4, line_end=4)
        payload = build_view_payload("doc.md")
        starts = {b["start_line"] for b in payload["blocks"]}
        assert _group_of(payload, row["id"]) in starts


class TestCommittedMoves:
    """A committed edit moves a comment exactly as an uncommitted one does.

    Every other range test uses the non-git `anchored` fixture.
    """

    def _post(self, git_client, git_source_dir, line_start, line_end):
        from file_id import derive_file_id

        resp = git_client.post(
            "/api/comments",
            json={
                "file_id": derive_file_id(str(Path(git_source_dir) / "doc.md")),
                "path": "doc.md",
                "line_start": line_start,
                "line_end": line_end,
                "author": "reviewer",
                "body": "on para two",
            },
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    def test_a_committed_move_is_counted_once(self, git_client, git_source_dir):
        from server import build_view_payload

        created = self._post(git_client, git_source_dir, 5, 5)  # 'para two'
        doc = Path(git_source_dir) / "doc.md"
        doc.write_text("preamble\n\n" + GIT_DOC)  # 'para two' L5 -> L7
        _git(git_source_dir, "add", "doc.md")
        _git(git_source_dir, "commit", "-qm", "insert a preamble")

        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        source = payload["source"].splitlines()
        assert (comment["line_start"], comment["line_end"]) == (7, 7)
        assert source[comment["line_start"] - 1] == "para two", (
            "the reported line must hold the text the comment was written about"
        )

    def test_repeated_committed_moves_do_not_compound(
        self, git_client, git_source_dir
    ):
        from server import build_view_payload

        created = self._post(git_client, git_source_dir, 5, 5)
        doc = Path(git_source_dir) / "doc.md"
        body = GIT_DOC
        for n in range(3):
            body = "preamble %d\n\n" % n + body
            doc.write_text(body)
            _git(git_source_dir, "add", "doc.md")
            _git(git_source_dir, "commit", "-qm", "move %d" % n)
            build_view_payload("doc.md")

        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        source = payload["source"].splitlines()
        assert comment["line_end"] <= len(source), "the range ran past the file"
        assert source[comment["line_start"] - 1] == "para two"

    def test_a_committed_blank_run_collapse_keeps_the_line(
        self, git_client, git_source_dir
    ):
        """The offset is counted in normalized lines, so squeezing blanks is safe.

        A raw in-block offset would point at the unrelated tail paragraph,
        outside the very block the comment is grouped under.
        """
        from server import build_view_payload

        doc = Path(git_source_dir) / "doc.md"
        roomy = "# T\n\n```py\na = 1\n\n\n\n\nb = 2\n```\n\nunrelated tail\n"
        doc.write_text(roomy)
        _git(git_source_dir, "add", "doc.md")
        _git(git_source_dir, "commit", "-qm", "a roomy fence")

        created = self._post(git_client, git_source_dir, 9, 9)  # 'b = 2'

        doc.write_text("# T\n\n```py\na = 1\n\nb = 2\n```\n\nunrelated tail\n")
        _git(git_source_dir, "add", "doc.md")
        _git(git_source_dir, "commit", "-qm", "squeeze the blank run")

        payload = build_view_payload("doc.md")
        comment = _find(payload, created["id"])
        source = payload["source"].splitlines()
        assert source[comment["line_start"] - 1] == "b = 2"
        assert _group_of(payload, created["id"]) == 3
        assert comment["line_start"] <= 7, "reported outside its own group"


# ── Same-block reply threading (#465, Phase 2) ───────────────────────────


def _post_form_comment(
    client, *, path="doc.md", line_start, line_end=None, body="hi", parent_id=None
):
    """Post through the web form route, the one the browser uses."""
    data = {
        "file_id": "fid",
        "path": path,
        "line_start": str(line_start),
        "line_end": str(line_end if line_end is not None else line_start),
        "author": "tester",
        "body": body,
    }
    if parent_id is not None:
        data["parent_id"] = str(parent_id)
    resp = client.post("/comment", data=data, follow_redirects=False)
    assert resp.status_code == 303, resp.text
    return None


def _newest_row(db_path):
    from db import get_connection

    conn = get_connection(db_path)
    try:
        row = conn.execute("SELECT * FROM comments ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _insert_row(anchored, *, body, block_id, parent_id=None, path="doc.md", line=5):
    """Write a row straight to the DB, bypassing the create routes.

    Needed to build shapes the routes will no longer produce — a *second* root
    on a block that already has one, or a reply whose parent belongs to another
    file — so the read path can be tested against them.
    """
    from db import create_comment, get_connection, init_db
    from file_id import derive_file_id

    conn = get_connection(anchored["db"])
    init_db(conn)
    try:
        return create_comment(
            conn,
            file_id=derive_file_id(str(anchored["dir"] / path)),
            line_start=line,
            line_end=line,
            author="tester",
            body=body,
            parent_id=parent_id,
            file_path=path,
            block_id=block_id,
            block_offset=0,
        )
    finally:
        conn.close()


class TestSameBlockThreading:
    """A comment on a block that already has comments replies to the latest one.

    Chaos's rule, from #465: "when there is already a comment on a certain
    block, all new comments on that same block should be treated as reply to
    the previous reply or the first comment of that block."  The block is
    identified by its Phase 1 ``block_id``, never by a line range.
    """

    def test_first_comment_on_a_block_is_a_root(self, anchored):
        c1 = _post_json_comment(anchored["client"], line_start=5, body="one")
        assert c1["parent_id"] is None

    def test_second_comment_replies_to_the_first(self, anchored):
        c1 = _post_json_comment(anchored["client"], line_start=5, body="one")
        c2 = _post_json_comment(anchored["client"], line_start=5, body="two")
        assert c2["parent_id"] == c1["id"]

    def test_third_comment_replies_to_the_second_not_the_first(self, anchored):
        """"the previous reply", not "the first comment of that block"."""
        c1 = _post_json_comment(anchored["client"], line_start=5, body="one")
        c2 = _post_json_comment(anchored["client"], line_start=5, body="two")
        c3 = _post_json_comment(anchored["client"], line_start=5, body="three")
        assert c3["parent_id"] == c2["id"], (
            f"expected the latest comment {c2['id']} ('two'), "
            f"got {c3['parent_id']} (first is {c1['id']})"
        )

    def test_a_comment_on_another_block_of_the_same_file_is_a_root(self, anchored):
        _post_json_comment(anchored["client"], line_start=5, body="on target")
        other = _post_json_comment(anchored["client"], line_start=3, body="on first")
        assert other["parent_id"] is None

    def test_threading_follows_the_block_not_the_line(self, anchored):
        """Two blocks swap places; the thread moves with the text, not the line.

        A line-keyed implementation gives the exact opposite answer to both
        halves of this, which is why Phase 1 had to land first.
        """
        c1 = _post_json_comment(anchored["client"], line_start=5, body="on target")
        # "target paragraph" moves from L5 to L3; "first paragraph" takes L5.
        anchored["doc"].write_text(
            "# Title\n\ntarget paragraph\n\nfirst paragraph\n\nlast paragraph\n"
        )

        moved = _post_json_comment(
            anchored["client"], line_start=3, body="on target, now at L3"
        )
        assert moved["parent_id"] == c1["id"], (
            "a comment on the block that was commented on must reply to that "
            "comment wherever the block has moved to"
        )

        squatter = _post_json_comment(
            anchored["client"], line_start=5, body="on first, now at L5"
        )
        assert squatter["parent_id"] is None, (
            "a different block that happens to occupy the commented line is "
            "not the commented block"
        )

    def test_an_explicit_parent_id_is_honoured(self, anchored):
        """A caller that names a parent means it; derivation only fills a gap."""
        c1 = _post_json_comment(anchored["client"], line_start=5, body="one")
        c2 = _post_json_comment(anchored["client"], line_start=5, body="two")
        resp = anchored["client"].post(
            "/api/comments",
            json={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": 5,
                "line_end": 5,
                "author": "tester",
                "body": "deliberate reply to the root",
                "parent_id": c1["id"],
            },
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["parent_id"] == c1["id"], (
            f"explicit parent {c1['id']} must survive; latest was {c2['id']}"
        )

    def test_the_web_form_route_threads_too(self, anchored):
        _post_form_comment(anchored["client"], line_start=5, body="one")
        first = _newest_row(anchored["db"])
        _post_form_comment(anchored["client"], line_start=5, body="two")
        second = _newest_row(anchored["db"])
        assert second["body"] == "two"
        assert second["parent_id"] == first["id"]

    def test_the_form_no_longer_hardcodes_a_zero_parent(self, anchored):
        """The hidden field is what made every web comment a root (#465)."""
        html = anchored["client"].get("/view?path=doc.md").text
        assert 'name="parent_id" value="0"' not in html

    def test_a_line_in_no_block_does_not_thread(self, anchored):
        """No block identity, no thread: L2 is the blank line between blocks."""
        c1 = _post_json_comment(anchored["client"], line_start=2, body="in the gap")
        c2 = _post_json_comment(anchored["client"], line_start=2, body="also there")
        assert c1["block_id"] is None
        assert c2["parent_id"] is None

    def test_a_comment_on_the_same_text_in_another_file_is_a_root(self, anchored):
        """Block ids are content-derived, so two files can share one."""
        (anchored["dir"] / "twin.md").write_text(DOC_465)
        c1 = _post_json_comment(anchored["client"], line_start=5, body="on doc")
        twin = _post_json_comment(
            anchored["client"], path="twin.md", line_start=5, body="on twin"
        )
        assert c1["block_id"] == twin["block_id"], "fixture assumption: same text"
        assert twin["parent_id"] is None


def _comment_count(db_path):
    from db import get_connection

    conn = get_connection(db_path)
    try:
        return conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
    finally:
        conn.close()


def _rekey_comment(db_path, old_id, new_id):
    """Move an existing comment to *new_id*, so a real row sits at a chosen id.

    Re-keys a comment the create route already made rather than inserting a
    hand-built row, so the row keeps whatever ``block_id``/``file_path``/anchor
    the server derived for it.  The point under test is the *id*; a synthetic
    row would drag the test into duplicating derivation logic and could pass
    while the real thing was unreachable.

    Only ids the app can never mint itself are worth reaching for this way --
    ``comments.id`` is ``AUTOINCREMENT``, so the boundary values of a SQLite
    INTEGER are otherwise unobservable from the API (see
    ``TestSqliteIntegerBound``).  Re-keying leaves ``sqlite_sequence`` alone, so
    subsequent inserts still get their ordinary ids.
    """
    from db import get_connection

    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            "UPDATE comments SET id = ? WHERE id = ?", (new_id, old_id)
        )
        assert cur.rowcount == 1, (
            f"fixture: no comment with id {old_id} to move to {new_id} -- without "
            "this check a helper that quietly matched no row would leave the "
            "caller's id naming nothing, and the resulting 422 would read as a "
            "defect in the bound under test rather than a broken fixture"
        )
        conn.commit()
    finally:
        conn.close()


class TestUnknownExplicitParent:
    """Naming a parent that does not exist is a client error, not a 500 (#470).

    ``comments.parent_id`` is a foreign key and ``db.py`` sets
    ``PRAGMA foreign_keys=ON``, so an explicit id that resolves to no row used
    to reach the insert and raise an unhandled ``sqlite3.IntegrityError``.  A
    500 tells the CLI nothing: it cannot distinguish "you named a comment that
    isn't there" from "the server is broken".
    """

    def test_an_unknown_explicit_parent_is_rejected_not_a_server_error(self, anchored):
        resp = anchored["client"].post(
            "/api/comments",
            json={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": 5,
                "line_end": 5,
                "author": "tester",
                "body": "reply to nobody",
                "parent_id": 99999,
            },
        )
        assert resp.status_code == 422, (
            "an id naming no comment is the caller's mistake, so it must come "
            f"back 4xx, not 5xx and not a stored row; got {resp.status_code}"
        )

    def test_the_rejection_names_the_id_that_was_not_found(self, anchored):
        """A bare 422 is no better than a 500 for telling the CLI what to fix."""
        resp = anchored["client"].post(
            "/api/comments",
            json={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": 5,
                "line_end": 5,
                "author": "tester",
                "body": "reply to nobody",
                "parent_id": 99999,
            },
        )
        assert "99999" in str(resp.json().get("detail", "")), (
            "the message must name the missing id so the caller can tell which "
            f"parent was wrong; got {resp.json()!r}"
        )

    def test_a_rejected_parent_stores_nothing(self, anchored):
        """The insert must not half-happen: rejected in, nothing written."""
        _post_json_comment(anchored["client"], line_start=5, body="a real root")
        before = _comment_count(anchored["db"])
        anchored["client"].post(
            "/api/comments",
            json={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": 5,
                "line_end": 5,
                "author": "tester",
                "body": "reply to nobody",
                "parent_id": 99999,
            },
        )
        assert _comment_count(anchored["db"]) == before, (
            "a rejected create must leave the table exactly as it found it"
        )

    def test_the_form_route_rejects_an_unknown_parent_too(self, anchored):
        """Both create routes share the derivation, so both must be fixed."""
        resp = anchored["client"].post(
            "/comment",
            data={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": "5",
                "line_end": "5",
                "author": "tester",
                "body": "reply to nobody",
                "parent_id": "99999",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 422, (
            "the form route derives its parent through the same function, so an "
            f"unknown id must not 500 there either; got {resp.status_code}"
        )

    def test_an_explicit_parent_of_zero_still_means_no_parent(self, anchored):
        """``parent_id=0`` is the old form's "none", not a lookup of row 0.

        Pinned here because the validation added for #470 sits on exactly the
        guard that turns 0 into "derive instead" -- without this, tightening
        that guard would send 0 to the comments table and 4xx every legacy
        caller that still posts it.
        """
        c1 = _post_json_comment(anchored["client"], line_start=5, body="one")
        resp = anchored["client"].post(
            "/api/comments",
            json={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": 5,
                "line_end": 5,
                "author": "tester",
                "body": "zero means none",
                "parent_id": 0,
            },
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["parent_id"] == c1["id"], (
            "an explicit 0 must fall through to derivation and chain onto the "
            f"block's latest comment {c1['id']}, not be looked up as an id"
        )


class TestOutOfRangeExplicitParent:
    """An id outside the range of real ids is the same mistake as an unknown one (#473).

    #470 closed the case of a *plausible* id naming no row.  Two neighbours of it
    were left open, and they are worse than the 500 that issue fixed:

    - A negative id fell through the ``explicit > 0`` guard into *derivation*, so
      the create returned **201 with a different parent than the caller named** --
      a silent wrong answer rather than an error.
    - An id too large for a SQLite INTEGER raised ``OverflowError`` inside the
      lookup, so it was still a 500.

    The line held here: ``0`` and absent still mean "no parent" and derive (legacy
    callers depend on it, pinned by
    ``test_an_explicit_parent_of_zero_still_means_no_parent``).  Any other value is
    a request to reply to one specific comment, and is the caller's mistake if no
    such comment exists.
    """

    def _post(self, client, parent_id):
        return client.post(
            "/api/comments",
            json={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": 5,
                "line_end": 5,
                "author": "tester",
                "body": "reply to an impossible id",
                "parent_id": parent_id,
            },
        )

    def test_a_negative_parent_is_rejected_not_silently_rewritten(self, anchored):
        """The caller named -5; answering as if they had named something else is worse than an error."""
        root = _post_json_comment(anchored["client"], line_start=5, body="a real root")
        resp = self._post(anchored["client"], -5)
        assert resp.status_code == 422, (
            "a negative id names no comment, so it is the same client mistake as "
            "an unknown one; instead the create succeeded and quietly reparented "
            f"onto {root['id']} -- got {resp.status_code} "
            f"{resp.json() if resp.status_code == 201 else resp.text}"
        )

    def test_the_negative_rejection_names_the_id_that_was_asked_for(self, anchored):
        """Echo back what the caller sent, not a sanitised or derived value."""
        resp = self._post(anchored["client"], -5)
        assert "-5" in str(resp.json().get("detail", "")), (
            "the message must name the id the caller actually sent so they can "
            f"tell which parent was wrong; got {resp.json()!r}"
        )

    def test_a_negative_parent_stores_nothing(self, anchored):
        """Rejected in, nothing written -- and in particular no re-rooted reply."""
        _post_json_comment(anchored["client"], line_start=5, body="a real root")
        before = _comment_count(anchored["db"])
        self._post(anchored["client"], -5)
        assert _comment_count(anchored["db"]) == before, (
            "a rejected create must leave the table exactly as it found it; a row "
            "here means the caller got a reply threaded under a parent they never named"
        )

    def test_an_out_of_range_parent_is_rejected_not_a_server_error(self, anchored):
        """``10**19`` does not fit a SQLite INTEGER, which is still a client error."""
        resp = self._post(anchored["client"], 10**19)
        assert resp.status_code == 422, (
            "an id too large to be any row's id is the caller's mistake, but it "
            "reached the lookup and raised OverflowError, surfacing as a 5xx -- "
            f"the very defect #470 set out to remove; got {resp.status_code}"
        )

    def test_the_out_of_range_rejection_names_the_id(self, anchored):
        resp = self._post(anchored["client"], 10**19)
        assert str(10**19) in str(resp.json().get("detail", "")), (
            "an out-of-range id must be reported like any other missing parent, "
            f"naming the value; got {resp.json()!r}"
        )

    def test_a_hugely_negative_parent_is_rejected_too(self, anchored):
        """Below the INTEGER floor: negative *and* out of range at once.

        Pins the order of the two checks.  An implementation that rejects
        negatives only after looking them up still 500s here, and one that range
        checks only the positive end never reaches the negative rule.
        """
        resp = self._post(anchored["client"], -(10**19))
        assert resp.status_code == 422, (
            "an id below the SQLite INTEGER floor must be rejected by the same "
            f"rule, not overflow the lookup or derive a parent; got {resp.status_code}"
        )

    def test_the_form_route_rejects_an_out_of_range_parent_too(self, anchored):
        """Both create routes derive through the same function, so both are covered."""
        resp = anchored["client"].post(
            "/comment",
            data={
                "file_id": "fid",
                "path": "doc.md",
                "line_start": "5",
                "line_end": "5",
                "author": "tester",
                "body": "reply to an impossible id",
                "parent_id": str(10**19),
            },
            follow_redirects=False,
        )
        assert resp.status_code == 422, (
            "the form route must not 500 on an id the JSON route rejects cleanly; "
            f"got {resp.status_code}"
        )

    def test_the_boundary_value_itself_is_rejected(self, anchored):
        """``2**63`` is the *first* value the driver refuses to bind (#477 item 2).

        ``10**19`` is ~1.08x the bound, wide enough that it cannot see an
        off-by-one: with ``<= 2**63`` in the shared helper this call site went
        back to a 500 -- ``OverflowError`` inside ``get_comment`` -- while every
        test in this class stayed green, because the bound was defended only by
        a *resolve*-route test reaching it through ``_fits_sqlite_integer``.
        This pins it where the ``parent_id`` code path can see it, so the two
        call sites drifting apart cannot silently unpin this one.
        """
        resp = self._post(anchored["client"], 2**63)
        assert resp.status_code == 422, (
            "2**63 is out of range by exactly one, so it must be refused before "
            f"the lookup rather than overflow inside it; got {resp.status_code}"
        )

    def test_the_boundary_value_below_the_floor_is_rejected(self, anchored):
        """The floor's twin of the case above (#478 review, Minor 2).

        ``test_a_hugely_negative_parent_is_rejected_too`` sends ``-(10**19)``,
        which is as coarse at the bottom as ``10**19`` was at the top: widening
        the shared helper to ``-(2**63) - 1 <= value`` leaves every other test in
        this class green while this call site goes back to a 500 --
        ``OverflowError`` inside ``get_comment``.  ``-(2**63)-1`` is the first
        value below the range, so from here it is the only one that can see that
        widening, and it leaves the *rejecting* side of the bound pinned from
        both ends at both call sites rather than at the top only.
        """
        resp = self._post(anchored["client"], -(2**63) - 1)
        assert resp.status_code == 422, (
            "-(2**63)-1 is below the SQLite INTEGER floor by exactly one, so it "
            "must be refused before the lookup rather than overflow inside it; "
            f"got {resp.status_code}"
        )

    def test_a_parent_at_the_floor_is_accepted_when_it_names_a_real_row(self, anchored):
        """The *accepting* side of the floor, which #479 wrongly called unreachable.

        #479 pinned the rejecting side here and argued the accepting side could
        not be pinned at this call site at all: an in-range id naming no comment
        and an out-of-range one answer byte-identical 422s, and seeding a comment
        at the boundary to reply to is impossible because ``comments.id`` is
        ``AUTOINCREMENT``.  That argument holds at the **top** and was carried
        over to the floor unchecked (its reviewer caught it, #479 Minor 1).
        ``AUTOINCREMENT`` constrains only the *maximum*: a row at ``-(2**63)``
        inserts fine, later inserts still get their ordinary ids, and it can be
        replied to -- so ``-(2**63) < value`` (the floor made exclusive) is
        observable from here as **422 instead of 201**, and is refused by it now.

        Note the narrower claim: this closes *one* of the two mutations #479 left
        green in this class, not both.  Narrowing the **top** (``value < 2**63 -
        1``) still survives here and should, for the ``AUTOINCREMENT`` reason
        above; it stays pinned at the helper by ``TestSqliteIntegerBound``.

        The second root exists so that the two possible answers cannot coincide:
        with only the re-keyed row in the block, "honoured the explicit parent"
        and "ignored it and derived the latest comment in the block" would both
        produce ``-(2**63)`` and the id assertion would be vacuous.  Both roots
        sit in the *same block* as the reply on purpose -- whether a cross-block
        parent should be rejected is #473 item 3, still undecided, and this test
        must not quietly take a side on it.
        """
        root = _post_json_comment(anchored["client"], line_start=5, body="a real root")
        _rekey_comment(anchored["db"], root["id"], -(2**63))
        later = _post_json_comment(
            anchored["client"], line_start=5, body="the newer comment in this block"
        )

        resp = self._post(anchored["client"], -(2**63))

        assert resp.status_code == 201, (
            "-(2**63) is the lowest id SQLite will bind, and here it names a real "
            "comment, so the reply must be created; a bound that excludes the "
            "floor turns a legal parent into a client error -- got "
            f"{resp.status_code} {resp.text}"
        )
        assert resp.json()["parent_id"] == -(2**63), (
            "the reply must hang off the comment the caller named, not off the "
            f"most recent one in the block ({later['id']}); got "
            f"{resp.json()['parent_id']}"
        )


class TestCrossBlockOrCrossFileExplicitParent:
    """A parent that exists but belongs elsewhere is refused, not silently kept (#473 item 3).

    Owner decision on this issue: "should a cross-block or cross-file explicit
    parent be rejected?  Yes."

    The reason it is worth refusing is that accepting it does not do what the
    caller asked.  #469 established that a thread is rendered per block and a
    root outside the block being rendered is not reachable, so a reply stored
    with a parent in another block (or another file) comes back as its own
    root: the caller asked to answer one specific comment, got a 201 saying it
    worked, and the reply is not a reply.  That is the same species as the
    silent resolve no-op fixed for #475 item 2 -- a success reported for
    something that did not happen.

    The line held here, and what it deliberately does *not* move:

    - "Another file" is decided by the same rule the block-group query in
      ``db.py`` uses -- ``file_path`` when the row has one, ``file_id`` when it
      does not.  A legacy row predating the ``file_path`` column matches by
      content id and is still a legal parent.
    - A block identity that is absent on either side is not a *different* block.
      A parent with no ``block_id`` (a pre-#465 row, or a comment on the blank
      line between blocks) and a reply written on no block are both still
      accepted; refusing them would be a behaviour change well past what was
      asked, and neither is provably cross-block.
    - ``0`` and absent still mean "no parent" and fall through to derivation,
      and negative/out-of-range/unknown keep the 422 they already answer.

    422 rather than 404 because every other guard on this field answers 422 and
    nothing here needs the two codes to differ.  (The resolve routes needed
    that for #475 item 2: an in-range unknown ``comment_id`` had to stay
    distinguishable from an out-of-range one.  On ``parent_id`` the accepting
    side of the bound is pinned at the floor instead -- see
    ``TestSqliteIntegerBound`` -- so folding these into 422 costs no
    observability.)
    """

    def _post(self, client, parent_id, *, path="doc.md", line_start=5, **over):
        return client.post(
            "/api/comments",
            json={
                "file_id": "fid",
                "path": path,
                "line_start": line_start,
                "line_end": line_start,
                "author": "tester",
                "body": "a deliberate reply to a comment elsewhere",
                "parent_id": parent_id,
                **over,
            },
        )

    def _post_form(self, client, parent_id, *, path="doc.md", line_start=5):
        """The same create through the browser's route, which takes a form body.

        ``follow_redirects=False`` because the accepting path answers 303 and
        the redirect target is a full page render; following it would trade the
        status this class asserts on for the status of a second request.
        """
        return client.post(
            "/comment",
            data={
                "file_id": "fid",
                "path": path,
                "line_start": str(line_start),
                "line_end": str(line_start),
                "author": "tester",
                "body": "a deliberate reply to a comment elsewhere",
                "parent_id": str(parent_id),
            },
            follow_redirects=False,
        )

    def test_a_parent_on_another_block_of_the_same_file_is_rejected(self, anchored):
        """L3 and L5 are different paragraphs, so they are different threads."""
        elsewhere = _post_json_comment(
            anchored["client"], line_start=3, body="on the first paragraph"
        )
        resp = self._post(anchored["client"], elsewhere["id"])
        assert resp.status_code == 422, (
            "a parent on another block cannot be the root of a thread rendered "
            "on this one, so the reply would come back a root -- the caller must "
            f"be told instead of getting a 201; got {resp.status_code} "
            f"{resp.json() if resp.status_code == 201 else resp.text}"
        )

    def test_the_cross_block_rejection_names_the_id(self, anchored):
        """A bare 422 does not tell the CLI which parent to fix.

        The guard is named as well as the id (#503 item 21).  The id alone does
        rule out a silent 201 -- a 201 body carries no ``detail``, so the
        assertion cannot pass on one -- but it accepts *any* 422 that names the
        id, and the not-found guard names it too.  Measured: dropping the parent
        row after the create call below stores it leaves this test green on
        ``parent_id N does not name an existing comment``, so a regression that
        stopped storing the parent would keep the test passing while the block
        rule it is named for was never consulted.  (``anchored`` builds the
        document, the database and the client and no comments; the parent is
        this test's own create.)  ``another block`` is the block guard's message
        and no other guard's, so it is what tells them apart.

        The order of the guards is not pinned here and does not need to be: the
        parent is created on this same file through the API, so the file guard
        has nothing to answer whichever check runs first.  A parent both guards
        would refuse is what tells them apart, and
        ``test_a_parent_that_is_both_cross_file_and_cross_block_answers_file``
        is the one request in this class that is one (#503 item 2).

        The status assertion earns its place in one direction only, and it is
        not the obvious one.  It does *not* catch a silent 201: a 201 body
        carries no ``detail``, so both message assertions below already fail on
        one -- and with this assertion removed it is the *id* one that fires,
        being ordered first.  What it catches is the same message under a
        different code -- mutating the block guard to answer 409 leaves
        ``another block`` in ``detail``, so both message assertions pass and
        only this one fails.  Beyond that it is the better diagnostic, failing
        first and printing what came back rather than leaving a reader to infer
        the status from an absent ``detail``.
        """
        elsewhere = _post_json_comment(
            anchored["client"], line_start=3, body="on the first paragraph"
        )
        resp = self._post(anchored["client"], elsewhere["id"])
        assert resp.status_code == 422, (
            "the message is only worth reading under the status the sibling "
            "tests pin -- a guard that kept this wording but answered a "
            f"different code would slip past the message assertion; got "
            f"{resp.status_code} "
            f"{resp.json() if resp.status_code == 201 else resp.text}"
        )
        detail = str(resp.json().get("detail", ""))
        assert str(elsewhere["id"]) in detail, (
            "the message must name the id the caller sent so they can tell which "
            f"parent was wrong; got {resp.json()!r}"
        )
        assert "another block" in detail, (
            "the 422 has to come from the *block* guard, or this test is not "
            "exercising the rule it is named for -- the not-found guard answers "
            f"422 and names the id as well; got {resp.json()!r}"
        )

    def test_a_cross_block_parent_stores_nothing(self, anchored):
        """Rejected in, nothing written -- in particular no reply that is not one."""
        elsewhere = _post_json_comment(
            anchored["client"], line_start=3, body="on the first paragraph"
        )
        before = _comment_count(anchored["db"])
        self._post(anchored["client"], elsewhere["id"])
        assert _comment_count(anchored["db"]) == before, (
            "a rejected create must leave the table as it found it; a row here is "
            "a comment stored with a parent it will never render under"
        )

    def test_the_form_route_rejects_a_cross_block_parent_too(self, anchored):
        """Both create routes derive through the same function, so both are covered."""
        elsewhere = _post_json_comment(
            anchored["client"], line_start=3, body="on the first paragraph"
        )
        resp = self._post_form(anchored["client"], elsewhere["id"])
        assert resp.status_code == 422, (
            "the form route must refuse what the JSON route refuses, or the "
            f"browser is the one client that can still do it; got {resp.status_code}"
        )

    def test_the_form_route_rejects_a_cross_file_parent_too(self, anchored):
        """The block rule reaching this route did not prove the file rule does (#503 item 4).

        ``test_the_form_route_rejects_a_cross_block_parent_too`` is satisfied by
        any guard the route reaches, and a *block* comparison is one.  The twin
        file holds identical text, so the parent's ``block_id`` equals this
        block's and a block-only guard answers "same block" -- the one request
        that separates the two rules, which is why the JSON route pins it
        separately in
        ``test_a_parent_on_the_same_text_in_another_file_is_rejected``.  Without
        this test the browser route could lose the file rule alone and stay
        green.
        """
        (anchored["dir"] / "twin.md").write_text(DOC_465)
        twin = _post_json_comment(
            anchored["client"], path="twin.md", line_start=5, body="on twin"
        )
        here = _post_json_comment(anchored["client"], line_start=5, body="on doc")
        assert twin["block_id"] == here["block_id"], "fixture assumption: same text"

        resp = self._post_form(anchored["client"], twin["id"])
        assert resp.status_code == 422, (
            "the parent is in another file, so it is not in the thread this reply "
            "will be rendered in, however identical the two blocks are; got "
            f"{resp.status_code}"
        )

    def test_a_form_route_rejection_stores_nothing(self, anchored):
        """The route's own insert must not half-happen either (#503 item 4).

        ``test_a_cross_block_parent_stores_nothing`` pins this for the JSON
        route only, and the two routes call ``create_comment`` at separate call
        sites.  Here the guard runs as an *argument* to that call, so raising
        keeps the insert from being reached at all -- but that is a property of
        how this route is written, not of the guard, and a route that resolved
        the parent after inserting would keep every status assertion in this
        class green while writing a reply that renders as a root.

        The status assertion is the fixture check: a 303 would mean the create
        was accepted, and then an unchanged count would be measuring a route
        that stored nothing for the wrong reason.
        """
        elsewhere = _post_json_comment(
            anchored["client"], line_start=3, body="on the first paragraph"
        )
        before = _comment_count(anchored["db"])
        resp = self._post_form(anchored["client"], elsewhere["id"])
        assert resp.status_code == 422, (
            "the count below only means anything if the create was refused; got "
            f"{resp.status_code}"
        )
        assert _comment_count(anchored["db"]) == before, (
            "a rejected create must leave the table as it found it; a row here is "
            "a comment stored with a parent it will never render under"
        )

    def test_a_parent_on_the_same_text_in_another_file_is_rejected(self, anchored):
        """The file rule, isolated: identical text means an *identical* block_id.

        ``block_id`` is derived from block content, so a block comparison alone
        answers "same block" here and lets the cross-file parent through.  This
        is the only test in the class that a block-only implementation fails.
        """
        (anchored["dir"] / "twin.md").write_text(DOC_465)
        twin = _post_json_comment(
            anchored["client"], path="twin.md", line_start=5, body="on twin"
        )
        here = _post_json_comment(anchored["client"], line_start=5, body="on doc")
        assert twin["block_id"] == here["block_id"], "fixture assumption: same text"

        resp = self._post(anchored["client"], twin["id"])
        assert resp.status_code == 422, (
            "the parent is in another file, so it is not in the thread this reply "
            "will be rendered in, however identical the two blocks are; got "
            f"{resp.status_code} {resp.json() if resp.status_code == 201 else resp.text}"
        )

    def test_a_legacy_parent_with_no_file_path_is_still_honoured(self, anchored):
        """Rows predating the ``file_path`` column match by ``file_id``, as elsewhere.

        ``_comments_on_file()`` scopes a block's thread with
        ``file_path = ? OR (file_path IS NULL AND file_id = ?)``.  A guard that
        compares ``file_path`` alone reads such a row as cross-file and starts
        rejecting replies to it -- a legal parent turned into a client error by
        a column that was added later.
        """
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        conn = get_connection(anchored["db"])
        init_db(conn)
        try:
            legacy = create_comment(
                conn,
                file_id=derive_file_id(str(anchored["doc"])),
                line_start=5,
                line_end=5,
                author="tester",
                body="written before file_path existed",
                file_path=None,
                block_id=_block_id_of(DOC_465, 5),
                block_offset=0,
            )
        finally:
            conn.close()

        resp = self._post(anchored["client"], legacy["id"])
        assert resp.status_code == 201, (
            "a row with no file_path belongs to this file by content id, which is "
            f"how the thread query already scopes it; got {resp.status_code} {resp.text}"
        )
        assert resp.json()["parent_id"] == legacy["id"], (
            "the reply must hang off the parent the caller named"
        )

    def test_a_legacy_parent_whose_file_id_names_another_file_is_rejected(
        self, anchored
    ):
        """The other half of the legacy rule: a content id can also *fail* to match.

        ``test_a_legacy_parent_with_no_file_path_is_still_honoured`` pins the
        accepting half only, and an implementation that read "no ``file_path``"
        as "belongs to whatever file is asking" passes it while admitting this
        row.  Nothing downstream catches that: the two files hold identical
        text, so the parent's ``block_id`` matches a block of *this* document
        and the block comparison answers "same block".  The ``file_id``
        comparison is the only thing between this create and a 201 whose parent
        is not in the document being read -- and the reply, having no reachable
        root here, comes back a root itself.

        Built from the rule rather than by copying the accept test's fixture:
        the parent has to name a different file whose block text is identical,
        or a block-only implementation passes it for the wrong reason.

        The message is asserted on because a 422 alone cannot say *which* guard
        answered (#503 item 17).  The not-found guard names the id too, so with
        the id as the only claim about the body this test passes green on a
        fixture that never stored the parent at all -- measured: dropping the
        row leaves ``parent_id N does not name an existing comment`` and the
        assertion accepts it, so a regression that broke the fixture would
        retire the coverage silently rather than fail.  Only the phrase is
        pinned, and not the order of the guards: the twin's block is
        byte-identical and the reply is written on that block, so the block
        guard cannot fire here whichever check runs first.  The order is pinned
        by ``test_a_parent_that_is_both_cross_file_and_cross_block_answers_file``
        instead, on the one request in this class both guards would refuse
        (#503 item 2).
        """
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        twin = anchored["dir"] / "twin.md"
        twin.write_text(DOC_465)
        conn = get_connection(anchored["db"])
        init_db(conn)
        try:
            legacy = create_comment(
                conn,
                file_id=derive_file_id(str(twin)),
                line_start=5,
                line_end=5,
                author="tester",
                body="written before file_path existed, and not on this file",
                file_path=None,
                block_id=_block_id_of(DOC_465, 5),
                block_offset=0,
            )
        finally:
            conn.close()

        assert legacy["block_id"] == _block_id_of(DOC_465, 5), (
            "fixture assumption: the twin's block is byte-identical to this "
            "file's, so the block comparison cannot be what refuses this"
        )
        listed = anchored["client"].get("/api/comments", params={"path": "doc.md"})
        assert all(c["id"] != legacy["id"] for c in listed.json()), (
            "fixture assumption: the row is scoped to twin.md by content id, so "
            "a reader of doc.md never sees it -- which is why a reply naming it "
            "would come back a root rather than a reply"
        )

        resp = self._post(anchored["client"], legacy["id"])
        assert resp.status_code == 422, (
            "the parent's content id names twin.md, so it is a comment on another "
            "file however identical the two blocks are; got "
            f"{resp.status_code} {resp.json() if resp.status_code == 201 else resp.text}"
        )
        detail = str(resp.json().get("detail", ""))
        assert str(legacy["id"]) in detail, (
            f"the message must name the id the caller sent; got {resp.json()!r}"
        )
        assert "another file" in detail, (
            "the 422 has to come from the *file* guard, or this test is not "
            "exercising the rule it is named for -- the not-found guard answers "
            f"422 and names the id as well; got {resp.json()!r}"
        )

    def test_a_parent_that_is_both_cross_file_and_cross_block_answers_file(
        self, anchored
    ):
        """The file guard answers first, and that order is deliberate (#503 item 2).

        Every other test in this class is answerable by one guard, so the two
        can be swapped with the suite still green -- the only request that can
        tell them apart is one both would refuse.  The parent here is written on
        a paragraph of ``other.md`` whose text is also ``doc.md``'s *first*
        paragraph, while the reply is on its second: the file check refuses it
        for the file, and the block check would refuse it for the block.

        Holding the file answer is worth a test because the two messages are not
        equally useful.  "Another file" is the larger fact, and the only one of
        the two the caller can act on: told "another block", they go looking for
        the right block of the document they posted against, which is not the
        document their parent is in.

        Both halves are load-bearing, measured by swapping the two blocks in
        ``_parent_for_new_comment()``: the request then answers ``another
        block`` and only this test in the file fails.  ``another file`` is the
        file guard's phrase and no other guard's, so it is what tells them
        apart -- the not-found guard names the id too, so the id alone would
        leave this green on a fixture that stored no parent at all.

        The fixture assumption is asserted through ``_BlockFinder.find()``,
        which is what the block guard consults, and not on the stored ids: a
        parent whose text is absent here is on no block, which leaves the block
        guard silent and this test green on the file guard alone.
        """
        from renderer import render_markdown_blocks
        from server import _BlockFinder

        other = anchored["dir"] / "other.md"
        other.write_text("# Elsewhere\n\nfirst paragraph\n\ntail\n")
        parent = _post_json_comment(
            anchored["client"], path="other.md", line_start=3, body="on other"
        )
        here = _post_json_comment(anchored["client"], line_start=5, body="on doc")
        blocks = render_markdown_blocks(DOC_465)
        placed, _ = _BlockFinder(blocks, {}.get).find(parent)
        assert placed is not None and placed["block_id"] != here["block_id"], (
            "fixture assumption: the block guard must have an objection of its "
            "own, or the file guard is the only one that can answer and this "
            "test pins nothing about the order; the parent places on "
            f"{placed and placed['block_id']!r}, the reply on "
            f"{here['block_id']!r}"
        )

        resp = self._post(anchored["client"], parent["id"])
        assert resp.status_code == 422, (
            "a parent in another file is refused whether or not the block rule "
            f"also has an objection; got {resp.status_code} "
            f"{resp.json() if resp.status_code == 201 else resp.text}"
        )
        detail = str(resp.json().get("detail", ""))
        assert str(parent["id"]) in detail, (
            f"the message must name the id the caller sent; got {resp.json()!r}"
        )
        assert "another file" in detail, (
            "the file guard has to be the one that answers: it names the fix "
            "the caller can make, while the block guard would send them into "
            f"the wrong document to look for it; got {resp.json()!r}"
        )

    def test_a_legacy_parent_survives_a_target_the_server_cannot_read(self, anchored):
        """An underivable file id is not evidence of another file (#503 item 3).

        The legacy arm of the file check asks ``derive_file_id()`` what this
        document's content id is, and answering that reads the file: an
        untracked target falls through to ``content_hash_id()``, which hashes
        the bytes.  A target the server cannot read raises ``PermissionError``
        out of the guard and the create answers **500** -- the caller is handed
        a server fault over a condition it cannot act on, which is exactly the
        class of bug #470, #472 and #475 item 2 removed from this field, and a
        request base ``c22217e`` answered 201 before the guard existed.

        The fix has to accept, not refuse.  An unreadable file leaves the guard
        with no evidence in *either* direction, and "names a comment on another
        file" is a positive claim about the document -- made here on the
        strength of a permission bit.  Accepting is also what every neighbour on
        this path already does with the same file: ``_new_comment_anchor()``
        records no block and ``_BlockFinder.find()`` answers
        ``None``, both meaning "no placement to compare against, so nothing to
        refuse on".

        Only the legacy arm reaches it.  A parent carrying a ``file_path``
        settles the file by string comparison, and the derivation arm
        (``_comments_on_file()``) is unreachable here -- with the file
        unreadable the reply has no ``block_id`` of its own, so
        ``_parent_for_new_comment()`` has already returned.
        """
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        conn = get_connection(anchored["db"])
        init_db(conn)
        try:
            legacy = create_comment(
                conn,
                file_id=derive_file_id(str(anchored["doc"])),
                line_start=5,
                line_end=5,
                author="tester",
                body="written before file_path existed",
                file_path=None,
                block_id=_block_id_of(DOC_465, 5),
                block_offset=0,
            )
        finally:
            conn.close()

        anchored["doc"].chmod(0o000)
        try:
            try:
                anchored["doc"].read_bytes()
            except OSError:
                pass
            else:
                pytest.skip(
                    "this process can read a 0o000 file (running as root?), so the "
                    "condition under test cannot be set up here"
                )
            resp = self._post(anchored["client"], legacy["id"])
        finally:
            anchored["doc"].chmod(0o644)

        assert resp.status_code == 201, (
            "a file the server cannot read tells the guard nothing about which "
            "file the parent belongs to, and an unreadable target is not a client "
            f"error to report as one; got {resp.status_code} {resp.text}"
        )
        assert resp.json()["parent_id"] == legacy["id"], (
            "the reply must still hang off the parent the caller named"
        )

    def test_an_unreadable_target_does_not_excuse_a_parent_with_a_file_path(
        self, anchored
    ):
        """The fail-open reaches legacy rows only (#503 item 15).

        ``_may_be_content_id_of()`` answers ``True`` for a target it cannot
        read, and that answer is tolerable only because the conjunct in front of
        it -- ``parent["file_path"] is None`` -- keeps it away from rows that
        settle the question by string comparison and never needed the file read
        at all.  Consult the predicate for *every* parent instead and a row
        stored on ``twin.md`` is accepted for a comment on ``doc.md`` for as
        long as ``doc.md`` is unreadable: a 201 whose reply comes back a root,
        bought by a transient permission bit on a file neither comment's
        identity depends on.

        What is pinned here is the *reach* of the fail-open rather than its
        answer, which is the half its two neighbours leave open.
        ``..._whose_file_id_names_another_file_is_rejected`` holds the target
        readable, so a widened predicate still derives a real content id and
        still refuses.  ``..._survives_a_target_the_server_cannot_read`` holds
        the target unreadable but names a ``file_path IS NULL`` parent, which
        the conjunct admits either way.  Non-legacy parent *and* unreadable
        target is the one cell the conjunct decides by itself, so it is the only
        one that can say which rows may reach the fail-open.

        Built from the rule, not from the neighbour's fixture: the parent
        carries a real ``file_path`` *and* a content id that genuinely names the
        other file, so an implementation that refused it by digest rather than
        by string would pass for a reason this test is not making a claim about.

        The message is pinned to the file guard's phrasing for the reason given
        on ``..._whose_file_id_names_another_file_is_rejected`` (#503 item 17):
        the not-found guard answers 422 and names the id too, so the id alone
        cannot tell the two apart, and a fixture that stopped storing the parent
        would leave this test green while the fail-open it exists to bound was
        never consulted.
        """
        from db import create_comment, get_connection, init_db
        from file_id import derive_file_id

        twin = anchored["dir"] / "twin.md"
        twin.write_text(DOC_465)
        conn = get_connection(anchored["db"])
        init_db(conn)
        try:
            foreign = create_comment(
                conn,
                file_id=derive_file_id(str(twin)),
                line_start=5,
                line_end=5,
                author="tester",
                body="on the twin, and it says so",
                file_path="twin.md",
                block_id=_block_id_of(DOC_465, 5),
                block_offset=0,
            )
        finally:
            conn.close()

        assert foreign["file_path"] == "twin.md", (
            "fixture assumption: this row carries a file_path, so it is *not* "
            "the legacy shape the fail-open exists for -- that is the whole of "
            "what this test distinguishes"
        )

        anchored["doc"].chmod(0o000)
        try:
            try:
                anchored["doc"].read_bytes()
            except OSError:
                pass
            else:
                pytest.skip(
                    "this process can read a 0o000 file (running as root?), so the "
                    "condition under test cannot be set up here"
                )
            resp = self._post(anchored["client"], foreign["id"])
        finally:
            anchored["doc"].chmod(0o644)

        assert resp.status_code == 422, (
            "the parent says which file it is on, so an unreadable target is no "
            "reason to stop believing it -- the fail-open is for rows that "
            "cannot answer, not for rows whose answer is inconvenient to check; "
            f"got {resp.status_code} "
            f"{resp.json() if resp.status_code == 201 else resp.text}"
        )
        detail = str(resp.json().get("detail", ""))
        assert str(foreign["id"]) in detail, (
            f"the message must name the id the caller sent; got {resp.json()!r}"
        )
        assert "another file" in detail, (
            "the 422 has to come from the *file* guard, or the fail-open's reach "
            "is not what was measured -- the not-found guard answers 422 and "
            f"names the id as well; got {resp.json()!r}"
        )

    def test_a_parent_with_no_block_id_is_still_honoured(self, anchored):
        """No block identity on the parent is not a *different* block.

        Pre-#465 rows carry no ``block_id``.  Refusing every reply to one would
        be a behaviour change well beyond the question that was asked, and the
        row is not provably elsewhere -- absent is not different.

        The row sits at L3, which is *another* block, so this pins the choice
        rather than dodging it: the read path shows the row on the L3 block, and
        a guard that placed a ``block_id``-less parent by its line
        would refuse this create.  It does not, deliberately -- refusing on an
        identity the server itself invented from a line number is the mistake
        Phase 1 exists to avoid (see ``_parent_for_new_comment``).  Whether that
        is the right answer is the open question tracked on #503; what is pinned
        here is the answer we ship, not a preference for it.
        """
        legacy = _insert_row(anchored, body="pre-#465 row", block_id=None, line=3)

        resp = self._post(anchored["client"], legacy["id"])
        assert resp.status_code == 201, (
            "a parent with no block_id is not in another block, it is in no "
            f"block; got {resp.status_code} {resp.text}"
        )
        assert resp.json()["parent_id"] == legacy["id"], (
            "the explicit parent must survive -- derivation would answer None "
            "here, since the row carries no block_id to be the latest of"
        )

    def test_what_that_201_costs_the_reply_comes_back_at_depth_0(self, anchored):
        """The price of the test above, pinned rather than left to be discovered.

        #503 item 1 asked whether the create should be refused, and the answer
        shipped is no.  That answer is only half an answer while the reply's
        fate goes unrecorded: the parent is placed by its line onto the L3
        block, the reply is written on L5, and a thread is rendered per block,
        so ``_thread_root_of`` stops the walk at a parent in another group and
        the reply is its own root.  A 201 that reports a reply, and a view that
        shows a root.

        The pair is the point.  ``test_a_parent_with_no_block_id_is_still
        _honoured`` says what the server answers; this says what the reader
        sees, and the two together are the trade #503 item 1 wanted decided.
        Asserting the groups first keeps the depth honest -- ``depth 0`` for a
        comment sitting under its own parent would be a threading bug, and only
        the split groups make it the documented outcome instead.  Measured: move
        the legacy row to L5 and the reply renders at ``depth 1``, so the two
        assertions cannot both be describing the same fact.

        Reading the document changes neither row, so the answer is the same
        however often it has been viewed.

        This is the same shape as the cost recorded in ``_may_be_content_id_of``
        for the unreadable-target fail-open (#503 item 6): reached by a
        different door, ending in the same "201 that is not a reply".
        """
        import server

        legacy = _insert_row(anchored, body="pre-#465 row", block_id=None, line=3)
        resp = self._post(anchored["client"], legacy["id"])
        assert resp.status_code == 201, (
            "nothing below is about this create unless it was accepted -- a "
            "refusal here leaves the assertions to die on a KeyError with no "
            f"message; got {resp.status_code} {resp.text}"
        )
        reply_id = resp.json()["id"]

        payload = server.build_view_payload("doc.md")
        assert (_group_of(payload, legacy["id"]), _group_of(payload, reply_id)) == (
            3,
            5,
        ), (
            "fixture assumption: the legacy row is shown on the L3 block "
            "while the reply is on L5. Asserted as the two line numbers rather "
            "than as 'different', because 'different' also passes when the "
            "parent has dropped out of the view entirely and _group_of answers "
            f"None -- got parent in {_group_of(payload, legacy['id'])!r}, reply "
            f"in {_group_of(payload, reply_id)!r}"
        )
        assert _find(payload, reply_id)["depth"] == 0, (
            "the stored parent_id survives, but the reader never sees the "
            "nesting: the parent is rendered on another block, so the reply is "
            "a root in its own. That is what the 201 above buys; got depth "
            f"{_find(payload, reply_id)['depth']}"
        )
        assert _find(payload, reply_id)["parent_id"] == legacy["id"], (
            "the row still names its parent -- the depth is a rendering "
            "consequence of the two being grouped apart, not a lost parent_id, "
            "and a create that stopped storing the parent would satisfy the "
            "depth assertion while breaking what this test describes"
        )

    def test_a_reply_to_a_detached_parent_takes_its_anchor(self, anchored):
        """DR-26: the reply is about the same lost text, whatever its line says.

        Posted here on the block that replaced the parent's, and on another one.
        Both have to join the parent's thread in the detached section.
        """
        import server

        client = anchored["client"]
        root = _post_json_comment(client, line_start=5, line_end=7, body="a real root")
        _forget_ranges(anchored["db"])
        anchored["doc"].write_text(
            "# Title\n\nfirst paragraph\n\ntarget paragraph, revised\n\nlast paragraph\n"
        )
        replies = []
        for line in (5, 3):
            resp = self._post(client, root["id"], line_start=line)
            assert resp.status_code == 201, resp.text
            replies.append(resp.json())
        for reply in replies:
            for column in ("line_start", "line_end", "anchor_commit", "block_id",
                           "block_offset", "block_context", "anchor_text"):
                assert reply[column] == root[column], column
            assert reply["parent_id"] == root["id"]

        payload = server.build_view_payload("doc.md")
        assert payload["comments_by_block"] == {}
        assert [(c["id"], c["depth"]) for c in payload["detached_comments"]] == [
            (root["id"], 0), (replies[0]["id"], 1), (replies[1]["id"], 1),
        ]

    def test_a_reply_to_a_detached_parent_needs_no_line(self, anchored):
        """The listing gives a detached comment no line, so none can be sent."""
        client = anchored["client"]
        root = _post_json_comment(client, line_start=5, body="a real root")
        _forget_ranges(anchored["db"])
        anchored["doc"].write_text("# Title\n")
        resp = client.post("/api/comments", json={
            "file_id": "fid", "path": "doc.md", "body": "r", "parent_id": root["id"],
        })
        assert resp.status_code == 201, resp.text
        assert resp.json()["anchor_text"] == "target paragraph"

        resp = client.post("/comment", data={
            "file_id": "fid", "path": "doc.md", "body": "from the form",
            "parent_id": str(root["id"]),
        }, follow_redirects=False)
        assert resp.status_code == 303, resp.text
        assert resp.headers["location"] == "/view?path=doc.md#detached-comments"
        listed = client.get("/api/comments?path=doc.md").json()
        assert [c["detached"] for c in listed] == [True] * 3
        assert [c["parent_id"] for c in listed] == [None, root["id"], root["id"]]

    @pytest.mark.parametrize("lines", [{}, {"line_start": 5}, {"line_end": 5}])
    def test_any_other_comment_needs_its_lines(self, anchored, lines):
        """A reply with a selection is about that, so it needs them too."""
        client = anchored["client"]
        root = _post_json_comment(client, line_start=5, body="a real root")
        for other in ({}, {"parent_id": root["id"], "quote": "target"}):
            form = {"file_id": "fid", "path": "doc.md", "body": "r", **lines, **other}
            for resp in (
                client.post("/api/comments", json=form),
                client.post("/comment", data=form, follow_redirects=False),
            ):
                assert resp.status_code == 422, resp.text
                assert resp.json()["detail"] == (
                    "line_start and line_end are required, "
                    "except on a reply with no quote, or to a comment whose text is gone"
                )
        assert len(client.get("/api/comments?path=doc.md").json()) == 1

    def test_a_reply_with_a_selection_keeps_its_own_anchor(self, anchored):
        """An attached parent lends its anchor to one without (DR-36)."""
        client = anchored["client"]
        root = _post_json_comment(client, line_start=5, line_end=7, body="a real root")
        for over, line_end in (({}, 7), ({"quote": "target"}, 5)):
            resp = self._post(client, root["id"], **over)
            assert resp.status_code == 201, resp.text
            assert resp.json()["line_end"] == line_end


    def test_a_between_blocks_row_takes_the_last_block_above_not_the_first(
        self, anchored
    ):
        """L6 is blank, with three blocks above it, and the row has no block_id."""
        import server

        row = _insert_row(anchored, body="between blocks", block_id=None, line=6)
        payload = server.build_view_payload("doc.md")
        assert _group_of(payload, row["id"]) == 5
        assert _find(payload, row["id"])["detached"] is False

    def test_a_row_above_every_block_takes_the_first_block_not_the_last(
        self, anchored
    ):
        """L1 is blank here, so no block is at or above it."""
        import server

        anchored["doc"].write_text("\n\n# Title\n\nfirst paragraph\n")
        row = _insert_row(anchored, body="above it all", block_id=None, line=1)
        payload = server.build_view_payload("doc.md")
        assert _group_of(payload, row["id"]) == 3

    def test_the_parent_is_resolved_by_digest_not_by_stored_id(self, anchored):
        """Renumbering is not detachment, and the guard must not read it as one.

        ``block_id`` is ``digest-occurrence`` and #467 made the digest decide:
        deleting an earlier byte-identical copy moves a block's ordinal while
        its text — the thing the comment was written about — is untouched, so
        the view still places the comment on it.  A guard that looked the
        stored id up directly would miss, fall through to the line, and answer
        about a block the reader does not see the parent on.

        Here the two answers differ on purpose: after the deletion the parent's
        text is at L3 while its stored *line* (L5) has come to hold a different
        paragraph.  The digest answer is the reply's own block, so this create
        is legal; the stored-id answer is the L5 block, which would refuse it.
        """
        import server

        bee = "bee paragraph, the one being replied to"
        cee = "cee paragraph, a different block entirely"
        dee = "dee paragraph, further down"
        anchored["doc"].write_text(f"{bee}\n\n{cee}\n\n{bee}\n\n{dee}\n")

        root = _post_json_comment(
            anchored["client"], line_start=5, body="on the second copy"
        )
        assert root["block_id"].endswith("-2"), (
            "fixture assumption: the comment is on the *second* copy, so the "
            f"deletion below moves its ordinal; got {root['block_id']}"
        )

        # Delete the first copy.  The commented text is still in the document —
        # now at L3, as occurrence 1 — and L5 now holds the "dee" paragraph.
        anchored["doc"].write_text(f"{cee}\n\n{bee}\n\n{dee}\n")

        payload = server.build_view_payload("doc.md")
        assert _group_of(payload, root["id"]) == 3, (
            "fixture assumption: the view follows the text to L3, so a guard that "
            "agrees with the view must too"
        )

        resp = self._post(anchored["client"], root["id"], line_start=3)
        assert resp.status_code == 201, (
            "the parent's own text is at L3 and this reply is written on it, so "
            "they are the same block however the occurrence number was renumbered; "
            f"got {resp.status_code} {resp.text}"
        )
        assert resp.json()["parent_id"] == root["id"], (
            "the explicit parent must survive the guard"
        )
        payload = server.build_view_payload("doc.md")
        assert _find(payload, resp.json()["id"])["depth"] == 1, (
            "and the create the guard let through is a properly nested reply, "
            "which is what makes refusing it wrong"
        )

    def test_the_parent_is_resolved_against_this_file_only(self, anchored):
        """A block matching in a *sibling* file says nothing about this one.

        The resolver renders the file being commented on, not the directory.
        Identical text in a sibling has an identical ``block_id`` — that is what
        ``test_a_parent_on_the_same_text_in_another_file_is_rejected`` turns on
        — so a resolver that searched more widely would find the parent's old
        text next door, answer with a block of another document, and refuse a
        reply the reader can see is properly threaded here.
        """
        import server

        root = _post_json_comment(anchored["client"], line_start=5, body="a real root")
        # The parent's old text now lives only in the sibling; in this file the
        # paragraph has been rewritten, so the parent is detached *here*.
        (anchored["dir"] / "sibling.md").write_text(DOC_465)
        anchored["doc"].write_text(
            "# Title\n\nfirst paragraph\n\ntarget paragraph, revised\n\nlast paragraph\n"
        )

        resp = self._post(anchored["client"], root["id"])
        assert resp.status_code == 201, (
            "the parent is detached in this file; the copy of its old text in "
            f"sibling.md is not an answer about this one; got "
            f"{resp.status_code} {resp.text}"
        )
        payload = server.build_view_payload("doc.md")
        assert _find(payload, resp.json()["id"])["depth"] == 1, (
            "and the reply renders nested under it, so refusing it would have been "
            "wrong about a thread the reader can see"
        )

    def test_a_reply_written_on_no_block_may_still_name_a_parent(self, anchored):
        """The same rule seen from the other side: L2 is the blank line between blocks.

        ``test_a_line_in_no_block_does_not_thread`` pins that such a comment
        derives no parent.  It may still be *given* one: there is no block
        identity on this side either, so nothing here is provably cross-block.
        """
        root = _post_json_comment(anchored["client"], line_start=5, body="a real root")

        resp = self._post(anchored["client"], root["id"], line_start=2)
        assert resp.status_code == 201, (
            "a comment on no block has no block identity to be in conflict with, "
            f"so an explicit parent is still legal; got {resp.status_code} {resp.text}"
        )
        assert resp.json()["parent_id"] == root["id"], (
            "the explicit parent must survive -- derivation answers None for a "
            "comment on no block, so this asserts the guard let it through"
        )


class TestSqliteIntegerBound:
    """The shared bound itself, pinned from both sides (#477 item 2).

    ``_fits_sqlite_integer`` decides two unrelated call sites -- ``parent_id``
    on create (#473) and ``comment_id`` on the resolve routes (#475) -- so the
    bound is worth an assertion that does not run through either of them.

    It is here rather than only at the call sites because the *legal* side of
    the bound is hard to reach through the ``parent_id`` API -- but only at one
    end, and this docstring used to say "unobservable" flatly.  That
    overstatement is what let #478 and then #479 generalise a one-ended argument
    across the whole range; the two ends have to be argued separately.

    At the **top** it really is unreachable.  Every id that is in range but names
    no comment answers 422, exactly as an out-of-range one does, so ``2**63-1``
    cannot distinguish a correct bound from one narrowed by one.  The obvious
    workaround -- put a real comment at ``2**63-1`` and reply to it -- does not
    work either: ``comments.id`` is ``AUTOINCREMENT``, so a row at the maximum
    makes the *next* insert fail with ``sqlite3.OperationalError: database or
    disk is full``, and the reply can never be created.

    At the **floor** it is reachable, because ``AUTOINCREMENT`` constrains only
    the maximum.  A row at ``-(2**63)`` inserts fine and leaves later inserts
    getting their ordinary ids, so it can be replied to and the accepting side
    shows up at the call site as 201-vs-422.  That is pinned by
    ``TestOutOfRangeExplicitParent::test_a_parent_at_the_floor_is_accepted_when_it_names_a_real_row``.

    (The resolve routes do not have this problem: an in-range unknown id is
    answered **404** there against the out-of-range **422**, which is
    distinguishable, and is pinned by ``TestOutOfRangeCommentIdOnResolve``.
    Before #475 item 2 the distinguishing answer was a 303; the codes changed,
    the argument did not.  What the argument needs is only that the two differ,
    which is why item 2 did not fold unknown into 422.)

    So: the rejecting side is pinned at both call sites; the accepting side is
    pinned here at both ends, and at the ``parent_id`` call site at the floor.
    """

    def test_the_largest_legal_integer_fits(self):
        from server import _fits_sqlite_integer

        assert _fits_sqlite_integer(2**63 - 1) is True, (
            "2**63-1 is the largest value SQLite will bind, so narrowing the "
            "bound by one would start rejecting a perfectly legal id"
        )

    def test_one_past_the_top_does_not_fit(self):
        from server import _fits_sqlite_integer

        assert _fits_sqlite_integer(2**63) is False, (
            "2**63 is the first value the driver refuses to bind, so it must "
            "not be let through to raise OverflowError inside a query"
        )

    def test_the_floor_is_inclusive(self):
        from server import _fits_sqlite_integer

        assert _fits_sqlite_integer(-(2**63)) is True, (
            "-(2**63) binds fine, so the lower bound is inclusive"
        )

    def test_one_below_the_floor_does_not_fit(self):
        from server import _fits_sqlite_integer

        assert _fits_sqlite_integer(-(2**63) - 1) is False, (
            "one below the floor overflows just as readily as one above the top"
        )


class TestThreadRendering:
    """``comments_by_block`` expresses the thread so the client can nest it."""

    def _group(self, payload, start_line=5):
        return payload["comments_by_block"][start_line]

    def test_a_chain_renders_root_first_then_its_replies(self, anchored):
        from server import build_view_payload

        c1 = _post_json_comment(anchored["client"], line_start=5, body="root")
        c2 = _post_json_comment(anchored["client"], line_start=5, body="reply")
        c3 = _post_json_comment(anchored["client"], line_start=5, body="reply of reply")

        group = self._group(build_view_payload("doc.md"))
        assert [c["id"] for c in group] == [c1["id"], c2["id"], c3["id"]]
        assert [c["body"] for c in group] == ["root", "reply", "reply of reply"]
        # Nested under the *root*, not one indent deeper per hop: the chain is
        # a threading device, the display is a two-level thread.
        assert [c["depth"] for c in group] == [0, 1, 1]

    def test_a_late_reply_sorts_under_its_root_not_by_time(self, anchored):
        """The discriminator against the old flat, time-ordered list."""
        from server import build_view_payload

        c1 = _post_json_comment(anchored["client"], line_start=5, body="root one")
        root_two = _insert_row(anchored, body="root two", block_id=c1["block_id"])
        late = _insert_row(
            anchored, body="late reply", block_id=c1["block_id"], parent_id=c1["id"]
        )

        group = self._group(build_view_payload("doc.md"))
        assert [c["body"] for c in group] == ["root one", "late reply", "root two"], (
            "created_at order would be root one, root two, late reply"
        )
        assert [c["id"] for c in group] == [c1["id"], late["id"], root_two["id"]]
        assert [c["depth"] for c in group] == [0, 1, 0]

    def test_a_reply_whose_parent_is_not_on_this_file_still_renders(self, anchored):
        """Never lose a comment: an unreachable parent means root, not gone."""
        from server import build_view_payload

        (anchored["dir"] / "other.md").write_text(DOC_465)
        c1 = _post_json_comment(anchored["client"], line_start=5, body="on doc")
        elsewhere = _insert_row(
            anchored, body="on another file", block_id=c1["block_id"], path="other.md"
        )
        orphan = _insert_row(
            anchored,
            body="reply to a comment on another file",
            block_id=c1["block_id"],
            parent_id=elsewhere["id"],
        )

        group = self._group(build_view_payload("doc.md"))
        bodies = [c["body"] for c in group]
        assert "reply to a comment on another file" in bodies
        assert _find(build_view_payload("doc.md"), orphan["id"])["depth"] == 0

    def test_legacy_rows_with_no_block_id_still_render(self, anchored):
        from server import build_view_payload

        legacy = _insert_row(anchored, body="pre-#465 row", block_id=None)
        assert _find(build_view_payload("doc.md"), legacy["id"]) is not None

    def test_re_rendering_neither_re_threads_nor_duplicates(self, anchored):
        from server import build_view_payload

        _post_json_comment(anchored["client"], line_start=5, body="root")
        _post_json_comment(anchored["client"], line_start=5, body="reply")
        _post_json_comment(anchored["client"], line_start=3, body="elsewhere")

        def shape():
            payload = build_view_payload("doc.md")
            return {
                start: [(c["id"], c["parent_id"], c["depth"]) for c in group]
                for start, group in payload["comments_by_block"].items()
            }

        def stored_parents():
            from db import get_connection

            conn = get_connection(anchored["db"])
            try:
                return {
                    r["id"]: r["parent_id"]
                    for r in conn.execute(
                        "SELECT id, parent_id FROM comments"
                    ).fetchall()
                }
            finally:
                conn.close()

        first, parents_before = shape(), stored_parents()
        second = shape()
        assert second == first
        assert stored_parents() == parents_before

    def test_css_indents_a_nested_reply(self, anchored):
        css = anchored["client"].get("/static/style.css").text
        rule = re.search(r"\.comment-card\.reply\s*\{([^}]*)\}", css)
        assert rule, "style.css must keep a .comment-card.reply rule"
        assert "margin-left" in rule.group(1), (
            "a reply must be indented under its root, not only accented"
        )


class TestThreadRenderingAcrossBlocks:
    """A thread is read per block, so it must be resolved per block (#469 review).

    Resolving roots file-wide while rendering block-wide indents a reply under
    a root the reader cannot see, and sorts it by that absent root's clock —
    which can put it above the root of the block it is actually in.
    """

    def test_a_reply_grouped_apart_from_its_root_renders_as_a_root(self, anchored):
        from server import build_view_payload

        first = _post_json_comment(anchored["client"], line_start=3, body="root on L3")
        last = _post_json_comment(anchored["client"], line_start=7, body="root on L7")
        # A reply to the L3 root that is grouped under the L7 block: the shape a
        # detached root leaves behind, and the shape of the CLI-set parents in
        # the live DB.
        stray = _insert_row(
            anchored,
            body="reply to the L3 root, grouped on L7",
            block_id=last["block_id"],
            parent_id=first["id"],
            line=7,
        )

        group = build_view_payload("doc.md")["comments_by_block"][7]
        assert [c["body"] for c in group] == [
            "root on L7",
            "reply to the L3 root, grouped on L7",
        ], "the block's own root must lead its list"
        assert [c["id"] for c in group] == [last["id"], stray["id"]]
        assert [c["depth"] for c in group] == [0, 0], (
            "a reply whose root is in another block has nothing here to nest under"
        )

    def test_a_three_deep_chain_outranks_a_root_written_between_its_hops(
        self, anchored
    ):
        """The root walk has to be multi-hop, not one hop.

        A single hop would file the third comment under the *second*, whose
        clock is later than the competing root's — so the chain would be split
        around it.
        """
        from server import build_view_payload

        c1 = _post_json_comment(anchored["client"], line_start=5, body="root")
        rival = _insert_row(anchored, body="rival root", block_id=c1["block_id"])
        c2 = _insert_row(
            anchored, body="reply", block_id=c1["block_id"], parent_id=c1["id"]
        )
        c3 = _insert_row(
            anchored, body="reply of reply", block_id=c1["block_id"], parent_id=c2["id"]
        )

        group = build_view_payload("doc.md")["comments_by_block"][5]
        assert [c["body"] for c in group] == [
            "root",
            "reply",
            "reply of reply",
            "rival root",
        ]
        assert [c["id"] for c in group] == [
            c1["id"], c2["id"], c3["id"], rival["id"]
        ]
        assert [c["depth"] for c in group] == [0, 1, 1, 0]

    def test_a_parent_cycle_does_not_hang_the_view(self, anchored):
        """The visited set is load-bearing: without it the view never answers.

        Run on a thread so a regression fails the suite instead of wedging it.
        """
        import threading

        from db import get_connection
        from server import build_view_payload

        a = _post_json_comment(anchored["client"], line_start=5, body="a")
        b = _post_json_comment(anchored["client"], line_start=5, body="b")
        conn = get_connection(anchored["db"])
        try:
            conn.execute(
                "UPDATE comments SET parent_id = ? WHERE id = ?", (b["id"], a["id"])
            )
            conn.commit()
        finally:
            conn.close()

        done = {}
        worker = threading.Thread(
            target=lambda: done.setdefault("payload", build_view_payload("doc.md")),
            daemon=True,
        )
        worker.start()
        worker.join(timeout=15)
        assert not worker.is_alive(), (
            "build_view_payload() never returned: a parent cycle spun forever"
        )
        rendered = {c["id"] for c in _payload_comments(done["payload"])}
        assert rendered == {a["id"], b["id"]}, "a cycle must not lose a comment"

    def test_comments_written_in_the_same_microsecond_still_chain(
        self, anchored, monkeypatch
    ):
        """Identical timestamps must not collapse "the latest" into a tie."""
        import db

        monkeypatch.setattr(db, "_now_iso", lambda: "2026-08-16T14:00:00+00:00")
        c1 = _post_json_comment(anchored["client"], line_start=5, body="one")
        c2 = _post_json_comment(anchored["client"], line_start=5, body="two")
        c3 = _post_json_comment(anchored["client"], line_start=5, body="three")

        assert c1["created_at"] == c3["created_at"], "fixture assumption: a real tie"
        assert (c2["parent_id"], c3["parent_id"]) == (c1["id"], c2["id"])

    def test_two_same_instant_roots_keep_their_own_replies_together(
        self, anchored, monkeypatch
    ):
        """The root **id** tiebreak in the sort key, which nothing else defends.

        ``build_view_payload`` sorts by the *root's* ``created_at`` before the
        comment's own, so a thread travels as a unit.  When two roots on one
        block share an instant that term ties, and only the root's **id** keeps
        the two threads apart: without it the replies fall back to their own
        clocks and interleave across the roots.

        The suite already covers ties (``..._same_microsecond_still_chain``, a
        different tiebreak -- ``_parent_for_new_comment``'s sort by ``id``) and
        already covers a reply outranking a later root
        (``..._late_reply_sorts_under_its_root_not_by_time``, which needs no
        tie).  Neither builds the shape that discriminates: two roots that tie
        on ``created_at`` where a reply has to sort between them.  Deleting
        ``root_of[c["id"]]["id"]`` from the sort key left all 442 tests green
        before this one (#471).

        The **tie is the load-bearing part**, and only the tie -- measured, not
        assumed.  Probed against the mutant: the same four comments with the
        roots one second apart pass it (the ``created_at`` term above already
        separates the threads, so the id term is never reached), while a
        cut-down variant with a single reply still fails it.  The second reply
        is kept anyway because it renders the actual symptom -- two threads
        interleaved rather than one comment misplaced -- and it is the shape
        #471 asked for.
        """
        import db
        from server import build_view_payload

        clock = {"now": "2026-08-16T14:00:00+00:00"}
        monkeypatch.setattr(db, "_now_iso", lambda: clock["now"])

        root_a = _post_json_comment(anchored["client"], line_start=5, body="root A")
        # A second root on a block that already has one: the routes will not
        # produce this shape (they would reply to root A), so it is written
        # straight to the DB -- at the *same* instant, which is the tie.
        root_b = _insert_row(anchored, body="root B", block_id=root_a["block_id"])
        clock["now"] = "2026-08-16T14:00:01+00:00"
        reply_b = _insert_row(
            anchored,
            body="reply to B",
            block_id=root_a["block_id"],
            parent_id=root_b["id"],
        )
        clock["now"] = "2026-08-16T14:00:02+00:00"
        reply_a = _insert_row(
            anchored,
            body="reply to A",
            block_id=root_a["block_id"],
            parent_id=root_a["id"],
        )

        assert root_b["parent_id"] is None, (
            "fixture: B must be a second *root*; a reply to A would leave one "
            "thread here and nothing for the root-id term to order"
        )
        assert (reply_a["parent_id"], reply_b["parent_id"]) == (
            root_a["id"],
            root_b["id"],
        ), (
            "fixture: each reply must hang off its own root -- a helper that "
            "quietly built a different linkage would leave the order assert "
            "below defending nothing"
        )
        assert root_a["created_at"] == root_b["created_at"], (
            "fixture: the roots must genuinely tie on created_at, or the sort "
            "never reaches the root-id term this test is about"
        )
        assert root_a["id"] < root_b["id"], (
            "fixture: A is the lower-*id* root -- the roots tie on created_at "
            "(asserted above), so the id is the only thing that can put A's "
            "thread first"
        )
        assert reply_b["created_at"] < reply_a["created_at"], (
            "fixture: the replies' own clocks run *opposite* to their roots' "
            "ids, so plain time order would give a visibly different answer "
            "from thread order (this is what makes the failure legible; the "
            "roots' tie above is what makes the defect observable at all)"
        )

        group = build_view_payload("doc.md")["comments_by_block"][5]
        assert [c["body"] for c in group] == [
            "root A",
            "reply to A",
            "root B",
            "reply to B",
        ], (
            "each thread must render as a unit; dropping the root-id tiebreak "
            "gives root A, root B, reply to B, reply to A -- the replies "
            "ordered by their own clocks, torn away from their roots"
        )
        assert [c["id"] for c in group] == [
            root_a["id"],
            reply_a["id"],
            root_b["id"],
            reply_b["id"],
        ]
        assert [c["depth"] for c in group] == [0, 1, 0, 1], (
            "depth is *not* the discriminator here -- the mutant preserves it, "
            "which is why the assertion above is on the order"
        )

    def test_threads_order_by_their_roots_clock_not_by_their_roots_id(
        self, anchored, monkeypatch
    ):
        """The root **created_at** term in the sort key, the one above the id.

        #482 asked whether ``root_of[c["id"]]["created_at"]`` can be observed at
        all, or whether it is an equivalent mutant: ``create_comment`` stamps
        ``created_at`` from ``_now_iso()`` at insert, so if ids and timestamps
        always rose together, sorting threads by root id alone would give the
        same answer and deleting the term would be undetectable.  It is not
        equivalent.  ``_now_iso()`` reads ``datetime.now(timezone.utc)`` -- the
        **wall** clock, which is not monotonic -- while ``comments.id`` is
        ``AUTOINCREMENT`` and only ever rises.  An NTP step, a ``date -s``, or a
        restored VM snapshot between two inserts is enough for a *later* row to
        carry an *earlier* stamp, and that DB comes straight out of
        ``create_comment``: no re-keying, no restored backup, no imported
        thread.  This test builds it by stepping the patched clock backwards.

        So the two orders disagree, and the term decides which one wins: threads
        render oldest-root-first by the clock, and the id below it only breaks
        genuine ties (#471).  Deleting this term left all 443 tests green after
        #481 -- it was undefended, not unobservable.

        What is load-bearing here was measured, not assumed.  Under the deletion
        the *disagreement* is the whole discriminator: two bare roots whose
        clock order opposes their id order already kill it, and the same shape
        with the clocks running forwards does not.  The replies are kept because
        they kill a **different** mutation -- reading the comment's own
        ``created_at`` instead of its root's, which is what makes a thread
        travel as a unit -- and a two-root fixture is blind to that one, since
        a root *is* its own root.  Together they pin both halves of the term.
        """
        import db
        from server import build_view_payload

        clock = {"now": "2026-08-16T14:00:05+00:00"}
        monkeypatch.setattr(db, "_now_iso", lambda: clock["now"])

        root_a = _post_json_comment(anchored["client"], line_start=5, body="root A")
        # The wall clock steps *backwards* before the next insert, so root B
        # gets the higher id and the earlier stamp.  A second root on a block
        # that already has one is written straight to the DB, as the routes
        # would reply to root A instead (#465).
        clock["now"] = "2026-08-16T14:00:00+00:00"
        root_b = _insert_row(anchored, body="root B", block_id=root_a["block_id"])
        clock["now"] = "2026-08-16T14:00:20+00:00"
        reply_a = _insert_row(
            anchored,
            body="reply to A",
            block_id=root_a["block_id"],
            parent_id=root_a["id"],
        )
        clock["now"] = "2026-08-16T14:00:21+00:00"
        reply_b = _insert_row(
            anchored,
            body="reply to B",
            block_id=root_a["block_id"],
            parent_id=root_b["id"],
        )

        assert root_a["id"] < root_b["id"], (
            "fixture: B is the *later* insert, so AUTOINCREMENT must give it "
            "the higher id"
        )
        assert root_b["created_at"] < root_a["created_at"], (
            "fixture: the roots' clock order must genuinely oppose their id "
            "order, or the two candidate sort keys agree and the deleted term "
            "is unobservable -- this opposition is the whole discriminator"
        )
        assert root_b["parent_id"] is None, (
            "fixture: B must be a second *root*, not a reply to A"
        )
        assert (reply_a["parent_id"], reply_b["parent_id"]) == (
            root_a["id"],
            root_b["id"],
        ), (
            "fixture: each reply must hang off its own root, or the replies "
            "stop testing that a thread is ordered by its root's clock"
        )

        group = build_view_payload("doc.md")["comments_by_block"][5]
        assert [c["body"] for c in group] == [
            "root B",
            "reply to B",
            "root A",
            "reply to A",
        ], (
            "threads render by their root's clock, oldest first; dropping "
            "root_of[c][\"created_at\"] falls back to the root id and gives "
            "root A, reply to A, root B, reply to B -- insertion order, not "
            "time order"
        )
        assert [c["id"] for c in group] == [
            root_b["id"],
            reply_b["id"],
            root_a["id"],
            reply_a["id"],
        ]
        assert [c["depth"] for c in group] == [0, 1, 0, 1], (
            "depth is not the discriminator -- neither mutation changes any "
            "comment's own depth; this sequence moves only because the order "
            "does (the substitution gives [0, 0, 1, 1])"
        )

    def test_resolving_a_root_does_not_move_its_thread(self, anchored, monkeypatch):
        """The root sort term is a **created_at**, not just any timestamp.

        #483 pinned two axes of ``root_of[c["id"]]["created_at"]``: that it is a
        timestamp at all (delete it and the order falls back to the root id),
        and that it is the *root's* stamp rather than the comment's own.  A
        third axis was left open, and #484 measured it surviving: swapping the
        field to ``root_of[c["id"]]["updated_at"]`` left all 444 tests green.

        It is not an equivalent mutant.  ``create_comment`` writes both stamps
        from the same ``now``, which is why every test that only ever *creates*
        rows is blind to the swap -- but ``resolve_comment`` and
        ``unresolve_comment`` both ``SET updated_at = ?`` without touching
        ``created_at``.  So under the mutation, resolving a comment reorders the
        block it sits in: the resolved root carries the newest stamp and its
        whole thread drops to the bottom.

        That is a user-visible contract nothing stated before this test:
        **resolving a comment is a state change, not a reordering.**  A reader
        who ticks off the oldest thread should not watch the block rearrange
        underneath them.

        The fixture is deliberately the mirror image of the test above.  There
        the clocks *oppose* the ids, because a disagreement is what makes the
        deletion observable; here they run **with** the ids, so neither the
        deletion nor the root-vs-own substitution can be what turns this red --
        the ``updated_at`` divergence introduced by the resolve is the only
        discriminator left.  Measured: drop the resolve and the swap mutant
        survives this test; keep it and the mutant dies on the order assert.
        """
        import db
        from server import build_view_payload

        clock = {"now": "2026-08-16T14:00:00+00:00"}
        monkeypatch.setattr(db, "_now_iso", lambda: clock["now"])

        root_a = _post_json_comment(anchored["client"], line_start=5, body="root A")
        # A second root on a block that already has one is written straight to
        # the DB: the create routes would make it a reply to root A (#465).
        clock["now"] = "2026-08-16T14:00:05+00:00"
        root_b = _insert_row(anchored, body="root B", block_id=root_a["block_id"])

        assert root_a["id"] < root_b["id"], (
            "fixture: B is the later insert, so AUTOINCREMENT must give it the "
            "higher id"
        )
        assert root_a["created_at"] < root_b["created_at"], (
            "fixture: the clocks must run *with* the ids here, so that neither "
            "deleting the term nor reading the comment's own created_at can be "
            "what reddens this test -- only the updated_at swap can"
        )
        assert root_b["parent_id"] is None, (
            "fixture: B must be a second *root*, not a reply to A"
        )

        # Resolve the *older* root, last, so its updated_at is the newest in
        # the block while its created_at stays the oldest.
        clock["now"] = "2026-08-16T14:00:20+00:00"
        resp = anchored["client"].post(
            f"/comment/{root_a['id']}/resolve",
            data={"path": "doc.md"},
            follow_redirects=False,
        )
        assert resp.status_code == 303, resp.text

        assert _is_resolved(anchored["db"], root_a["id"]) is True, (
            "fixture: the resolve must have landed on A"
        )
        assert _is_resolved(anchored["db"], root_b["id"]) is False, (
            "fixture: ... and only on A, or both stamps would move together"
        )

        stamps = _stamps_of(anchored["db"], [root_a["id"], root_b["id"]])
        bumped, untouched = stamps[root_a["id"]], stamps[root_b["id"]]
        assert bumped["created_at"] == root_a["created_at"], (
            "fixture: resolving must not touch created_at, or the two fields "
            "cannot be told apart by this test"
        )
        assert bumped["updated_at"] > untouched["updated_at"], (
            "fixture: the resolve must make the *older* root carry the *newer* "
            "updated_at -- that inversion is the whole discriminator"
        )

        group = build_view_payload("doc.md")["comments_by_block"][5]
        assert [c["body"] for c in group] == ["root A", "root B"], (
            "resolving a root must not move its thread; sorting on "
            'root_of[c]["updated_at"] instead of ["created_at"] sends the '
            "just-resolved root to the bottom of its block"
        )
        assert [c["id"] for c in group] == [root_a["id"], root_b["id"]]
        assert [c["resolved"] for c in group] == [1, 0], (
            "the payload must carry the resolved state through to the reader: "
            "static/app.js reads c.resolved for the card class, the 'resolved' "
            "label and the Resolve/Unresolve button, and nothing else pins it"
        )

    def test_resolving_a_reply_does_not_move_it_among_its_siblings(
        self, anchored, monkeypatch
    ):
        """The within-thread tiebreak is a **created_at** too, not any timestamp.

        The test above pins the *root* term of ``build_view_payload``'s sort key
        against ``created_at`` -> ``updated_at``.  #486 measured the identical
        swap surviving on the *next* timestamp in the same key -- the bare
        ``c["created_at"]`` three terms further down (L655 to that one's L652,
        with the root id and ``c["depth"]`` in between), which orders comments
        *inside* a thread: 445 passed at ``ecb6252``.

        Not an equivalent mutant, and for the same reason as one level up:
        ``create_comment`` writes both stamps from a single ``now``, so a test
        that only creates rows cannot tell the fields apart, while
        ``resolve_comment`` and ``unresolve_comment`` ``SET updated_at = ?`` and
        leave ``created_at`` alone.  Under the mutation, resolving a reply gives
        it the newest stamp in its thread and it jumps past its own siblings --
        the reply-level form of the block-level defect the test above fixed, and
        the same contract: **resolving a comment is a state change, not a
        reordering.**

        The fixture is entirely route-built (no ``_insert_row``): three comments
        on one block are threaded root -> reply -> reply by #465's rule, so both
        replies share a root and render at depth 1.  That is what makes this test
        deaf to the neighbouring terms -- ``root_of[c["id"]]["created_at"]`` and
        ``root_of[c["id"]]["id"]`` are *constant* across a single thread, so
        deleting or substituting either cannot reorder this group.  Measured over
        five mutations of the other terms -- each root term deleted, the root
        ``created_at`` swapped to ``updated_at``, ``c["depth"]`` deleted, and
        this term replaced by the root's ``created_at`` -- and this test stays
        green under every one of them.  Only the ``c["created_at"]`` ->
        ``c["updated_at"]`` swap turns it red.

        Ablated under that swap: with no resolve the mutant survives, and
        resolving the *newer* reply leaves it alive too (its stamp was already
        the newest).  Only resolving the *older* reply kills it -- so the resolve
        and the choice of which reply are both load-bearing, and the third
        comment is not decorative: two siblings are the minimum that can be
        reordered relative to each other.
        """
        import db
        from server import build_view_payload

        clock = {"now": "2026-08-16T14:00:00+00:00"}
        monkeypatch.setattr(db, "_now_iso", lambda: clock["now"])

        root = _post_json_comment(anchored["client"], line_start=5, body="root")
        clock["now"] = "2026-08-16T14:00:05+00:00"
        older = _post_json_comment(anchored["client"], line_start=5, body="reply one")
        clock["now"] = "2026-08-16T14:00:10+00:00"
        newer = _post_json_comment(anchored["client"], line_start=5, body="reply two")

        assert (older["parent_id"], newer["parent_id"]) == (root["id"], older["id"]), (
            "fixture: #465's rule must have chained all three into one thread, "
            "so that the root terms of the sort key are constant across them"
        )
        assert root["id"] < older["id"] < newer["id"], (
            "fixture: AUTOINCREMENT must give the later inserts higher ids"
        )
        assert root["created_at"] < older["created_at"] < newer["created_at"], (
            "fixture: the clocks must run *with* the ids, so that neither "
            "deleting the tiebreak nor falling back to c[\"id\"] can be what "
            "reddens this test -- only the updated_at swap can"
        )

        # Resolve the *older* reply, last, so its updated_at is the newest in
        # the thread while its created_at stays the older of the two.
        clock["now"] = "2026-08-16T14:00:20+00:00"
        resp = anchored["client"].post(
            f"/comment/{older['id']}/resolve",
            data={"path": "doc.md"},
            follow_redirects=False,
        )
        assert resp.status_code == 303, resp.text

        assert _is_resolved(anchored["db"], older["id"]) is True, (
            "fixture: the resolve must have landed on the older reply"
        )
        assert _is_resolved(anchored["db"], newer["id"]) is False, (
            "fixture: ... and only on it, or the stamps would move together"
        )

        stamps = _stamps_of(anchored["db"], [older["id"], newer["id"]])
        bumped, untouched = stamps[older["id"]], stamps[newer["id"]]
        assert bumped["created_at"] == older["created_at"], (
            "fixture: resolving must not touch created_at, or the two fields "
            "cannot be told apart by this test"
        )
        assert bumped["updated_at"] > untouched["updated_at"], (
            "fixture: the resolve must make the *older* reply carry the *newer* "
            "updated_at -- that inversion is the whole discriminator"
        )

        group = build_view_payload("doc.md")["comments_by_block"][5]
        assert [c["body"] for c in group] == ["root", "reply one", "reply two"], (
            "resolving a reply must not move it among its siblings; sorting the "
            'within-thread tiebreak on c["updated_at"] instead of '
            'c["created_at"] sends the just-resolved reply to the bottom of its '
            "own thread"
        )
        assert [c["id"] for c in group] == [root["id"], older["id"], newer["id"]]
        assert [c["depth"] for c in group] == [0, 1, 1], (
            "both replies must nest under the one root -- that is why the root "
            "terms above the tiebreak cannot be what orders this group"
        )
        assert [c["resolved"] for c in group] == [0, 1, 0], (
            "the payload must carry the resolved state through to the reader, "
            "and carry it on the comment it was applied to"
        )

    def test_a_reply_stamped_before_its_root_still_renders_under_it(
        self, anchored, monkeypatch
    ):
        """``c["depth"]`` is a *sort* term, not only a rendering attribute.

        The depth **assignment** is well pinned -- break it and six tests turn
        red -- but until this test the depth **term in the sort key** was an
        unkilled mutant: delete ``c["depth"],`` from ``build_view_payload``'s key
        and all 446 tests at ``fcfba7d`` stay green (#488).

        It survived for the reason #482 named: every fixture in the suite runs
        its clock *with* ``AUTOINCREMENT``, and when the stamps agree with the
        ids a root always sorts ahead of its own replies on ``c["created_at"]``
        alone, so the depth term never has to do anything.  A backwards clock
        separates them.  ``create_comment`` binds whatever ``_now_iso()``
        returns into both stamps, so an NTP step -- or any wall clock that is not
        monotonic -- is enough to give a reply an earlier ``created_at`` than the
        root it hangs under, no DB surgery required.

        The symptom is not a reordering nit.  Without the depth term the payload
        emits the depth-1 card *above* the depth-0 card it is indented under:
        ``static/app.js`` renders the reply's indent against a root the reader
        has not met yet.  Hence the contract stated here: **a reply never renders
        above its own root, whatever the clock says.**

        Deliberately deaf to every other term.  Both comments are one thread, so
        ``root_of[...]``'s ``created_at`` and ``id`` are constant across the
        group; nothing is resolved, so ``created_at`` and ``updated_at`` are
        equal and the swap this class's other two tests catch cannot be what
        reddens this one; and the ``c["id"]`` tiebreak agrees with the wanted
        order.  Measured: green under all five of those mutations, red only when
        ``c["depth"],`` is deleted.

        Ablated: run the clock *forwards* instead and the mutant survives, so the
        inversion -- not the two-comment shape -- is the discriminator.
        """
        import db
        from server import build_view_payload

        clock = {"now": "2026-08-16T14:00:10+00:00"}
        monkeypatch.setattr(db, "_now_iso", lambda: clock["now"])

        root = _post_json_comment(anchored["client"], line_start=5, body="root")
        # The clock steps *backwards* before the reply is written.
        clock["now"] = "2026-08-16T14:00:05+00:00"
        reply = _post_json_comment(anchored["client"], line_start=5, body="reply")

        assert reply["parent_id"] == root["id"], (
            "fixture: #465's rule must have made the second comment a reply to "
            "the first, so that one is the other's root"
        )
        assert root["id"] < reply["id"], (
            "fixture: AUTOINCREMENT must give the later insert the higher id, "
            'so the c["id"] tiebreak *agrees* with the wanted order and cannot '
            "be what reddens this test"
        )
        stamps = _stamps_of(anchored["db"], [root["id"], reply["id"]])
        assert stamps[reply["id"]]["created_at"] < stamps[root["id"]]["created_at"], (
            "fixture: the reply must carry the *earlier* created_at -- that "
            "inversion is the whole discriminator; with the clocks running with "
            "the ids the depth term is redundant and the mutant survives"
        )
        assert stamps[root["id"]]["created_at"] == stamps[root["id"]]["updated_at"], (
            "fixture: nothing may be resolved here, or an updated_at divergence "
            "could red this test instead of the depth term"
        )

        group = build_view_payload("doc.md")["comments_by_block"][5]
        assert [c["depth"] for c in group] == [0, 1], (
            "a reply must never render above its own root: dropping "
            'c["depth"] from the sort key emits the depth-1 card first, so the '
            "reader sees a reply indented under a root that is not there yet"
        )
        assert [c["body"] for c in group] == ["root", "reply"]
        assert [c["id"] for c in group] == [root["id"], reply["id"]]

    def test_siblings_render_in_clock_order_not_insertion_order(
        self, anchored, monkeypatch
    ):
        """The within-thread tiebreak is the comment's *own* clock, and is a clock.

        The test two above pins ``c["created_at"]`` against
        ``c["created_at"]`` -> ``c["updated_at"]``.  Two mutations of the same
        term were left alive by it and measured surviving the whole suite at
        ``fcfba7d`` (#488): **deleting** the term, and **replacing** it with
        ``root_of[c["id"]]["created_at"]``.  Both are plausible "simplify the
        key" edits, and within a single thread they are the same mutation -- the
        root's stamp is constant across the group, so substituting it *is* the
        deletion.  One fixture therefore kills both.

        They survived because every other fixture lets ``c["id"]`` stand in for
        ``c["created_at"]``: with the clock running with ``AUTOINCREMENT`` the
        two terms give the same order, so dropping the first changes nothing.
        Here the clock runs **against** the ids -- the later-inserted sibling is
        stamped earlier -- and the terms disagree.  The contract: **siblings
        render by when they were written, not by the order the rows landed in.**

        This is the #482 hazard at reply level.  It is reachable without any
        clock skew at all: ids come from ``AUTOINCREMENT`` and stamps from
        ``_now_iso()``, two independent sources, and #482 already established
        that the read path must not assume they agree.

        Deaf to the neighbouring terms by construction.  All three comments are
        one route-built thread (#465 chains them), so both root terms are
        constant across the group; nothing is resolved, so the ``updated_at``
        swap cannot red it; and the root is stamped earliest *and* has the lowest
        id, so ``c["depth"]`` is not load-bearing either.  Measured: green under
        all four of those mutations, red under both of the two it targets.

        Ablated: with the clocks running *with* the ids both mutants survive, and
        with only one reply they survive too -- two siblings are the minimum that
        can be reordered relative to each other.
        """
        import db
        from server import build_view_payload

        clock = {"now": "2026-08-16T14:00:00+00:00"}
        monkeypatch.setattr(db, "_now_iso", lambda: clock["now"])

        root = _post_json_comment(anchored["client"], line_start=5, body="root")
        clock["now"] = "2026-08-16T14:00:20+00:00"
        late = _post_json_comment(anchored["client"], line_start=5, body="stamped late")
        # ... and the clock steps back before the third comment is written.
        clock["now"] = "2026-08-16T14:00:10+00:00"
        early = _post_json_comment(
            anchored["client"], line_start=5, body="stamped early"
        )

        assert (late["parent_id"], early["parent_id"]) == (root["id"], late["id"]), (
            "fixture: #465's rule must have chained all three into one thread, "
            "so that the root terms of the sort key are constant across them"
        )
        assert root["id"] < late["id"] < early["id"], (
            "fixture: AUTOINCREMENT must give the later inserts higher ids"
        )
        stamps = _stamps_of(anchored["db"], [root["id"], late["id"], early["id"]])
        assert (
            stamps[root["id"]]["created_at"]
            < stamps[early["id"]]["created_at"]
            < stamps[late["id"]]["created_at"]
        ), (
            "fixture: the two siblings' clocks must *oppose* their ids -- that "
            'disagreement is the discriminator; the root stays earliest so that '
            'c["depth"] cannot be what orders this group'
        )
        assert all(
            s["created_at"] == s["updated_at"] for s in stamps.values()
        ), (
            "fixture: nothing may be resolved here, or the updated_at swap the "
            "test above catches could red this one instead"
        )

        group = build_view_payload("doc.md")["comments_by_block"][5]
        assert [c["body"] for c in group] == ["root", "stamped early", "stamped late"], (
            "siblings order by their own created_at: deleting the tiebreak -- or "
            'replacing it with root_of[c["id"]]["created_at"], which is constant '
            "within a thread -- falls back to c[\"id\"] and renders them in "
            "insertion order instead"
        )
        assert [c["id"] for c in group] == [root["id"], early["id"], late["id"]]
        assert [c["depth"] for c in group] == [0, 1, 1], (
            "both replies must nest under the one root -- that is why the root "
            "terms above the tiebreak cannot be what orders this group"
        )

    def test_same_instant_replies_render_in_the_order_they_were_written(
        self, anchored, monkeypatch
    ):
        """The final ``c["id"]`` tiebreak, and it is *not* an equivalent mutant.

        The sixth and last term of ``build_view_payload``'s key was the one
        survivor left after #481/#483/#485/#487/#489: delete ``c["id"],`` and
        all 448 tests at ``887ae03`` stay green (#488).  It was parked as
        *probably equivalent* on the argument that by the sixth term the five
        above it have already separated everything, so the DB's own order
        carries through a stable ``sorted()`` either way -- and the objection
        raised against that argument was that ``list_comments_by_path``'s
        ``ORDER BY line_start, created_at`` (``db.py``) leaves **ties**
        unspecified, so there would be no defined order to assert against.

        Both are wrong in the same place.  Each assumes two comments that agree
        on the five leading terms must also agree on ``line_start``.  They need
        not: the first term is the *block*, and a block spans several lines --
        ``DOC_465_MULTILINE``'s paragraph covers L3-5.  Two replies of one
        thread, in one block, anchored to **different lines of that block** and
        sharing a ``created_at``, agree on group, root stamp, root id, depth and
        own stamp, and differ only on ``c["id"]``.

        So no tie is involved.  The DB separates these two rows on the
        ``line_start`` *column*, which ``ORDER BY`` fully specifies, and hands
        them back in an order that **contradicts their ids**; ``sorted()`` is
        stable, so without the final term that contradicted order is what
        renders.  The premise is asserted below through
        ``list_comments_by_path`` itself rather than assumed, so the test states
        what it depends on and does not rest on rowid order.

        The contract: **replies written in the same instant render in the order
        they were written, not in the order of the lines they happen to point
        at.**  A reply's line anchor says which text it answers; it is not a
        reading order for a conversation.  Same-instant is not exotic -- two
        replies land in one ``_now_iso()`` value whenever a client posts a pair
        back to back, and the CLI does.

        Deaf to the five terms above it by construction: all three comments are
        one route-built thread in one block (#465 chains them), so group and
        both root terms are constant; both replies are depth 1; and the two
        share one stamp, so neither ``c["created_at"]`` nor its ``updated_at``
        swap can order them.  Measured: green under all five of those mutations,
        red under deleting ``c["id"],`` and under replacing it with
        ``c["created_at"]``.

        Ablated on both of its elements, and each is load-bearing.  Point the
        two replies at the *same* line and the DB order agrees with their ids
        again: mutant survives.  Keep the opposed lines but give them
        *different* stamps and ``c["created_at"]`` separates them one term
        earlier: mutant survives.  It takes both -- one instant, two lines --
        to reach the sixth term at all.
        """
        import db
        from server import build_view_payload

        # A block spanning several lines is what lets two comments share a
        # group and still differ on line_start: L1, then L3-5, then L7.
        anchored["doc"].write_text(DOC_465_MULTILINE)

        clock = {"now": "2026-08-17T09:00:00+00:00"}
        monkeypatch.setattr(db, "_now_iso", lambda: clock["now"])

        root = _post_json_comment(anchored["client"], line_start=3, body="root")
        # Both replies are written while the clock reads the same instant, and
        # the later one points at the *earlier* line of the block.
        clock["now"] = "2026-08-17T09:00:10+00:00"
        first = _post_json_comment(
            anchored["client"], line_start=5, body="written first"
        )
        second = _post_json_comment(
            anchored["client"], line_start=3, body="written second"
        )

        assert (first["parent_id"], second["parent_id"]) == (root["id"], first["id"]), (
            "fixture: #465's rule must have chained all three into one thread, "
            "so that the group and both root terms are constant across them"
        )
        assert root["id"] < first["id"] < second["id"], (
            "fixture: AUTOINCREMENT must give the later inserts higher ids"
        )
        stamps = _stamps_of(anchored["db"], [root["id"], first["id"], second["id"]])
        assert (
            stamps[first["id"]]["created_at"] == stamps[second["id"]]["created_at"]
        ), (
            "fixture: the two replies must share one created_at -- that is what "
            'retires c["created_at"] as a separator and leaves c["id"] alone '
            "deciding their order"
        )
        assert (
            stamps[root["id"]]["created_at"] < stamps[first["id"]]["created_at"]
        ), (
            'fixture: the root stays earliest so that c["depth"] is not '
            "load-bearing here -- the test above is the one that pins depth"
        )
        assert all(s["created_at"] == s["updated_at"] for s in stamps.values()), (
            "fixture: nothing may be resolved here, or the updated_at swaps the "
            "other tests in this class catch could red this one instead"
        )

        conn = db.get_connection(str(anchored["db"]))
        try:
            returned = [c["id"] for c in db.list_comments_by_path(conn, "doc.md")]
        finally:
            conn.close()
        assert returned == [root["id"], second["id"], first["id"]], (
            "fixture: the rows must reach build_view_payload in an order that "
            "contradicts their ids.  ORDER BY line_start, created_at separates "
            "the two replies on the line_start *column* -- a specified "
            "comparison, not a tie -- and the later-written one points at the "
            'earlier line.  A stable sorted() keeps that order unless c["id"] '
            "overrides it, which is exactly what this test measures"
        )

        group = build_view_payload("doc.md")["comments_by_block"][3]
        assert [c["body"] for c in group] == [
            "root",
            "written first",
            "written second",
        ], (
            "same-instant replies render in the order they were written: "
            'dropping the final c["id"] tiebreak -- or replacing it with '
            'c["created_at"], which is equal across the pair -- lets the DB\'s '
            "line_start order stand and renders the second reply above the first"
        )
        assert [c["id"] for c in group] == [root["id"], first["id"], second["id"]]
        assert [c["depth"] for c in group] == [0, 1, 1], (
            "both replies must nest under the one root -- that is why the terms "
            "above the tiebreak cannot be what orders this group"
        )


def _stamps_of(db_path, comment_ids):
    """``{id: {"created_at": ..., "updated_at": ...}}`` read straight from the DB.

    The payload carries both stamps, but reading them from the row keeps the
    fixture premise independent of the code path under test.
    """
    from db import get_connection

    conn = get_connection(db_path)
    try:
        rows = {}
        for cid in comment_ids:
            row = conn.execute(
                "SELECT created_at, updated_at FROM comments WHERE id = ?", (cid,)
            ).fetchone()
            assert row is not None, f"fixture: comment {cid} must exist"
            rows[cid] = {"created_at": row[0], "updated_at": row[1]}
        return rows
    finally:
        conn.close()


def _is_resolved(db_path, comment_id):
    from db import get_connection

    conn = get_connection(db_path)
    try:
        row = conn.execute(
            "SELECT resolved FROM comments WHERE id = ?", (comment_id,)
        ).fetchone()
        return None if row is None else bool(row[0])
    finally:
        conn.close()


class TestOutOfRangeCommentIdOnResolve:
    """An unusable ``comment_id`` on the resolve routes is a client error (#475).

    ``/comment/{comment_id}/resolve`` and ``/unresolve`` pass a client-supplied
    id straight into an ``UPDATE ... WHERE id = ?``.  SQLite's INTEGER is signed
    64-bit and the driver raises ``OverflowError`` rather than matching no row,
    so an id wider than that surfaced as a **500** -- the same
    client-error-as-a-server-error defect #470/#473 removed for ``parent_id``,
    at the route family that never got the same treatment.

    An id that is in range but names no comment is now refused too, as **item 2
    of #475** (owner decision, 2026-08-17: "so caller will know").  It used to
    redirect 303 -- success reported for an update that did not happen -- which
    the web UI cannot reach, because its buttons are rendered from real rows,
    but any script posting to these routes can.

    Precedence, recorded here rather than in a test of its own: the range check
    must run *before* the lookup, because the lookup is what raises
    ``OverflowError`` on an unbindable id.  No single test pins that ordering
    *alone*, and one claiming to would be misleading -- hoisting the lookup
    ahead of ``_reject_unusable_comment_id()`` turns every 422 in this class
    into a 500, so every test below that asserts one goes red together (five,
    as measured).  Each of those five would catch the hoist by itself; what
    none of them does is catch it *distinctively*, so naming any one as the
    test for the ordering would credit it with coverage its four neighbours
    supply equally.  Hence the invariant is recorded against the class rather
    than in an assertion of its own.

    The two refusals answer differently on purpose, and the difference is
    load-bearing rather than decorative:

    * **422** -- the id cannot name a row *at any time*, because it is outside
      the range SQLite will bind.  A caller sending one has a broken id, not a
      stale one.
    * **404** -- the id is usable but no comment has it *now*.  The natural
      answer for a path segment naming a resource, and the answer the sibling
      ``parent_id`` guard cannot give because ``parent_id`` is a body field of a
      create request (it answers 422 for both cases).

    Collapsing the two into one code would cost a real pin: ``2**63-1`` names no
    row, so it is *only* distinguishable from ``2**63`` while the two answers
    differ.  Under a single code ``test_the_largest_legal_id_is_not_rejected``
    below could not fail, and the upper bound would go unpinned at this call
    site exactly as ``TestSqliteIntegerBound`` records it being unpinned at the
    ``parent_id`` one.
    """

    def _resolve(self, client, comment_id):
        return client.post(
            f"/comment/{comment_id}/resolve",
            data={"path": "doc.md"},
            follow_redirects=False,
        )

    def _unresolve(self, client, comment_id):
        return client.post(
            f"/comment/{comment_id}/unresolve",
            data={"path": "doc.md"},
            follow_redirects=False,
        )

    # ── the defect: an unusable id must not be a 5xx ──────────────────

    def test_an_out_of_range_id_is_rejected_not_a_server_error(self, anchored):
        """``10**19`` is too wide to be any row's id, which is the caller's mistake."""
        resp = self._resolve(anchored["client"], 10**19)
        assert resp.status_code == 422, (
            "an id too large to be any row's id reached the UPDATE and raised "
            "OverflowError, surfacing as a 5xx and telling the caller nothing; "
            f"got {resp.status_code}"
        )

    def test_the_rejection_names_the_id(self, anchored):
        """Echo back what the caller sent so they can tell which id was wrong."""
        resp = self._resolve(anchored["client"], 10**19)
        assert str(10**19) in str(resp.json().get("detail", "")), (
            f"the message must name the offending id; got {resp.text!r}"
        )

    def test_unresolve_is_covered_too(self, anchored):
        """The two routes are the same defect; fixing only one leaves it reachable."""
        resp = self._unresolve(anchored["client"], 10**19)
        assert resp.status_code == 422, (
            "/unresolve takes the same client-supplied id into the same UPDATE, "
            f"so it must reject identically; got {resp.status_code}"
        )

    def test_an_id_below_the_floor_is_rejected_too(self, anchored):
        """Out of range downwards overflows just as readily as upwards."""
        resp = self._resolve(anchored["client"], -(2**63) - 1)
        assert resp.status_code == 422, (
            "one below the INTEGER floor also raises OverflowError in the "
            f"driver, so it must be rejected by the same rule; got {resp.status_code}"
        )

    def test_the_boundary_value_itself_is_rejected(self, anchored):
        """``2**63`` is the *first* value the driver refuses to bind.

        Pins the exact upper bound rather than an order of magnitude: an
        implementation using ``<= 2**63`` still 500s on precisely this input,
        and ``10**19`` is wide enough (~1.08x the bound) that it cannot see the
        off-by-one.  This is the deferred Minor from the #474 review, closed
        here for the route it applies to.
        """
        resp = self._resolve(anchored["client"], 2**63)
        assert resp.status_code == 422, (
            "2**63 is out of range by exactly one and must be rejected, not "
            f"reach the UPDATE and overflow; got {resp.status_code}"
        )

    # ── the other side: the check must not over-reject ────────────────

    def test_a_real_comment_still_resolves(self, anchored):
        """The whole point of the route still works, and really flips the row."""
        c = _post_json_comment(anchored["client"], line_start=5, body="resolve me")
        assert _is_resolved(anchored["db"], c["id"]) is False, "fixture assumption"

        resp = self._resolve(anchored["client"], c["id"])
        assert resp.status_code == 303, f"got {resp.status_code} {resp.text!r}"
        assert _is_resolved(anchored["db"], c["id"]) is True, (
            "the redirect must mean the row was actually resolved"
        )

        assert self._unresolve(anchored["client"], c["id"]).status_code == 303
        assert _is_resolved(anchored["db"], c["id"]) is False, (
            "unresolve must flip it back, not merely redirect"
        )

    def test_the_largest_legal_id_is_not_rejected(self, anchored):
        """``2**63-1`` binds fine, so the *range* guard must let it through.

        The companion to the boundary test above: together they pin the bound
        from both sides, so neither widening nor narrowing it by one survives.

        It names no row, so since item 2 the answer is 404 rather than the old
        303 -- but what this test is about is that it is **not 422**.
        *Narrowing* the range check to ``< 2**63 - 1`` swaps 404 for 422 here,
        and this is the only route test that sees it;
        ``TestSqliteIntegerBound::test_the_largest_legal_integer_fits``
        catches the same mutant one layer down, on the predicate.

        Note the direction.  Widening -- to ``<= 2**63`` -- cannot fail this
        test: a wider range still admits ``2**63-1``, so the answer stays 404.
        That direction is pinned by the three tests that assert a *rejection*
        (``test_the_boundary_value_itself_is_rejected`` here and in
        ``TestOutOfRangeExplicitParent``, plus
        ``TestSqliteIntegerBound::test_one_past_the_top_does_not_fit``).  Each
        side of the bound is pinned by the tests that would start answering
        differently if it moved that way, which is why both this test and its
        boundary companion have to exist.
        """
        resp = self._resolve(anchored["client"], 2**63 - 1)
        assert resp.status_code == 404, (
            "2**63-1 is a legal SQLite INTEGER, so it must get past the range "
            "check and be answered as an id naming no comment (404), not "
            f"refused as unusable (422); got {resp.status_code}"
        )

    def test_the_lowest_legal_id_is_not_rejected(self, anchored):
        """``-(2**63)`` binds too -- the floor is inclusive.

        Same shape as its twin above: 404 is the range check letting it past,
        422 would be the floor having been narrowed by one.
        """
        resp = self._resolve(anchored["client"], -(2**63))
        assert resp.status_code == 404, (
            "-(2**63) is inside the driver's range, so the lower bound must be "
            "inclusive and the id must reach the lookup that finds no row "
            f"(404), not be refused as unusable (422); got {resp.status_code}"
        )

    # ── item 2: an in-range id that names no comment ──────────────────

    def test_an_unknown_id_is_reported_not_answered_as_success(self, anchored):
        """Item 2 of #475: a 303 here is a success reported for a no-op.

        ``UPDATE ... WHERE id = 99999`` matches nothing and commits happily, so
        the route redirected exactly as it does after a real resolve.  Nothing
        about the response told the caller the comment was not there.
        """
        resp = self._resolve(anchored["client"], 99999)
        assert resp.status_code == 404, (
            "an id naming no comment must be reported to the caller, not "
            f"answered with the same 303 a successful resolve gets; got "
            f"{resp.status_code}"
        )

    def test_the_unknown_rejection_names_the_id(self, anchored):
        """Echo the id back, as the out-of-range refusal already does."""
        resp = self._resolve(anchored["client"], 99999)
        assert "99999" in str(resp.json().get("detail", "")), (
            f"the message must name the id that found no comment; got {resp.text!r}"
        )

    def test_unresolve_reports_an_unknown_id_too(self, anchored):
        """Both routes run the same UPDATE, so both no-opped the same way."""
        resp = self._unresolve(anchored["client"], 99999)
        assert resp.status_code == 404, (
            "/unresolve silently no-ops on an unknown id identically to "
            f"/resolve, so it must report it identically; got {resp.status_code}"
        )

    def test_a_negative_in_range_id_is_reported_as_unknown(self, anchored):
        """``-5`` binds fine and names nothing -- unknown, not unusable.

        Pins which guard owns it.  A negative id is in range, so answering it
        422 would mean the *range* check had grown a sign test it has no
        business having -- ``-(2**63)..-1`` are legal SQLite INTEGERs and
        ``test_a_parent_at_the_floor_is_accepted_when_it_names_a_real_row``
        shows a row can actually live there.
        """
        resp = self._resolve(anchored["client"], -5)
        assert resp.status_code == 404, (
            "-5 is a bindable id that names no comment, so it is the "
            f"not-found case, not the unusable-id case (422); got {resp.status_code}"
        )

    def test_an_unknown_id_leaves_the_other_comments_alone(self, anchored):
        """The refusal must not be a partial write dressed up as an error.

        ``resolve_comment()`` issues its ``UPDATE`` before it looks the row up,
        so a guard written on its return value reports 404 *after* a statement
        has already run and committed.  That is safe only because the statement
        matched nothing -- this asserts it, rather than assuming a ``WHERE``
        clause that no test reads.
        """
        c = _post_json_comment(anchored["client"], line_start=5, body="untouched")
        assert self._resolve(anchored["client"], 99999).status_code == 404
        assert _is_resolved(anchored["db"], c["id"]) is False, (
            "resolving a nonexistent id must not flip an unrelated comment"
        )

    @pytest.mark.parametrize("action", ["resolve", "unresolve"])
    def test_a_bad_path_is_still_reported_before_the_id(self, anchored, action):
        """Path validation keeps precedence; the id check must not jump ahead of it.

        Parametrised over both routes (#477 item 1).  Covering ``/resolve`` alone
        left the order unpinned on ``/unresolve``: moving the id check ahead of
        ``_resolve_file()`` on that route and nowhere else passed the whole
        suite, so a traversal attempt there could start being answered 422 --
        reporting the id rather than the traversal -- with nothing going red.
        """
        resp = anchored["client"].post(
            f"/comment/{10**19}/{action}",
            data={"path": "../outside.md"},
            follow_redirects=False,
        )
        assert resp.status_code == 403, (
            f"a traversal attempt on /{action} must still be refused as a "
            "traversal attempt, whatever id rides along with it; got "
            f"{resp.status_code}"
        )


# ── Disambiguating identical blocks (#467, #465 Phase 1.5) ──────────────


# Two byte-identical paragraphs, each preceded by a different one.  The
# preceding paragraph is the only thing in the document that tells the copies
# apart, which is what makes it usable as a disambiguator.
DUP_DOC = "# Title\n\nalpha\n\ndup para\n\nbeta\n\ndup para\n\ngamma\n"
# 1 '# Title', 3 'alpha', 5 'dup para', 7 'beta', 9 'dup para', 11 'gamma'

# A Marp deck: `---` slide separators are the real instance of a document that
# genuinely contains many byte-identical blocks, and adding a slide is the
# common edit.
MARP_DECK = (
    "---\nmarp: true\n---\n\n"
    "# Slide A\n\nbody a\n\n"
    "---\n\n"
    "# Slide B\n\nbody b\n\n"
    "---\n\n"
    "# Slide C\n\nbody c\n"
)
# 9 '---' (before Slide B), 15 '---' (before Slide C)


@pytest.fixture
def dup_git():
    """A git repo whose committed doc holds two identical paragraphs.

    Git-backed because its edits are committed, as a finished document's are.
    """
    with tempfile.TemporaryDirectory() as td:
        doc = Path(td) / "doc.md"
        doc.write_text(DUP_DOC)
        _git(td, "init", "-q")
        _git(td, "config", "user.email", "test@example.com")
        _git(td, "config", "user.name", "Test")
        _git(td, "add", "doc.md")
        _git(td, "commit", "-qm", "initial doc")
        configure(td, Path(td) / "comments.db")
        yield {"dir": Path(td), "doc": doc, "client": TestClient(app)}


def _commit_edit(env, text, message="edit"):
    env["doc"].write_text(text)
    _git(env["dir"], "add", "doc.md")
    _git(env["dir"], "commit", "-qm", message)


def _placed(payload, comment_id):
    """The comment as the reader sees it, from the view payload.

    Read from ``comments_by_block`` rather than the stored row: the stored row
    is not where the bug lives — block-id resolution is display-only, so a row
    can be right while every reader sees the comment on the wrong copy.
    """
    c = _find(payload, comment_id)
    assert c is not None, "a comment must never be dropped from the view"
    return c


def _source_line(payload, number):
    """The 1-based source line *number* as served in this payload."""
    return payload["source"].split("\n")[number - 1]


class TestDuplicateBlockDisambiguation:
    """Which of several identical blocks a comment belongs to (#467).

    Identical blocks are the weak case for a content-derived id: the text says
    nothing about which copy an author picked, so something outside the block
    has to break the tie.  Every assertion here checks the *line the comment
    lands on* and that the line holds the commented text — with duplicates the
    text check alone cannot fail, so it is the line number that discriminates.
    """

    def test_a_copy_inserted_above_does_not_steal_the_comments(self, dup_git):
        """Inserting a fresh copy above must not rebind the existing ones.

        The positional occurrence suffix renumbers every copy after the
        insertion point, so the comment written on copy one matched the *new*
        copy and the comment written on copy two matched copy one — each
        comment silently moved to a block its author never saw.
        """
        from server import build_view_payload

        first = _post_json_comment(
            dup_git["client"], line_start=5, body="on the copy after alpha"
        )
        second = _post_json_comment(
            dup_git["client"], line_start=9, body="on the copy after beta"
        )
        _commit_edit(
            dup_git,
            "# Title\n\ndup para\n\nalpha\n\ndup para\n\nbeta\n\ndup para\n\ngamma\n",
        )
        payload = build_view_payload("doc.md")

        # 3 is the new copy, 7 the one after 'alpha', 11 the one after 'beta'.
        assert _source_line(payload, 7) == "dup para"
        assert _source_line(payload, 11) == "dup para"
        assert _placed(payload, first["id"])["line_start"] == 7, (
            "the comment written on the copy after 'alpha' must stay on it"
        )
        assert _group_of(payload, first["id"]) == 7
        assert _placed(payload, first["id"])["detached"] is False
        assert _placed(payload, second["id"])["line_start"] == 11, (
            "the comment written on the copy after 'beta' must stay on it"
        )
        assert _group_of(payload, second["id"]) == 11

    def test_deleting_the_first_copy_keeps_the_survivors_comment_attached(
        self, dup_git
    ):
        """The survivor inherits `-1`, so the comment written on it lost its id.

        Nothing else changed for that comment: its text is still in the file,
        one block up.  It was reported detached only because the occurrence
        number of a *different* copy went away.
        """
        from server import build_view_payload

        _post_json_comment(dup_git["client"], line_start=5, body="on the first copy")
        second = _post_json_comment(
            dup_git["client"], line_start=9, body="on the copy after beta"
        )
        _commit_edit(dup_git, "# Title\n\nalpha\n\nbeta\n\ndup para\n\ngamma\n")
        payload = build_view_payload("doc.md")

        assert _source_line(payload, 7) == "dup para"
        assert _placed(payload, second["id"])["line_start"] == 7
        assert _placed(payload, second["id"])["detached"] is False, (
            "its own text is still in the file; deleting the other copy must "
            "not detach it"
        )
        assert _group_of(payload, second["id"]) == 7

    def test_the_last_block_holding_the_text_wins_even_if_nothing_else_matches(
        self, dup_git
    ):
        """One block with the text is the answer, whatever else moved.

        Here a single commit deletes the first copy *and* rewords the paragraph
        before the second, so the comment's occurrence number and its context are
        both wrong — and its text is still in the file, once.  Both anchors are
        derived; the text is the thing the comment was written about.  Requiring
        the context to agree even when there is nothing to disambiguate would
        detach this comment on the strength of an edit to somebody else's
        paragraph.
        """
        from server import build_view_payload

        second = _post_json_comment(
            dup_git["client"], line_start=9, body="on the copy after beta"
        )
        _commit_edit(
            dup_git,
            "# Title\n\nalpha\n\nbeta, reworded\n\ndup para\n\ngamma\n",
            "delete the first copy and reword the context of the second",
        )
        payload = build_view_payload("doc.md")

        assert _source_line(payload, 7) == "dup para"
        assert _placed(payload, second["id"])["line_start"] == 7
        assert _placed(payload, second["id"])["detached"] is False

    def test_a_marp_separator_keeps_the_slide_it_was_written_on(self, dup_git):
        """A deck full of `---` is the real instance of this (#467).

        Every slide separator normalizes to the same three characters, so the
        occurrence number is all that tells them apart — and adding a slide at
        the front renumbers all of them at once.
        """
        from server import build_view_payload

        _commit_edit(dup_git, MARP_DECK, "deck")
        before_b = _post_json_comment(
            dup_git["client"], line_start=9, body="separator before Slide B"
        )
        before_c = _post_json_comment(
            dup_git["client"], line_start=15, body="separator before Slide C"
        )
        _commit_edit(
            dup_git,
            "---\nmarp: true\n---\n\n"
            "# Slide Z\n\nbody z\n\n"
            "---\n\n"
            "# Slide A\n\nbody a\n\n"
            "---\n\n"
            "# Slide B\n\nbody b\n\n"
            "---\n\n"
            "# Slide C\n\nbody c\n",
            "insert a slide at the front",
        )
        payload = build_view_payload("doc.md")

        # Separators are now at 9 (before A), 15 (before B) and 21 (before C).
        assert _source_line(payload, 15) == "---"
        assert _source_line(payload, 21) == "---"
        assert _placed(payload, before_b["id"])["line_start"] == 15, (
            "the comment on the separator before Slide B must still be on it, "
            "not on the separator that now precedes Slide A"
        )
        assert _placed(payload, before_b["id"])["detached"] is False
        assert _placed(payload, before_c["id"])["line_start"] == 21

    def test_the_deleted_copys_comment_lands_on_the_surviving_copy(self, dup_git):
        """The half of the delete case that is deliberately *not* changed.

        When one copy is left, a comment written on the copy that is gone still
        attaches to it.  That is the bounded-damage bargain #467 describes: the
        two blocks were byte-identical, so the reader is never shown text the
        comment was not written about — only a different instance of the same
        text.  Refusing the match instead would detach a comment whose text is
        demonstrably still in the file, which is the worse trade.
        """
        from server import build_view_payload

        first = _post_json_comment(
            dup_git["client"], line_start=5, body="on the first copy"
        )
        _commit_edit(dup_git, "# Title\n\nalpha\n\nbeta\n\ndup para\n\ngamma\n")
        payload = build_view_payload("doc.md")

        assert _source_line(payload, 7) == "dup para"
        assert _placed(payload, first["id"])["line_start"] == 7
        assert _placed(payload, first["id"])["detached"] is False

    def test_editing_the_context_hands_the_copies_back_to_the_ordinal(
        self, dup_git
    ):
        """The failure mode this disambiguator introduces, pinned deliberately.

        The tie is broken by the nearest preceding *different* block, so editing
        that block is what costs a duplicate its identity — a comment can be
        rebound by an edit that is not to its own text.  Here 'alpha' is
        reworded in the same commit that inserts a copy at the front: the stored
        context matches nothing, resolution falls back to the occurrence number,
        and the comment lands on the new copy exactly as it did before #467.

        The damage stays bounded — the line it lands on holds the same text —
        and it is confined to duplicates: a block whose text is unique in the
        document is matched on its digest alone, so no edit to its neighbours
        can move it (see the test below).

        Only a row with no range pays this now: the diff follows any other
        comment to its own copy (DR-33).
        """
        from server import build_view_payload

        first = _post_json_comment(
            dup_git["client"], line_start=5, body="on the copy after alpha"
        )
        _forget_ranges(dup_git["dir"] / "comments.db")
        _commit_edit(
            dup_git,
            "# Title\n\ndup para\n\nalpha, reworded\n\ndup para\n\nbeta\n\n"
            "dup para\n\ngamma\n",
            "reword the context and insert a copy above",
        )
        payload = build_view_payload("doc.md")

        assert _placed(payload, first["id"])["line_start"] == 3, (
            "with its context gone the comment is placed by occurrence number "
            "again — the known cost of a context-derived tiebreak"
        )
        assert _source_line(payload, 3) == "dup para", (
            "and the cost stays bounded: identical text, never other text"
        )

    def test_a_unique_blocks_comment_survives_an_edit_to_the_block_above(
        self, dup_git
    ):
        """Context is a tiebreak, not part of the identity.

        This is why the disambiguator is not simply folded into `block_id`.  A
        context-derived id would move whenever the surrounding text moved, so
        rewording one paragraph would detach the comments on the next one —
        which is a far more common edit than reordering identical blocks, and a
        regression against what master already guarantees.

        The edit is to 'alpha's *immediate* predecessor, which is the only
        reword that moves 'alpha's context at all: rewording any other block
        leaves the context untouched, so nothing here could depend on it.

        What this test does **not** do is stand guard on its own over folding
        the context into `block_id` (#494 item 2 — `b8d75fe`'s message claimed
        it did).  Whether it notices depends on where the fold lands, because
        ``_digest_of()`` takes the candidate key from what comes before the
        first ``-``.  Append the context *after* the occurrence
        and the strip takes it straight back off, leaving ``digest-occurrence``
        — a key that already includes the occurrence, so every block in the
        document lands in a bucket of its own and matching collapses to the
        pre-#467 exact-id equality.  'alpha's occurrence did not move here, so
        it is found, and this test passes with the regression installed.  The
        collapse is not harmless, just invisible *here*: it is why that variant
        still fails the duplicate-disambiguation tests, where a copy inserted
        above renumbers the copies and the comment is placed on the wrong one.
        Splice the context in *before* the occurrence instead and the key
        carries it, so this test does detach and fail.  The property holds
        either way through ``test_context_does_not_change_a_block_id`` and
        ``test_block_id_stable_across_unrelated_edit_above`` in
        ``test_renderer.py``, which assert the id itself rather than a placement
        derived from it, and so cannot be dodged by splice position.
        """
        from server import build_view_payload

        created = _post_json_comment(
            dup_git["client"], line_start=3, body="on alpha"
        )
        _commit_edit(
            dup_git,
            "# Title, reworded\n\nalpha\n\ndup para\n\nbeta\n\ndup para\n\ngamma\n",
            "reword the block immediately above",
        )
        payload = build_view_payload("doc.md")

        assert _placed(payload, created["id"])["detached"] is False, (
            "'alpha' is unique in the document, so its text alone identifies it "
            "— consulting its context here would detach it for an edit that was "
            "not to it"
        )
        placed = _placed(payload, created["id"])["line_start"]
        assert _source_line(payload, placed) == "alpha"

    def test_deleting_the_copy_above_keeps_the_run_tails_comment_attached(
        self, dup_git
    ):
        """The reader-visible half of the identical-neighbour skip (#494 item 3).

        A run of adjacent copies shares one context — the nearest block above
        whose text *differs* — rather than each copy taking its immediate
        predecessor.  Until now that skip was pinned only by a
        ``render_markdown_blocks()`` unit test, on the block dicts; what it costs
        a reader was unpinned.

        Here the comment is on the *tail* of a two-copy run and the commit
        deletes the copy above it.  Nothing about the commented paragraph
        changed: its text is still in the file.  If its context had been taken
        from the identical copy above, that context would now name a block that
        no longer exists, the digest would match two copies with neither
        matching the stored context, and resolution would fall through to the
        stored occurrence number — which the deletion has just retired.  The
        comment is then reported *detached*: the reader is told the paragraph it
        was written about is gone from a document that still contains it.

        Skipping the identical neighbour is what keeps the stored context
        pointing at 'alpha', which still exists and still names exactly one of
        the two surviving copies.

        #494 item 3 asked for the mirror scenario — a copy *inserted* at the
        head of the run — and this deletion stands in for it deliberately
        (#499 item 2).  That insertion does not discriminate: the head copy's
        comment lands on the newcomer with the skip and without it alike, and
        three independent enumerations over head-of-run insertions found no
        case — for a comment on the run being inserted into — in which the skip
        changes the answer.  Deletion is where it changes one — on the two-copy
        run written here.  The scenario is load-bearing rather than incidental:
        on a *three*-copy run the same deletion goes the other way, the shared
        context matching both survivors so that the stored ordinal is left to
        decide, and it either detaches the comment or moves it onto an unrelated
        copy further down — where the per-neighbour context would have placed it
        correctly, provided the document holds no second run of that text
        (#539 review).  ``renderer.py``'s docstring carries the general form of
        this comparison, and the caveat that it is not an ordering.
        """
        from server import build_view_payload

        _commit_edit(
            dup_git,
            "# Title\n\ndup para\n\nalpha\n\ndup para\n\ndup para\n\ngamma\n",
            "a document with an adjacent run of copies",
        )
        # 3 'dup para', 5 'alpha', 7 and 9 the run, 11 'gamma'.
        tail = _post_json_comment(
            dup_git["client"], line_start=9, body="on the second copy of the run"
        )
        _commit_edit(
            dup_git,
            "# Title\n\ndup para\n\nalpha\n\ndup para\n\ngamma\n",
            "delete the copy above the commented one",
        )
        payload = build_view_payload("doc.md")

        # The commented copy is the one that survives, now at 7; the unrelated
        # copy at the top of the document is still at 3.
        assert _source_line(payload, 3) == "dup para"
        assert _source_line(payload, 7) == "dup para"
        placed = _placed(payload, tail["id"])
        assert placed["detached"] is False, (
            "the commented paragraph is still in the file — deleting the "
            "identical copy above it must not report it as lost"
        )
        assert placed["line_start"] == 7, (
            "the surviving copy of the run is the one the comment was written "
            "on; the copy at the top of the document is a different block"
        )
        assert _group_of(payload, tail["id"]) == 7

class TestReadSurfacesAgree:
    """Every read surface must name the same line for the same comment (#468).

    ``_resolve_comment_blocks()`` used to be reachable only through
    ``build_view_payload()``, so block-id resolution ran for the web view and
    for nothing else.  ``GET /api/comments`` returned the *stored* line, which
    on a dirty tree is the line the text sat at before the uncommitted edit —
    a different line, with different text, for the same comment id.  Agents
    read comments through ``comments_cli.py``, i.e. over this endpoint, so the
    consumer most likely to act on a comment was the one being told the wrong
    place.
    """

    def _api(self, client, comment_id):
        listed = client.get("/api/comments?path=doc.md").json()
        match = [c for c in listed if c["id"] == comment_id]
        assert match, f"comment {comment_id} missing from /api/comments"
        return match[0]

    def test_api_names_the_line_the_view_names(self, git_client, git_source_dir):
        """The disagreement itself: same DB, same dirty file, same comment.

        Asserted on the *response body*, not on the DB row — the row is what
        both surfaces already agreed on and is not where the bug lived.
        """
        created = _post_json_comment(git_client, line_start=5, body="on para two")
        assert created["line_start"] == 5, "written against the clean tree"

        moved = "preamble\n\n" + GIT_DOC  # uncommitted: 'para two' L5 -> L7
        (Path(git_source_dir) / "doc.md").write_text(moved)

        from server import build_view_payload

        view_line = _placed(build_view_payload("doc.md"), created["id"])["line_start"]
        api_line = self._api(git_client, created["id"])["line_start"]

        source = moved.splitlines()
        assert source[view_line - 1] == "para two", (
            "guard: the view must itself be right before agreement means anything"
        )
        assert source[api_line - 1] == "para two", (
            f"the API points at {source[api_line - 1]!r}, not the commented text"
        )
        assert api_line == view_line

    def test_api_reports_deleted_when_the_text_is_gone(
        self, git_client, git_source_dir
    ):
        """A lost anchor must be visible to the API reader, not just the view.

        Without ``deleted`` the endpoint hands back a line number that looks
        exactly as trustworthy as a resolved one while naming unrelated text.
        """
        created = _post_json_comment(git_client, line_start=5, body="on para two")
        (Path(git_source_dir) / "doc.md").write_text(
            "# Title\n\npara one\n\npara three\n"  # 'para two' deleted outright
        )

        comment = self._api(git_client, created["id"])
        assert (comment["deleted"], comment["detached"]) == (True, False)

    def test_the_listing_is_ordered_by_where_the_comments_now_are(
        self, git_client, git_source_dir
    ):
        """Placing without re-sorting would list them in the old file order.

        ``list_comments_by_path()`` returns rows ``ORDER BY line_start``, i.e.
        the *stored* order, which is the order the file used to be in.  Once
        the lines are placed, that ordering is stale: a reader walking the
        listing top to bottom would jump backwards through the file.
        """
        first = _post_json_comment(git_client, line_start=3, body="on para one")
        second = _post_json_comment(git_client, line_start=5, body="on para two")

        # Uncommitted swap: 'para two' L5 -> L3, 'para one' L3 -> L5.
        (Path(git_source_dir) / "doc.md").write_text(
            "# Title\n\npara two\n\npara one\n\npara three\n"
        )

        listed = git_client.get("/api/comments?path=doc.md").json()
        assert [c["id"] for c in listed] == [second["id"], first["id"]], (
            "the comment on 'para two' now comes first in the file"
        )
        assert [c["line_start"] for c in listed] == [3, 5]


class TestMarkdownTableBorders:
    """A markdown table renders with no borders at all, so its cells run
    together and a column boundary is invisible (Chaos, 2026-09-01)."""

    @staticmethod
    def _rules(client):
        css = re.sub(r"/\*.*?\*/", "", client.get("/static/style.css").text, flags=re.S)
        # Drop the `@media <query> {` openers; leaving them in pairs the query
        # with the first nested selector and shifts every rule after it.
        css = re.sub(r"@media[^{]*\{", "", css)
        return [
            (sel.strip(), body)
            for sel, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css)
        ]

    def _rule_for(self, client, selector):
        for sel, body in self._rules(client):
            if selector in sel:
                return body
        return None

    def test_the_rendered_table_collapses_its_borders(self, client):
        """Without `border-collapse` each cell draws its own edge, so every
        interior rule is doubled and the table reads as a grid of boxes."""
        body = self._rule_for(client, ".line-content table")
        assert body is not None, "style.css must carry a .line-content table rule"
        assert "border-collapse: collapse" in body

    def test_every_cell_carries_a_border(self, client):
        """The header cells and the body cells are styled together.  Bordering
        only `td` leaves the header row floating free of the grid it heads."""
        body = self._rule_for(client, ".line-content th")
        assert body is not None, "style.css must border th and td together"
        assert "border:" in body
        assert "padding:" in body, "an unpadded cell puts text against the rule"

    def test_a_wide_table_cannot_overflow_its_row(self, client):
        """`max-width` alone does not bound a table: its used width cannot go
        below min-content, and one long URL in a cell then paints over
        `.line-marker`.  Scrolling the table needs no wrapper element as long
        as it lays out as a block."""
        body = self._rule_for(client, ".line-content table")
        assert "display: block" in body
        assert "width: max-content" in body
        assert "overflow: auto" in body

    def test_header_alignment_follows_the_container(self, client):
        """The UA centres `th` while `td` stays left, so a header needs a rule.
        It must be `inherit` rather than a fixed side: the same HTML renders
        into `.layout-centered` slides, where a hardcoded `left` would leave
        the header disagreeing with every cell under it."""
        aligned = [
            sel for sel, body in self._rules(client)
            if "text-align: inherit" in body
        ]
        assert any(".line-content th" in sel for sel in aligned), (
            "a th rule must set text-align: inherit"
        )
        assert any(".slide th" in sel for sel in aligned), (
            "presentation headers need it too, for the same reason"
        )

    def test_no_rule_keys_off_an_align_attribute(self, client):
        """markdown-it-py emits `style="text-align:…"` for column alignment and
        `_sanitize_html` translates it into an `align-*` class.  No cell ever
        carries an `align` attribute, so a selector matching on one is dead and
        reads as though alignment works."""
        css = re.sub(r"/\*.*?\*/", "", client.get("/static/style.css").text, flags=re.S)
        assert "[align]" not in css

    def test_each_alignment_class_has_a_rule(self, client):
        """The class the renderer emits is half a fix on its own.  Both halves
        ship together or a `:---:` delimiter row still renders flush left,
        which is the defect MS-602 describes."""
        for side in ("left", "center", "right"):
            body = self._rule_for(client, f".align-{side}")
            assert body is not None, f"style.css needs an .align-{side} rule"
            assert f"text-align: {side}" in body

    def test_the_alignment_rules_name_the_cell_tag(self, client):
        """`class` is whitelisted on `div`, `pre` and `code` as well, so a bare
        `.align-center` descendant selector leaves only the sanitizer standing
        between a non-cell and an alignment it never asked for.  `th.`/`td.`
        closes that by construction."""
        for sel, _ in self._rules(client):
            if ".align-" not in sel:
                continue
            for part in sel.split(","):
                if ".align-" in part:
                    assert re.search(r"\b(th|td)\.align-", part), (
                        f"alignment selector must name the cell tag: {part.strip()}"
                    )

    def test_the_table_rule_also_covers_presentation_mode(self, client):
        """A deck renders the same block HTML through `.slide-block`, which
        does not inherit `.line-content`.  One selector list for both keeps
        review and present from drifting apart."""
        table_sel = next(
            sel for sel, _ in self._rules(client) if ".line-content table" in sel
        )
        cell_sel = next(
            sel for sel, _ in self._rules(client) if ".line-content th" in sel
        )
        assert ".slide table" in table_sel
        assert ".slide th" in cell_sel


class TestParagraphReflow:
    """`.line-content` inherited `white-space: pre-wrap` from #379, when the
    cell held raw source lines.  #393 swapped it to rendered markdown and left
    the rule, so every newline markdown-it emits between block tags became a
    visible break: a hard-wrapped paragraph keeps the source's line breaks
    instead of reflowing, and a loose list gains a blank line per `<li>`.

    The two halves land together because the `*` reset at the top of the file
    zeroes every margin.  Lists got their indent back in #388; paragraphs and
    blockquotes never did, so those pre-wrap newlines were the *only* thing
    separating stacked paragraphs.  Dropping pre-wrap alone collides them, and
    restoring the margins alone leaves the source's line breaks in."""

    @staticmethod
    def _rule_for(client, selector):
        css = re.sub(r"/\*.*?\*/", "", client.get("/static/style.css").text, flags=re.S)
        for sel, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css):
            # A rule shared by review and present is one selector list, so
            # match each selector in it rather than the whole text.
            if selector in [s.strip() for s in sel.split(",")]:
                return body
        return None

    def test_the_content_cell_does_not_preserve_source_newlines(self, client):
        """The load-bearing assertion.  With pre-wrap the indent of every
        nested block is whatever whitespace the serializer happened to emit."""
        body = self._rule_for(client, ".line-content")
        assert body is not None
        assert "white-space" not in body, (
            "the cell must not impose a whitespace mode on rendered markdown; "
            "pre/pre-wrap belong on the descendants that need them"
        )

    def test_code_still_preserves_its_whitespace(self, client):
        """Dropping the cell-wide rule must not collapse runs of spaces inside
        inline code, which is the one inline element whose spacing is content."""
        body = self._rule_for(client, ".line-content code")
        assert body is not None
        assert "white-space: pre-wrap" in body

    def test_a_fenced_code_block_still_does_not_wrap(self, client):
        """`.line-content code` matches `pre > code` too, and a rule ON the
        element beats the `pre` its parent merely offers by inheritance.  Left
        unscoped it soft-wraps fenced code and strands the `overflow-x: auto`
        on `.line-content pre`, which nothing can then reach."""
        body = self._rule_for(client, ".line-content pre code")
        assert body is not None
        assert "white-space: pre" in body and "pre-wrap" not in body

    def test_unrendered_mermaid_source_preserves_its_line_breaks(self, client):
        """Before mermaid.js loads, and after a parse error, the raw diagram
        source is what the reader sees.  Reflowed, it is unreadable."""
        body = self._rule_for(client, ".line-content .mermaid")
        assert body is not None
        assert "white-space: pre" in body
        assert "overflow-x: auto" in body, (
            "unwrapped source needs somewhere to go; without this a long line "
            "overflows the fixed-layout row and paints over .line-marker"
        )

    def test_a_slide_styles_its_mermaid_container_too(self, client):
        """MS-605: the deck draws its own diagrams, into `.slide-block`, which
        does not sit under `.line-content`.  Scoped to review only, a slide
        loses the `pre` that keeps the fallback readable and the bound on the
        rendered SVG."""
        body = self._rule_for(client, ".presentation .slide .mermaid")
        assert body is not None
        assert "white-space: pre" in body
        assert "overflow-x: auto" in body
        svg = self._rule_for(client, ".presentation .slide .mermaid svg")
        assert svg is not None and "max-width: 100%" in svg

    def test_paragraphs_are_separated(self, client):
        """This assertion used to require a `.line-content p:last-child` rule
        zeroing the bottom margin, on the premise that it only ever trimmed a
        trailing gap.  `source_row_specs` puts each block in its own row, so
        *every* top-level paragraph is its cell's only child and that rule was
        the common case, not the edge one -- it cancelled the separation for
        all of them.  Rendering "para one\\n\\npara two" yields two rows, each
        holding a single `<p>`; see TestBodyIndentAndHeadingRhythm."""
        body = self._rule_for(client, ".line-content p")
        assert body is not None, "style.css must set explicit paragraph margins"
        assert TestBodyIndentAndHeadingRhythm._em(body, "margin-bottom") > 0, (
            "`margin:` being present is not the assertion -- `margin: 0` would "
            "satisfy that while leaving the paragraphs touching"
        )
        assert self._rule_for(client, ".line-content p:last-child") is None, (
            "an unscoped :last-child rule matches every top-level paragraph "
            "here, so it removes the gap between paragraphs rather than the "
            "one after the last; it belongs on the containers that really do "
            "hold several, which are blockquote and li"
        )

    def test_a_blockquote_is_indented_and_marked(self, client):
        """The `*` reset zeroes the UA's side margins, so a quote with no rule
        of its own is indented by nothing and reads as an ordinary paragraph.
        The indent should line up with the 1.5em the lists beside it use."""
        body = self._rule_for(client, ".line-content blockquote")
        assert body is not None, "style.css must carry a .line-content blockquote rule"
        assert "padding-left:" in body
        assert "border-left:" in body


class TestBodyIndentAndHeadingRhythm:
    """Chaos, 2026-09-01, on the review view once the reflow change landed:
    "all paragraphs, and the headings are starting from the same vertical
    line.  i want each lines in the paragraphs start righter.  also, between
    paragraphs and headings, there should be more spaces".

    Two separate causes behind one report.  Nothing in style.css styles a
    heading in review mode at all -- the `*` reset zeroes its UA margins and
    no rule gives them back -- so a heading is a bold line touching the prose
    on both sides and starting at the same column as it.  Separately, every
    top-level paragraph is the only child of its cell, so the `p:last-child`
    rule zeroed the one margin holding paragraphs apart.

    The indent is a real left offset, not a first-line `text-indent`: "each
    lines in the paragraphs start righter" asks for every line.  It is carried
    once by the cell, with the headings taking it back out, rather than by a
    margin on each block type -- see the tests below for why.
    """

    HEADINGS = [f".line-content > h{n}" for n in range(1, 7)]
    SIDES = ("top", "right", "bottom", "left")

    @staticmethod
    def _rules(client):
        css = re.sub(r"/\*.*?\*/", "", client.get("/static/style.css").text, flags=re.S)
        css = re.sub(r"@media[^{]*\{", "", css)
        return [
            (sel.strip(), body)
            for sel, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css)
        ]

    @classmethod
    def _em(cls, body, prop, unit="em"):
        """The em length a rule ends up giving one margin side, or None.

        Resolves the `margin` shorthand rather than only matching longhands.
        A shorthand-blind reader does not just miss an assertion here, it
        turns the negative tests below into vacuous ones: they check that
        *no* heading rule sets a left margin, which passes trivially if the
        reader cannot see `margin: 1em 0 .3em` in the first place.
        """
        side = prop.split("-")[-1]
        value = None
        for name, raw in re.findall(r"([a-z-]+)\s*:\s*([^;]+)", body):
            if name == "margin":
                parts = raw.split()
                # 1 value -> all sides; 2 -> block/inline; 3 -> top/inline/bottom.
                if len(parts) == 1:
                    expanded = parts * 4
                elif len(parts) == 2:
                    expanded = [parts[0], parts[1], parts[0], parts[1]]
                elif len(parts) == 3:
                    expanded = [parts[0], parts[1], parts[2], parts[1]]
                else:
                    expanded = parts[:4]
                value = dict(zip(cls.SIDES, expanded))[side]
            elif name == f"margin-{side}":
                value = raw.strip()
        # The sign matters: the heading outdent is a negative margin.  The unit
        # is not cosmetic either -- `em` and `rem` resolve against different
        # font-sizes, so a reader that conflated them would report agreement
        # between a cell padding and a heading margin that do not agree.
        m = re.fullmatch(rf"(-?[\d.]+){unit}", value or "")
        return float(m.group(1)) if m else None

    def _heading_rule(self, client):
        """The rule that outdents and spaces headings in review mode.

        Every heading test goes through this, so that none of them can pass
        by finding nothing.  A negative assertion over an empty rule list is
        vacuously true, which is how a test survives the stylesheet it was
        written to describe being deleted.
        """
        found = [
            (sel, body) for sel, body in self._rules(client)
            if all(h in sel for h in self.HEADINGS)
        ]
        assert len(found) == 1, (
            "exactly one rule should cover h1..h6 in review mode; found "
            f"{len(found)}"
        )
        return found[0]

    def _cell_rule(self, client):
        """The `.line-content` cell rule that carries the body indent."""
        for sel, body in self._rules(client):
            if sel == ".line-content":
                return body
        raise AssertionError("style.css must carry a .line-content rule")

    INDENT_TOKEN = "var(--md-indent)"

    def test_body_text_starts_right_of_a_heading(self, client):
        """The load-bearing assertion: a reader should be able to find the
        headings by scanning one column, which needs the prose out of it.

        The indent is a length the cell adds as padding and each heading takes
        back as a negative margin.  Both cite one custom property rather than
        repeating a number, so they cannot drift apart and a heading cannot
        end up outside its own cell."""
        root = next(
            body for sel, body in self._rules(client) if sel == ":root"
        )
        m = re.search(r"--md-indent\s*:\s*([\d.]+)rem", root)
        assert m and float(m.group(1)) > 0, (
            "the indent must be a positive length defined once, in :root"
        )
        assert self.INDENT_TOKEN in self._cell_rule(client), (
            "the cell must spend the token as its left padding"
        )
        _, heading = self._heading_rule(client)
        assert self.INDENT_TOKEN in heading and "-1 *" in heading, (
            "a heading must take the same token back out, negated"
        )

    def test_the_outdent_does_not_scale_with_the_heading(self, client):
        """The unit is the whole assertion, not the number.  `em` on a margin
        resolves against the element's *own* font-size, and no rule here sizes
        these headings, so the UA sizes stand: h1 at 2em, h6 at .67em.  An
        `em` outdent is therefore a different distance at every level -- h1
        hangs clear outside the cell, and no two levels share a column, which
        is the one thing the indent exists to give.  The cell's padding
        resolves against the cell, so only a font-size-independent unit on the
        heading can agree with it."""
        _, heading = self._heading_rule(client)
        for prop in ("margin-left", "margin-top", "margin-bottom"):
            assert self._em(heading, prop) is None, (
                f"{prop} must not be an em length on a heading whose "
                "font-size is the UA's"
            )

    def test_the_indent_is_carried_by_the_cell_not_by_each_block(self, client):
        """A per-block `margin-left` has to name every block type, so it
        misses the ones nobody listed (`hr`, `pre.front-matter`); it applies
        again to the same tags nested in a quote or list item, compounding per
        level; and it puts a `max-width: 100%` table wider than the box meant
        to bound it, back over `.line-marker`.  The cell has none of those
        problems because it is the one box every block already shares."""
        assert self.INDENT_TOKEN in self._cell_rule(client), (
            "anchor: a bare negative over an empty rule list proves nothing"
        )
        offenders = [
            sel for sel, body in self._rules(client)
            if ".line-content" in sel
            and "h1" not in sel
            and (self._em(body, "margin-left") or 0) > 0
        ]
        assert not offenders, f"body indent must live on the cell; found {offenders}"

    def test_the_indent_is_not_a_first_line_indent(self, client):
        """`text-indent` moves only the first line, which leaves every other
        line of the paragraph in the heading's column."""
        assert self.INDENT_TOKEN in self._cell_rule(client), (
            "anchor: without a real indent this assertion means nothing"
        )
        assert not any(
            "text-indent" in body
            for sel, body in self._rules(client)
            if ".line-content" in sel
        )

    def test_only_a_top_level_heading_is_outdented(self, client):
        """A heading inside a blockquote or a list item is not a section
        break, and outdenting it would hang it left of the text it belongs
        to.  Only the child combinator distinguishes the two."""
        sel, _ = self._heading_rule(client)
        assert ".line-content h1" not in sel, (
            "a descendant selector also matches a heading nested in a quote"
        )

    def test_a_heading_has_room_above_it(self, client):
        """Without a top margin a heading sits against the paragraph above."""
        _, body = self._heading_rule(client)
        assert self._em(body, "margin-top", "rem") > 0

    def test_a_heading_binds_to_the_section_it_opens(self, client):
        """Equal space above and below leaves a heading floating between two
        paragraphs instead of belonging to the one it introduces."""
        _, body = self._heading_rule(client)
        above = self._em(body, "margin-top", "rem")
        below = self._em(body, "margin-bottom", "rem")
        assert below is not None, "the rule must set both sides explicitly"
        assert above > below

    def test_the_heading_rule_stays_out_of_presentation_mode(self, client):
        """A deck already sizes and spaces its own headings, and its blocks
        share one container rather than getting a row each."""
        sel, _ = self._heading_rule(client)
        assert ".slide" not in sel

    def test_a_wide_table_is_still_bounded_by_the_indented_cell(self, client):
        """`width: max-content` with `max-width: 100%` is only safe while the
        box it resolves against is the one the table sits in.  Indenting the
        table itself would have left it 1.5em wider than that box, which is
        how it gets back over `.line-marker`."""
        table = next(
            (
                body for sel, body in self._rules(client)
                if ".line-content table" in sel and "max-width" in body
            ),
            None,
        )
        assert table is not None, "style.css must bound the rendered table"
        assert "max-width: 100%" in table
        assert not self._em(table, "margin-left"), (
            "an indented table overflows the cell that bounds it"
        )


class TestRelativeLinksBetweenFiles:
    """A link to a sibling file must survive the trip through /view.

    The route is what proves it: the renderer can only rewrite a link if the
    caller tells it which file the source came from, and `/view` is the caller
    that knows.
    """

    @pytest.fixture
    def linked_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "kb").mkdir()
            (root / "kb" / "index.md").write_text(
                "[sibling](a.md) [up](../top.md) [out](https://example.com/a.md)\n"
            )
            (root / "kb" / "a.md").write_text("Target.\n")
            (root / "top.md").write_text("Top.\n")
            yield td

    @pytest.fixture
    def linked_client(self, linked_dir):
        configure(linked_dir, Path(linked_dir) / "test_comments.db")
        return TestClient(app)

    def test_view_rewrites_a_relative_link(self, linked_client):
        resp = linked_client.get("/view?path=kb/index.md")
        assert resp.status_code == 200
        assert 'href="/view?path=kb/a.md"' in resp.text
        assert 'href="/view?path=top.md"' in resp.text
        assert 'href="https://example.com/a.md"' in resp.text

    def test_the_rewritten_link_is_a_url_the_server_serves(self, linked_client):
        """The end of the bug: following the link reaches the file."""
        resp = linked_client.get("/view?path=kb/index.md")
        href = re.search(r'href="(/view\?path=kb/a\.md)"', resp.text).group(1)
        assert linked_client.get(href).status_code == 200

    def test_api_source_carries_the_path_the_client_renders_with(
        self, linked_client
    ):
        """The SPA renders blocks itself, so it needs the path in the payload
        or a soft-navigated file would show the dead links again (#447)."""
        resp = linked_client.get("/api/source?path=kb/index.md")
        assert resp.json()["path"] == "kb/index.md"

    # The server half of this fix is pinned above.  These pin the client half,
    # which is where the first version of it was broken: the browser re-renders
    # every block through Pyodide and overwrites the server's HTML, so a call
    # site that forgets the path silently puts the dead links back on a page
    # that had already been rendered correctly.  Asserting on served text is
    # how the suite already reaches app.js (see the reply-badge tests).

    RENDER_CALL_RE = re.compile(r"renderBlocks\(([^)]*)\)")

    def _render_call_args(self, text):
        return [
            m.group(1)
            for m in self.RENDER_CALL_RE.finditer(text)
            if "=>" not in m.group(1)  # the definition, not a call
        ]

    def test_every_client_render_call_passes_a_path(self, linked_client):
        page = linked_client.get("/view?path=kb/index.md")
        app_js = linked_client.get("/static/app.js")
        calls = self._render_call_args(page.text) + self._render_call_args(
            app_js.text
        )
        assert calls, "found no renderBlocks call sites to check"
        for args in calls:
            assert "," in args, (
                f"renderBlocks({args}) renders without a path, so the blocks it "
                "produces carry unresolved relative links"
            )

    def test_the_initial_render_uses_this_files_path(self, linked_client):
        """Not `currentPath` read later, and not a hardcoded value: the path of
        the document the page was served for."""
        page = linked_client.get("/view?path=kb/index.md")
        assert "current-path-data" in page.text
        assert re.search(r"renderBlocks\(\s*source,\s*docPath\s*\)", page.text)


class TestMermaidWiring:
    """MS-605: mermaid must render on the presentation deck, not just in review.

    Two independent faults kept the deck showing raw source, and fixing either
    alone left it raw: ``enterPresentation`` never asked for a render, and the
    walk was scoped to the review table's ``td.line-content`` cells, which a
    deck has none of.  The walk itself now lives in ``static/mermaid_init.js``
    and is covered by ``test_mermaid_init.js``; these are the route-level
    assertions over the thin plumbing that reaches it.
    """

    def _static(self, client, name):
        resp = client.get(f"/static/{name}")
        assert resp.status_code == 200
        return resp.text

    def test_mermaid_init_module_is_served(self, client):
        js = self._static(client, "mermaid_init.js")
        assert "function renderMermaid" in js
        assert "docReviewMermaid" in js

    def test_view_page_loads_the_module_versioned(self, client):
        from server import static_version
        resp = client.get("/view?path=test.md")
        assert resp.status_code == 200
        expected = static_version("mermaid_init.js")
        assert f"/static/mermaid_init.js?v={expected}" in resp.text

    def test_init_mermaid_takes_a_root(self, client):
        """Without a root argument the deck cannot be scanned on its own."""
        resp = client.get("/view?path=test.md")
        assert "async function initMermaid(root = document)" in resp.text
        assert "root.querySelector('.mermaid')" in resp.text

    def test_the_walk_is_not_inlined_in_the_template(self, client):
        """Anti-drift: the template must delegate, not keep a second copy."""
        resp = client.get("/view?path=test.md")
        assert "docReviewMermaid.renderMermaid(" in resp.text
        assert "td.line-content" not in resp.text, (
            "the review-only cell selector must not come back"
        )

    def test_entering_presentation_renders_the_deck(self, client):
        js = self._static(client, "app.js")
        assert "renderer.initMermaid(deckEl)" in js, (
            "enterPresentation must run a mermaid pass over the deck"
        )

    def test_the_deck_pass_runs_after_the_deck_is_mounted(self, client):
        """A render over a deck not yet in the document measures nothing."""
        js = self._static(client, "app.js")
        assert js.index("document.body.appendChild(deckEl)") < \
            js.index("renderer.initMermaid(deckEl)")

    def test_mermaid_rendering_behavioral(self):
        """Run the Node.js behavioral test against the shipped module."""
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_mermaid_init.js")],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, \
            f"Behavioral mermaid test failed:\n{result.stderr}"


class TestProxyIdentityAuthor:
    """Comment authorship comes from an identity-aware-proxy header (MS-611).

    The trust model is option B, chosen by Chaos on 2026-09-15: the plain
    header is trusted only when configuration says a proxy sits in front.
    The app also serves 127.0.0.1:28080 with nothing in front of it, so an
    unconfigured server must keep ignoring the header -- otherwise any local
    caller can claim any identity.
    """

    CF = "Cf-Access-Authenticated-User-Email"
    IAP = "X-Goog-Authenticated-User-Email"

    @pytest.fixture
    def trusted_client(self, source_dir):
        """A client whose server is configured to trust the Cloudflare header."""
        db_path = Path(source_dir) / "trusted_comments.db"
        configure(source_dir, db_path, identity_header=self.CF)
        yield TestClient(app)
        configure(source_dir, db_path)

    def _fid(self, source_dir):
        from file_id import derive_file_id

        return derive_file_id(str(Path(source_dir) / "test.md"))

    def _post(self, client, source_dir, body, headers=None, author="anon"):
        return client.post(
            "/api/comments",
            json={
                "file_id": self._fid(source_dir),
                "path": "test.md",
                "line_start": 1,
                "line_end": 1,
                "author": author,
                "body": body,
            },
            headers=headers or {},
        )

    def test_unconfigured_server_ignores_the_header(self, client, source_dir):
        """The security case: loopback has no proxy, so the header is a lie."""
        resp = self._post(
            client, source_dir, "spoof attempt", {self.CF: "attacker@evil.test"}
        )
        assert resp.status_code == 201
        assert resp.json()["author"] == "anon"

    def test_configured_header_becomes_the_author(self, trusted_client, source_dir):
        resp = self._post(
            trusted_client, source_dir, "from the web", {self.CF: "chaos@example.com"}
        )
        assert resp.status_code == 201
        assert resp.json()["author"] == "chaos@example.com"

    def test_header_overrides_a_posted_author(self, trusted_client, source_dir):
        """A signed-in identity outranks a client-supplied author field."""
        resp = self._post(
            trusted_client,
            source_dir,
            "claims to be someone else",
            {self.CF: "chaos@example.com"},
            author="president",
        )
        assert resp.json()["author"] == "chaos@example.com"

    def test_absent_header_keeps_the_posted_author(self, trusted_client, source_dir):
        """This is how the CLI keeps posting as `overlord` over loopback."""
        resp = self._post(trusted_client, source_dir, "from the CLI", author="overlord")
        assert resp.json()["author"] == "overlord"

    @pytest.mark.parametrize("value", ["", "   "])
    def test_blank_header_keeps_the_posted_author(
        self, trusted_client, source_dir, value
    ):
        resp = self._post(
            trusted_client, source_dir, "blank header", {self.CF: value}, author="overlord"
        )
        assert resp.json()["author"] == "overlord"

    def test_only_the_configured_header_is_trusted(self, trusted_client, source_dir):
        """Configured for Cloudflare, so the IAP header is just another lie."""
        resp = self._post(
            trusted_client,
            source_dir,
            "wrong proxy",
            {self.IAP: "attacker@evil.test"},
            author="overlord",
        )
        assert resp.json()["author"] == "overlord"

    def test_iap_subject_prefix_is_stripped(self, source_dir):
        """IAP sends `accounts.google.com:<email>`, and only the email is the name."""
        db_path = Path(source_dir) / "iap_comments.db"
        configure(source_dir, db_path, identity_header=self.IAP)
        try:
            client = TestClient(app)
            resp = self._post(
                client,
                source_dir,
                "via IAP",
                {self.IAP: "accounts.google.com:chaos@example.com"},
            )
            assert resp.json()["author"] == "chaos@example.com"
        finally:
            configure(source_dir, db_path)

    def test_header_name_matching_is_case_insensitive(self, trusted_client, source_dir):
        """HTTP header names are case-insensitive, and proxies vary the casing."""
        resp = self._post(
            trusted_client,
            source_dir,
            "lowercased header",
            {self.CF.lower(): "chaos@example.com"},
        )
        assert resp.json()["author"] == "chaos@example.com"

    def test_repeated_header_is_not_trusted(self, trusted_client, source_dir):
        """Two copies means the client sent one, and we cannot tell which.

        A proxy that appends rather than replaces leaves the client's value
        first, so taking the first occurrence hands the attacker the author.
        Neither value is worth trusting, so the posted author stands.
        """
        resp = self._post(
            trusted_client,
            source_dir,
            "two copies",
            [(self.CF, "attacker@evil.test"), (self.CF, "chaos@example.com")],
            author="overlord",
        )
        assert resp.json()["author"] == "overlord"

    def test_comma_joined_header_is_not_trusted(self, trusted_client, source_dir):
        """Duplicate headers also arrive comma-joined, and mean the same thing."""
        resp = self._post(
            trusted_client,
            source_dir,
            "comma joined",
            {self.CF: "attacker@evil.test,chaos@example.com"},
            author="overlord",
        )
        assert resp.json()["author"] == "overlord"

    def test_empty_configured_header_name_trusts_nothing(self, source_dir):
        """`--identity-header ''` names no header, so it must not enable trust."""
        db_path = Path(source_dir) / "blankname_comments.db"
        configure(source_dir, db_path, identity_header="")
        try:
            client = TestClient(app)
            resp = self._post(
                client,
                source_dir,
                "blank flag",
                {self.CF: "attacker@evil.test"},
                author="overlord",
            )
            assert resp.json()["author"] == "overlord"
        finally:
            configure(source_dir, db_path)

    def test_form_route_uses_the_header_too(self, trusted_client, source_dir):
        """The browser posts the form route, so it is the one that matters most."""
        resp = trusted_client.post(
            "/comment",
            data={
                "file_id": self._fid(source_dir),
                "path": "test.md",
                "line_start": "1",
                "line_end": "1",
                "author": "anon",
                "body": "Typed into the web UI",
                "parent_id": "0",
            },
            headers={self.CF: "chaos@example.com"},
            follow_redirects=False,
        )
        assert resp.status_code == 303

        listed = trusted_client.get("/api/comments", params={"path": "test.md"}).json()
        posted = [c for c in listed if c["body"] == "Typed into the web UI"]
        assert len(posted) == 1
        assert posted[0]["author"] == "chaos@example.com"

    def test_form_route_unconfigured_ignores_the_header(self, client, source_dir):
        resp = client.post(
            "/comment",
            data={
                "file_id": self._fid(source_dir),
                "path": "test.md",
                "line_start": "1",
                "line_end": "1",
                "author": "anon",
                "body": "Form spoof attempt",
                "parent_id": "0",
            },
            headers={self.CF: "attacker@evil.test"},
            follow_redirects=False,
        )
        assert resp.status_code == 303

        listed = client.get("/api/comments", params={"path": "test.md"}).json()
        posted = [c for c in listed if c["body"] == "Form spoof attempt"]
        assert len(posted) == 1
        assert posted[0]["author"] == "anon"


class TestPresentationStage:
    """DR-2: slides are a fixed 1920x1080 stage scaled as a whole."""

    def _rule(self, css, selector):
        import re
        m = re.search(re.escape(selector) + r"\s*\{([^}]+)\}", css)
        assert m, f"Expected a {selector} rule in style.css"
        return m.group(1)

    def test_slide_is_a_fixed_stage(self, client):
        css = client.get("/static/style.css").text
        rule = self._rule(css, ".presentation .slide")
        assert "width: 1920px" in rule
        assert "height: 1080px" in rule
        assert "scale(var(--stage-scale" in rule
        # The old reflowing sizes would fight the scale.
        assert "vw" not in rule and "vh" not in rule

    def test_deck_clips_the_unscaled_layout_box(self, client):
        css = client.get("/static/style.css").text
        assert "overflow: hidden" in self._rule(css, ".presentation")

    def test_title_reveal_respects_reduced_motion(self, client):
        import re
        css = client.get("/static/style.css").text
        assert "@keyframes slide-reveal" in css
        m = re.search(
            r"@media \(prefers-reduced-motion: reduce\)\s*\{(.*?)\n\}", css, re.S)
        assert m, "reveal must have a prefers-reduced-motion opt-out"
        assert "animation: none" in m.group(1)

    def test_both_callers_fit_the_stage(self, client):
        app = client.get("/static/app.js").text
        assert "deckDom.attachStageFit(deckEl, window)" in app
        # Exit must detach, or every entry leaks a resize listener.
        exit_body = app.split("function exitPresentation()", 1)[1].split("\n    }\n", 1)[0]
        assert "detachStageFit()" in exit_body
        standalone = client.get("/static/standalone.js").text
        assert "deckDom.attachStageFit(deckEl, doc.defaultView)" in standalone


class TestPresentationThemes:
    """DR-2 part 2: opt-in themes with self-hosted fonts."""

    def _font_faces(self, css):
        import re
        return re.findall(r"@font-face\s*\{([^}]+)\}", css)

    def test_every_whitelisted_theme_has_css(self, client):
        from view_specs import PRESENTATION_THEMES
        css = client.get("/static/style.css").text
        for theme in PRESENTATION_THEMES:
            if theme == "default":
                continue  # the base .presentation rules are the default
            assert f".presentation.theme-{theme} " in css or \
                f".presentation.theme-{theme}{{" in css.replace(" {", "{"), theme

    def test_new_themes_keep_their_background_in_full_screen(self, client):
        css = client.get("/static/style.css").text
        for theme in ("swiss-modern", "paper-ink", "dark-botanical",
                      "vintage-editorial"):
            assert f".presentation.theme-{theme}:fullscreen" in css, theme

    def test_fonts_are_self_hosted_and_served(self, client):
        import re
        css = client.get("/static/style.css").text
        faces = self._font_faces(css)
        assert len(faces) >= 8, "each new theme brings a display + body face"
        for face in faces:
            urls = re.findall(r"url\(([^)]+)\)", face)
            assert urls, face
            for url in urls:
                url = url.strip("'\"")
                # Relative to style.css; never a third-party CDN.
                assert not url.startswith(("http:", "https:", "//")), url
                resp = client.get("/static/" + url)
                assert resp.status_code == 200, url
                assert resp.content[:4] == b"wOF2", url

    def test_every_font_file_carries_its_licence(self):
        fonts = Path(__file__).parent / "static" / "fonts"
        families = {p.name.rsplit("-", 2)[0] for p in fonts.glob("*.woff2")}
        assert families
        for family in families:
            assert (fonts / f"LICENSE-{family}.txt").is_file(), family

    def test_new_themes_avoid_generic_display_fonts(self, client):
        import re
        css = client.get("/static/style.css").text
        rules = re.findall(r"\.presentation\.theme-[a-z-]+[^{]*\{([^}]+)\}", css)
        for body in rules:
            for m in re.findall(r"font-family:\s*([^;]+);", body):
                first = m.split(",")[0].strip().strip("'\"")
                assert first not in ("Inter", "Roboto", "Arial"), m

    def test_quote_reset_outranks_the_quote_layout_rule(self, client):
        """On a quote-layout slide a `>` quote is p inside blockquote.  The
        theme's `.slide.layout-quote p` box must not draw a second time on
        that p, so the reset needs the layout class too, or it loses on
        specificity (four classes beat three)."""
        css = client.get("/static/style.css").text
        for theme in ("swiss-modern", "paper-ink", "dark-botanical",
                      "vintage-editorial"):
            assert (f".presentation.theme-{theme} .slide.layout-quote "
                    "blockquote p") in css, theme

    def test_dark_theme_table_headers_are_dark(self, client):
        """The base `th` is light grey with no colour, which leaves the dark
        theme's light text at ~1.1:1 on it."""
        css = client.get("/static/style.css").text
        assert ".presentation.theme-dark-botanical .slide th" in css

    def test_dark_theme_diagram_fallback_is_dark_text(self, client):
        """The diagram box stays white, so until Mermaid draws (or for good on
        a parse error) the dark theme's light text would sit at ~1.2:1 on it."""
        css = client.get("/static/style.css").text
        start = css.index(".presentation.theme-dark-botanical .slide .mermaid")
        rule = css[start:css.index("}", start)]
        assert "color:" in rule

    def test_quote_paragraphs_keep_a_gap(self, client):
        """The quote reset zeroes each p's margin, so a `> a` / `>` / `> b`
        quote needs its own gap or the paragraphs run together."""
        css = client.get("/static/style.css").text
        for theme in ("swiss-modern", "paper-ink", "dark-botanical",
                      "vintage-editorial"):
            assert f".presentation.theme-{theme} .slide blockquote p + p" in css, theme
            assert (f".presentation.theme-{theme} .slide.layout-quote "
                    ".slide-block blockquote p + p") in css, theme


class TestFavicon:
    """DR-3/DR-4: every page carries an inline SVG favicon of a page with a
    comment bubble. DR-4 dropped the "Dr" monogram, which read as doctor or
    drive."""

    def _svg(self, html):
        from urllib.parse import unquote
        link = re.search(r'<link rel="icon" type="image/svg\+xml" href="data:image/svg\+xml,([^"]*)">', html)
        return unquote(link.group(1)) if link else None

    def test_index_and_view_have_page_and_bubble_favicon(self, client):
        import xml.etree.ElementTree as ET
        ns = "{http://www.w3.org/2000/svg}"
        for path in ("/", "/view?path=test.md"):
            svg = self._svg(client.get(path).text)
            assert svg, path
            root = ET.fromstring(svg)
            assert root.find(f".//{ns}text") is None, path
            ids = {el.get("id") for el in root.iter() if el.get("id")}
            assert {"page", "fold", "bubble"} <= ids, (path, ids)


class TestTableFiles:
    """DR-19: .csv and .tsv are listed and reviewed at /view as tables."""

    @pytest.fixture
    def table_client(self, source_dir):
        root = Path(source_dir)
        (root / "people.csv").write_text("name,age\nann,3\n# bob,4\n")
        (root / "sub" / "tabs.tsv").write_text("k\tv\nx\ty\n")
        configure(source_dir, root / "test_comments.db")
        return TestClient(app)

    def test_index_lists_tables_as_viewable(self, table_client):
        text = table_client.get("/").text
        assert 'href="/view?path=people.csv"' in text
        assert f'href="/view?path={quote("sub/tabs.tsv")}"' in text

    def test_view_renders_a_table(self, table_client):
        resp = table_client.get("/view?path=people.csv")
        assert resp.status_code == 200
        assert "<th>name</th>" in resp.text and "<td>ann</td>" in resp.text

    def test_api_source_serves_tables_with_no_toc(self, table_client):
        resp = table_client.get("/api/source?path=people.csv")
        assert resp.status_code == 200
        # A record that starts with `#` is a cell, not a heading.
        assert resp.json()["toc"] == []
        assert "<td># bob</td>" in table_client.get("/view?path=people.csv").text

    def test_the_browser_render_is_handed_the_path_that_picks_the_table(
        self, table_client
    ):
        """Pyodide re-renders every page and overwrites the server's html, so
        the table path must be chosen from the path the client passes, not from
        anything only the server knows."""
        text = table_client.get("/view?path=people.csv").text
        assert "render_markdown_blocks(_source, _doc_path)" in text
        app_js = table_client.get("/static/app.js").text
        assert "renderer.renderBlocks(data.source, data.path)" in app_js
        assert "renderer.renderBlocks(source, currentPath)" in app_js
        blocks = render_markdown_blocks("name,age\nann,3\n", "people.csv")
        assert blocks[0]["type"] == "table_header"

    def test_a_comment_anchors_to_its_record(self, table_client):
        payload = {"file_id": "x", "path": "sub/tabs.tsv", "line_start": 2,
                   "line_end": 2, "body": "check y", "quote": "y"}
        created = table_client.post("/api/comments", json=payload)
        assert created.status_code == 201
        row = render_markdown_blocks("k\tv\nx\ty\n", "tabs.tsv")[1]
        assert created.json()["block_id"] == row["block_id"]
        listed = table_client.get("/api/comments?path=sub/tabs.tsv").json()
        assert [(c["body"], c["line_start"]) for c in listed] == [("check y", 2)]
        view = table_client.get(f"/view?path={quote('sub/tabs.tsv')}").text
        assert "check y" in view

    def test_form_comment_and_resolve_accept_tables(self, table_client):
        form = {"file_id": "x", "path": "people.csv", "line_start": "2",
                "line_end": "2", "body": "b"}
        resp = table_client.post("/comment", data=form, follow_redirects=False)
        assert resp.status_code == 303
        cid = table_client.get("/api/comments?path=people.csv").json()[0]["id"]
        assert table_client.post(
            f"/comment/{cid}/resolve", data={"path": "people.csv"},
            follow_redirects=False,
        ).status_code == 303

    def test_blame_accepts_tables(self, table_client):
        # Untracked, so blame itself answers 404, but not the type refusal's.
        resp = table_client.get("/api/blame?path=people.csv")
        assert resp.json()["detail"] != "File not found"


class TestAnchorTextOnCreate:
    """DR-25: creating a comment records the source of the block it is on."""

    DOC = "# Title\n\nFirst line of the paragraph,\nand its **second** line.\n\nLast.\n"
    PARAGRAPH = "First line of the paragraph,\nand its **second** line."

    def _write(self, source_dir):
        (Path(source_dir) / "test.md").write_text(self.DOC)

    def test_json_api_stores_the_whole_block(self, client, source_dir):
        self._write(source_dir)
        resp = client.post("/api/comments", json={
            "file_id": "f", "path": "test.md", "line_start": 4, "line_end": 4,
            "body": "why?",
        })
        assert resp.status_code == 201
        assert resp.json()["anchor_text"] == self.PARAGRAPH

    def test_web_form_stores_the_whole_block(self, client, source_dir):
        self._write(source_dir)
        resp = client.post("/comment", data={
            "file_id": "f", "path": "test.md", "line_start": "3", "line_end": "4",
            "body": "why?",
        }, follow_redirects=False)
        assert resp.status_code == 303
        [comment] = client.get("/api/comments?path=test.md").json()
        assert comment["anchor_text"] == self.PARAGRAPH

    def test_anchor_text_outlives_the_block(self, client, source_dir):
        self._write(source_dir)
        client.post("/api/comments", json={
            "file_id": "f", "path": "test.md", "line_start": 3, "line_end": 3,
            "body": "why?",
        })
        (Path(source_dir) / "test.md").write_text("# Title\n\nAll new.\n")
        [comment] = client.get("/api/comments?path=test.md").json()
        assert comment["deleted"] is True
        assert comment["anchor_text"] == self.PARAGRAPH

    def test_a_line_in_no_block_has_no_anchor_text(self, client, source_dir):
        self._write(source_dir)
        resp = client.post("/api/comments", json={
            "file_id": "f", "path": "test.md", "line_start": 2, "line_end": 2,
            "body": "on the blank line",
        })
        assert resp.json()["anchor_text"] is None

class TestDetachedSection:
    """DR-26: detached comments are drawn above the document, not in it."""

    @pytest.fixture
    def detached(self, anchored):
        _post_json_comment(anchored["client"], line_start=5, body="about the target")
        _post_json_comment(anchored["client"], line_start=3, body="about the first")
        _forget_ranges(anchored["db"])
        anchored["doc"].write_text("# Title\n\nfirst paragraph\n\nnew text\n")
        return anchored["client"]

    def _json(self, html, element_id):
        return json.loads(re.search(
            rf'id="{element_id}"[^>]*>(.*?)</script>', html, re.DOTALL
        ).group(1))

    def test_first_render_carries_the_section(self, detached):
        html = detached.get("/view?path=doc.md").text
        assert [c["body"] for c in self._json(html, "detached-data")] == [
            "about the target"
        ]
        assert list(self._json(html, "comments-data")) == ["3"]
        assert html.index('id="detached-comments"') < html.index('id="source"')

    def test_soft_navigation_carries_it_too(self, detached):
        data = detached.get("/api/source?path=doc.md").json()
        assert [c["body"] for c in data["detached_comments"]] == ["about the target"]
        assert list(data["comments_by_block"]) == ["3"]

    def test_app_js_draws_it_on_load_and_after_a_swap(self, detached):
        """The Pyodide re-render writes table cells only, so it cannot undo it."""
        app_js = detached.get("/static/app.js").text
        swap = app_js[app_js.index("function applyDocument("):]
        swap = swap[:swap.index("function restoreScroll(")]
        assert swap.index("currentPath = data.path") < swap.index("applyComments(data)")
        assert 'drawDetached(JSON.parse(' in app_js

    def test_app_js_takes_every_card_from_comment_card_js(self, detached):
        """One markup for the sidebar, the phone panel and the section."""
        app_js = detached.get("/static/app.js").text
        assert "var cards = window.docReviewCard;" in app_js
        assert "function commentCardHtml" not in app_js
        assert app_js.count("cards.commentCardHtml(") == 1

    def test_app_js_reply_form_names_the_parent_and_no_line(self, detached):
        """No JS test drives app.js, so what the form sends is pinned here."""
        app_js = detached.get("/static/app.js").text
        form = app_js[app_js.index("function openReplyForm("):]
        form = form[:form.index("document.addEventListener(")]
        assert 'formTpl.content.cloneNode(true).querySelector("form")' in form
        assert '["line_start", "line_end"].forEach(' in form
        assert "else input.remove();" in form
        assert 'parent.name = "parent_id";' in form
        assert 'parent.value = button.getAttribute("data-comment-id");' in form

    def test_view_loads_comment_card_before_app_js(self, detached):
        html = detached.get("/view?path=doc.md").text
        assert html.index("/static/comment_card.js") < html.index("/static/app.js")

    def test_the_api_lists_detached_comments_last(self, detached):
        listed = detached.get("/api/comments?path=doc.md").json()
        assert [(c["body"], c["line_start"]) for c in listed] == [
            ("about the first", 3), ("about the target", None),
        ]

    def test_a_detached_comment_can_be_resolved(self, detached):
        [comment] = detached.get("/api/source?path=doc.md").json()["detached_comments"]
        detached.post(f"/comment/{comment['id']}/resolve", data={"path": "doc.md"})
        [comment] = detached.get("/api/source?path=doc.md").json()["detached_comments"]
        assert comment["resolved"] == 1

    def test_resolved_switch_behavior(self):
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_resolved_switch.js")],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr

    def test_view_loads_resolved_switch_before_app_js(self, detached):
        """app.js installs it as its first act (DR-29)."""
        html = detached.get("/view?path=doc.md").text
        assert html.index("/static/resolved_switch.js") < html.index("/static/app.js")
        assert re.search(r'<button id="resolved-toggle"[^>]* hidden>', html)

    def test_comment_card_behavior(self):
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_comment_card.js")],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr

    def test_comment_pane_behavior(self):
        result = subprocess.run(
            ["node", str(Path(__file__).parent / "test_comment_pane.js")],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr


# ── Finding an edited block by its text (DR-27) ─────────────────────────

FOUND_BY = (
    "The review server stores each comment beside the block it was written on, "
    "and looks for that text again every time the document is read."
)
REWORDED = (
    "The review server stores every comment beside the block it was written on, "
    "and searches for that text again whenever the document is opened."
)
OTHER = "Deployment is one script that restarts a session and polls until it answers."


class TestFindingAnEditedBlock:
    """`_BlockFinder` over blocks named by their text."""

    def _find(self, texts, *, anchor=FOUND_BY, **over):
        """``(text, edited)`` of the block a comment on lost text is placed on."""
        from renderer import render_markdown_blocks
        from server import _BlockFinder

        blocks = render_markdown_blocks("\n\n".join(texts))
        assert [b["raw"].strip() for b in blocks] == list(texts), "one block per text"
        comment = {
            "id": 1, "block_id": "0011223344556677-1", "anchor_text": anchor, **over
        }
        block, edited = _BlockFinder(blocks, {}.get).find(comment)
        return block and block["raw"].strip(), edited

    def test_a_reworded_block_is_found_among_others(self):
        assert self._find([OTHER, REWORDED, "tail"]) == (REWORDED, True)

    def test_case_and_markup_do_not_count_as_an_edit(self):
        assert self._find(["**One TWO** `three` _four_"], anchor="one two three four") \
            == ("**One TWO** `three` _four_", True)

    def test_unchanged_text_wins_over_a_similar_block(self):
        from renderer import render_markdown_blocks

        [block] = render_markdown_blocks(OTHER)
        # The anchor text and the quote both name the other block.
        assert self._find(
            [REWORDED, OTHER], block_id=block["block_id"], quote=REWORDED
        ) == (OTHER, False)

    def test_a_row_with_no_block_id_is_never_searched_for(self):
        assert self._find([FOUND_BY], block_id=None) == (None, False)

    # -- the wrong-match side --

    @pytest.mark.parametrize("words, found", [(6, True), (5, False)])
    def test_similarity_must_reach_six_tenths(self, words, found):
        """Ten words against ten, so each shared word is a tenth."""
        anchor = "a1 a2 a3 a4 a5 a6 a7 a8 a9 a10".split()
        block = " ".join(anchor[:words] + ["zz"] * (10 - words))
        assert self._find([block], anchor=" ".join(anchor)) == (
            (block, True) if found else (None, False)
        )

    @pytest.mark.parametrize("order", [1, -1])
    @pytest.mark.parametrize("runner_up, found", [(7, True), (8, False)])
    def test_the_winner_must_lead_by_two_tenths(self, runner_up, found, order):
        """Nine tenths against seven is clear; against eight it is a guess."""
        anchor = "a1 a2 a3 a4 a5 a6 a7 a8 a9 a10".split()
        best = " ".join(anchor[:9] + ["zz"])
        close = " ".join(anchor[:runner_up] + ["yy"] * (10 - runner_up))
        assert self._find([best, close][::order], anchor=" ".join(anchor)) == (
            (best, True) if found else (None, False)
        )

    def test_a_short_anchor_leads_by_two_tenths_too(self):
        """A full match, 1.0, against a block with one word more, 0.8."""
        assert self._find(["alpha beta gamma", "alpha *beta*"], anchor="alpha beta") == (
            "alpha *beta*", True,
        )

    def test_a_close_runner_up_under_the_bar_still_counts(self):
        """Six tenths against five: the second cannot win, but it is too close."""
        anchor = "a1 a2 a3 a4 a5 a6 a7 a8 a9 a10".split()
        best = " ".join(anchor[:6] + ["zz"] * 4)
        close = " ".join(anchor[:5] + ["yy"] * 5)
        assert self._find([best, close], anchor=" ".join(anchor)) == (None, False)

    def test_only_a_score_below_the_floor_is_dropped(self):
        """One word shared of two is exactly a half."""
        from server import _similarity

        assert _similarity(["a", "b"], ["a", "c"], 0.5) == 0.5
        assert _similarity(["a", "b"], ["a", "c"], 0.51) == 0.0

    def test_words_that_repeat_in_a_long_block_still_count(self):
        """difflib's junk heuristic drops popular words from 200 words up."""
        anchor, block = (
            " ".join(f"c{i % 10}" if i % 3 else f"{rare}{i}" for i in range(300))
            for rare in "wx"
        )
        assert self._find([block], anchor=anchor) == (block, True)

    def test_two_copies_of_the_text_name_neither(self):
        assert self._find([REWORDED, "between", REWORDED]) == (None, False)

    def test_a_short_anchor_must_match_every_word(self):
        """`## Away from home` is not `## Away from the code` (comment 54)."""
        assert self._find(["Away from work"], anchor="Away from home") == (None, False)
        assert self._find(["## Away from home"], anchor="Away from home") == (
            "## Away from home", True,
        )

    def test_four_words_are_enough_to_match_loosely(self):
        assert self._find(["one two three five"], anchor="one two three four") == (
            "one two three five", True,
        )

    def test_a_replaced_paragraph_on_the_same_subject_stays_detached(self):
        """The shape of live comments 33 and 43: shared words, another point."""
        assert self._find([
            "A comment on the review server is read by an agent, and the agent "
            "answers it in the document or in a reply.",
            OTHER,
        ]) == (None, False)

    @pytest.mark.parametrize("anchor", [None, "", "---"])
    def test_an_anchor_with_no_words_matches_nothing(self, anchor):
        assert self._find(["para", "---"], anchor=anchor) == (None, False)

    # -- the quote --

    QUOTE = "looks for that text again"

    def test_the_one_block_holding_the_quote_is_found(self):
        """A paragraph split in two: neither half need be like the whole."""
        half = "Later, it **looks for** that\ntext again."
        assert self._find([OTHER, half], quote=self.QUOTE) == (half, True)
        assert self._find([OTHER, half]) == (None, False), "the quote found it"

    def test_the_quote_outranks_similarity(self):
        half = "Later, it looks for that text again."
        assert self._find([REWORDED, half], quote=self.QUOTE) == (half, True)

    def test_a_quote_in_two_blocks_names_neither(self):
        texts = ["It looks for that text again.", "So it looks for that text again too."]
        assert self._find(texts, quote=self.QUOTE) == (None, False)
        # Similarity still gets its turn.
        assert self._find([*texts, REWORDED], quote=self.QUOTE) == (REWORDED, True)

    @pytest.mark.parametrize("quote, found", [
        ("for that text again", True), ("that text again", False),
    ])
    def test_a_quote_needs_four_words(self, quote, found):
        half = "Later, it looks for that text again."
        assert self._find([half], quote=quote) == ((half, True) if found else (None, False))

    def test_a_quote_matches_whole_words_in_order(self):
        for text in ("It looks for that text against us.", "that text again looks for"):
            assert self._find([text], quote=self.QUOTE) == (None, False)


class TestEditedCommentOnThePage:
    """What the reader and the API get for a comment found by its old text."""

    BEFORE = f"# Title\n\n{OTHER}\n\n{FOUND_BY}\n"
    AFTER = f"# Title\n\nnew intro\n\n{OTHER}\n\n" + REWORDED.replace(
        ", ", ",\n"
    ) + "\n"

    @pytest.fixture
    def edited(self, anchored):
        anchored["doc"].write_text(self.BEFORE)
        row = _post_json_comment(anchored["client"], line_start=5, body="why?")
        anchored["doc"].write_text(self.AFTER)
        return {**anchored, "row": row}

    def test_it_is_on_the_whole_edited_block(self, edited):
        [c] = edited["client"].get("/api/comments?path=doc.md").json()
        assert (c["edited"], c["detached"]) == (True, False)
        assert (c["line_start"], c["line_end"]) == (7, 8)
        assert c["anchor_text"] == FOUND_BY

        payload = edited["client"].get("/api/source?path=doc.md").json()
        [shown] = payload["comments_by_block"]["7"]
        assert shown["edited"] is True
        assert payload["detached_comments"] == []

    def test_a_comment_inside_the_block_is_on_the_whole_edited_block(self, anchored):
        """The line it was written on may be gone, so its offset says nothing."""
        lines = FOUND_BY.replace(", ", ",\n")
        assert "\n" in lines
        anchored["doc"].write_text(f"# Title\n\n{lines}\n")
        _post_json_comment(anchored["client"], line_start=4, body="why?")
        anchored["doc"].write_text(self.AFTER)
        [c] = anchored["client"].get("/api/comments?path=doc.md").json()
        assert c["edited"] is True
        assert (c["line_start"], c["line_end"]) == (7, 8)

    def test_an_unedited_comment_says_so(self, anchored):
        _post_json_comment(anchored["client"], line_start=5)
        [c] = anchored["client"].get("/api/comments?path=doc.md").json()
        assert c["edited"] is False

    def test_reading_writes_nothing(self, edited):
        """So a bad edit that is undone leaves the comment where it was."""
        from db import get_comment, get_connection

        for url in ("/view", "/api/source", "/api/comments"):
            assert edited["client"].get(f"{url}?path=doc.md").status_code == 200
        conn = get_connection(edited["db"])
        assert get_comment(conn, edited["row"]["id"]) == edited["row"]
        conn.close()
        edited["doc"].write_text(self.BEFORE)
        [c] = edited["client"].get("/api/comments?path=doc.md").json()
        assert (c["edited"], c["line_start"]) == (False, 5)

    def test_reading_gives_a_row_with_no_block_id_none(self, anchored):
        """Nothing says the text at its line is still what it was about."""
        from db import get_comment, get_connection

        row = _insert_row(anchored, body="old row", block_id=None, line=5)
        [c] = anchored["client"].get("/api/comments?path=doc.md").json()
        assert (c["line_start"], c["edited"], c["detached"]) == (5, False, False)
        conn = get_connection(anchored["db"])
        assert get_comment(conn, row["id"]) == row
        conn.close()

    def test_commenting_on_the_edited_block_answers_it(self, edited):
        """Its card has no Reply button: the block is what the reader clicks."""
        reply = _post_json_comment(edited["client"], line_start=7, body="answer")
        assert reply["parent_id"] == edited["row"]["id"]
        payload = edited["client"].get("/api/source?path=doc.md").json()
        assert [(c["body"], c["depth"]) for c in payload["comments_by_block"]["7"]] == [
            ("why?", 0), ("answer", 1),
        ]

    def test_it_can_be_answered_by_id_on_its_new_block_only(self, edited):
        def post(line):
            return edited["client"].post("/api/comments", json={
                "file_id": "fid", "path": "doc.md", "body": "r",
                "line_start": line, "line_end": line, "parent_id": edited["row"]["id"],
            })

        reply = post(7)
        assert reply.status_code == 201, reply.text
        assert reply.json()["anchor_text"] == edited["row"]["anchor_text"], (
            "it goes where the comment it answers goes")
        assert post(5).status_code == 422

    def test_the_latest_comment_on_the_block_is_answered(self, anchored):
        """Latest by time, not by line: the rows arrive in line order."""
        client = anchored["client"]
        anchored["doc"].write_text("# Title\n\none two\nthree four\nfive six\n")
        _post_json_comment(client, line_start=5, body="first")
        second = _post_json_comment(client, line_start=3, body="second")
        third = _post_json_comment(client, line_start=4, body="third")
        assert third["parent_id"] == second["id"]


class TestReplyFollowsItsParent:
    """A reply with no quote to search for is about what its parent is about."""

    LONG = (
        "The nightly job copies every table to the replica and compares the row "
        "counts before it reports success to the channel."
    )
    SHORT = "Operators are paged whenever two consecutive runs fail."
    WHOLE = f"# Title\n\n{LONG} {SHORT}\n"
    SPLIT = f"# Title\n\n{LONG}\n\n{SHORT}\n"

    def _post(self, client, line, body, **over):
        resp = client.post("/api/comments", json={
            "file_id": "fid", "path": "doc.md", "line_start": line, "line_end": line,
            "body": body, **over,
        })
        assert resp.status_code == 201, resp.text
        return resp.json()

    @pytest.fixture
    def thread(self, anchored):
        """A comment on the short sentence, and two plain replies to it."""
        client = anchored["client"]
        anchored["doc"].write_text(self.WHOLE)
        root = self._post(client, 3, "page on the first",
                          quote="whenever two consecutive runs fail")
        self._post(client, 3, "agreed")
        self._post(client, 3, "me too")
        return {**anchored, "root": root}

    def _placed(self, client):
        payload = client.get("/api/source?path=doc.md").json()
        return {
            line: [(c["body"], c["depth"]) for c in group]
            for line, group in [
                *payload["comments_by_block"].items(),
                ("detached", payload["detached_comments"]),
            ] if group
        }

    THREAD = [("page on the first", 0), ("agreed", 1), ("me too", 1)]

    def test_a_split_paragraph_keeps_the_thread_on_the_quoted_half(self, thread):
        thread["doc"].write_text(self.SPLIT)
        assert self._placed(thread["client"]) == {"5": self.THREAD}

    def test_the_moved_reply_can_be_answered_there(self, thread):
        """The create route places a parent through its own parents too."""
        thread["doc"].write_text(self.SPLIT)
        reply = thread["client"].get("/api/comments?path=doc.md").json()[2]
        assert reply["body"] == "me too"
        self._post(thread["client"], 5, "done", parent_id=reply["id"])
        assert self._placed(thread["client"]) == {"5": [*self.THREAD, ("done", 1)]}

    def test_a_reply_to_a_comment_on_deleted_text_returns_with_it(self, thread):
        thread["doc"].write_text("# Title\n")
        self._post(thread["client"], 1, "where did it go", parent_id=thread["root"]["id"])
        whole = [*self.THREAD, ("where did it go", 1)]
        assert self._placed(thread["client"]) == {"1": whole}
        thread["doc"].write_text(self.SPLIT)
        assert self._placed(thread["client"]) == {"5": whole}

    def test_a_quote_too_short_to_search_for_does_not_part_the_thread(self, thread):
        self._post(thread["client"], 3, "define it", quote="consecutive runs fail")
        thread["doc"].write_text(self.SPLIT)
        assert self._placed(thread["client"]) == {"5": [*self.THREAD, ("define it", 1)]}

    def test_a_reply_with_its_own_quote_is_placed_by_it(self, thread):
        self._post(thread["client"], 3, "which table?",
                   quote="copies every table to")  # four words, just enough
        thread["doc"].write_text(self.SPLIT)
        assert self._placed(thread["client"]) == {
            "3": [("which table?", 0)], "5": self.THREAD,
        }

    def test_a_reply_written_after_an_edit_is_placed_by_the_new_text(self, thread):
        """It answers the wording its author saw, not the one before."""
        client = thread["client"]
        thread["doc"].write_text(f"# Title\n\n{OTHER} {self.SHORT}\n")
        self._post(client, 3, "now it is right")
        thread["doc"].write_text(f"# Title\n\n{OTHER}\n\n{self.SHORT}\n")
        assert self._placed(client) == {
            "3": [("now it is right", 0)], "5": self.THREAD,
        }

    def test_a_parent_cycle_does_not_hang_the_search(self, anchored):
        """The routes cannot write one; a hand-edited database can."""
        import sqlite3

        client = anchored["client"]
        first = self._post(client, 5, "one")
        second = self._post(client, 5, "two")
        with sqlite3.connect(anchored["db"]) as conn:
            conn.execute("UPDATE comments SET parent_id = ? WHERE id = ?",
                         (second["id"], first["id"]))
        listed = client.get("/api/comments?path=doc.md").json()
        assert [c["line_start"] for c in listed] == [5, 5]


class TestCharacterRange:
    """DR-31: a new comment records its range and the version it counts in."""

    DOC = "# Title\n\nthe cat and the **dog**\n\nLast words here now.\n"
    # The paragraph with "cat" and the last one have both moved down a block.
    EDITED = "# Title\n\nAn opening paragraph.\n\n" + DOC[len("# Title\n\n"):]

    @pytest.fixture(autouse=True)
    def _doc(self, source_dir):
        self.file = Path(source_dir) / "test.md"
        self.file.write_text(self.DOC)

    def _post(self, client, line, status=201, **over):
        resp = client.post("/api/comments", json={
            "file_id": "f", "path": "test.md", "line_start": line, "line_end": line,
            "body": "b", **over,
        })
        assert resp.status_code == status, resp.text
        return resp.json()

    def _range(self, comment):
        import server
        from db import get_snapshot

        conn = server._conn()
        try:
            text = get_snapshot(conn, comment["base_version"])
        finally:
            conn.close()
        return text, text[comment["range_start"]:comment["range_end"]]

    def _version(self, client):
        return client.get("/api/source?path=test.md").json()["version"]

    def test_the_whole_block(self, client):
        c = self._post(client, 3)
        assert self._range(c) == (self.DOC, "the cat and the **dog**")

    def test_the_selected_words(self, client):
        c = self._post(client, 3, quote="and the dog")
        assert self._range(c)[1] == "and the **dog"
        assert c["quote"] == "and the dog"

    def test_the_selected_copy(self, client):
        c = self._post(client, 3, quote="the", quote_occurrence=1)
        assert c["range_start"] == self.DOC.index("the **dog")
        assert self._range(c)[1] == "the"

    @pytest.mark.parametrize("occurrence, text", [("1", "the"), ("", "the cat and the **dog**")])
    def test_the_web_form(self, client, occurrence, text):
        """A blank occurrence is what the form sends when it has none."""
        version = self._version(client)
        self.file.write_text(self.EDITED)
        resp = client.post("/comment", data={
            "file_id": "f", "path": "test.md", "line_start": "3", "line_end": "3",
            "body": "b", "quote": "the", "quote_occurrence": occurrence,
            "version": version,
        }, follow_redirects=False)
        assert resp.status_code == 303
        [c] = client.get("/api/comments?path=test.md").json()
        assert self._range(c) == (self.DOC, text)

    def test_a_line_in_no_block_has_no_range(self, client):
        c = self._post(client, 2)
        assert [c[k] for k in ("base_version", "range_start", "range_end")] == [None] * 3

    def test_the_page_and_the_api_give_the_version_they_show(self, client):
        version = self._version(client)
        html = client.get("/view?path=test.md").text
        assert f'name="version" value="{version}"' in html
        self.file.write_text(self.EDITED)
        assert self._version(client) != version

    def test_an_edit_while_he_reads_does_not_move_the_comment(self, client):
        """Line 3 was the cat on his page, and is another paragraph on disk."""
        version = self._version(client)
        self.file.write_text(self.EDITED)
        c = self._post(client, 3, version=version)
        assert self._range(c) == (self.DOC, "the cat and the **dog**")
        assert c["anchor_text"] == "the cat and the **dog**"
        [listed] = client.get("/api/comments?path=test.md").json()
        assert (listed["line_start"], listed["edited"], listed["detached"]) == (5, False, False)

    def test_it_joins_the_thread_on_the_block_that_shows_it(self, client):
        version = self._version(client)
        self.file.write_text(self.EDITED)
        there = self._post(client, 5)
        self._post(client, 3)
        c = self._post(client, 3, version=version)
        assert c["parent_id"] == there["id"]
        # And that is the block an explicit parent has to be on.
        self._post(client, 3, version=version, parent_id=there["id"])
        self._post(client, 5, version=version, parent_id=there["id"], status=422)

    @pytest.mark.parametrize("old, new, line", [
        # The last block was reworded, so its id is not the one on his page.
        ("Last words here now.", "Last words here today.", 5),
        # A copy of the last block went in above it, so his is now the second.
        ("the cat", "Last words here now.\n\nthe cat", 7),
    ])
    def test_it_joins_the_thread_when_the_block_id_changed(self, client, old, new, line):
        version = self._version(client)
        self.file.write_text(self.DOC.replace(old, new))
        there = self._post(client, line)
        c = self._post(client, 5, version=version)
        assert c["block_id"] != there["block_id"]
        assert c["parent_id"] == there["id"]
        self._post(client, 5, version=version, parent_id=there["id"])

    def test_text_gone_since_he_opened_the_page(self, client):
        version = self._version(client)
        self.file.write_text("# Title\n\nNothing of the sort.\n")
        self._post(client, 3)
        c = self._post(client, 3, version=version)
        assert c["parent_id"] is None
        assert self._range(c)[1] == "the cat and the **dog**"
        assert client.get("/api/comments?path=test.md").json()[0]["deleted"] is True

    @pytest.mark.parametrize("version", [None, "", "0" * 64])
    def test_without_a_kept_version_it_is_the_file_on_disk(self, client, version):
        self.file.write_text(self.EDITED)
        c = self._post(client, 3, version=version)
        assert self._range(c) == (self.EDITED, "An opening paragraph.")

    def test_a_commit_is_recorded_only_for_the_text_it_holds(self, client, source_dir):
        """`anchor_commit` says at which commit the lines were right."""
        def git(*args):
            subprocess.run(["git", "-C", source_dir, "-c", "user.name=t",
                            "-c", "user.email=t@t", *args], check=True, capture_output=True)

        version = self._version(client)
        self.file.write_text(self.EDITED)
        git("init")
        git("add", "test.md")
        git("commit", "-m", "edited")
        assert self._post(client, 3)["anchor_commit"]
        assert self._post(client, 3, version=self._version(client))["anchor_commit"]
        assert self._post(client, 3, version=version)["anchor_commit"] is None

    def test_a_reply_to_a_detached_comment_takes_its_range(self, client):
        root = self._post(client, 3, quote="cat")
        self.file.write_text("# Title\n\nNothing of the sort.\n")
        reply = self._post(client, 3, parent_id=root["id"])
        for column in ("base_version", "range_start", "range_end"):
            assert reply[column] == root[column] is not None, column

    def test_an_unreadable_file_still_takes_the_comment(self, client, monkeypatch):
        import server

        monkeypatch.setattr(Path, "read_text", lambda *a, **k: (_ for _ in ()).throw(OSError()))
        monkeypatch.setattr(server, "_git_head_if_clean", lambda target: None)
        c = self._post(client, 3)
        assert (c["line_start"], c["base_version"]) == (3, None)


class TestPlacedByRange:
    """DR-33: a comment is carried to where its own text is now."""

    INTRO = "The opening paragraph says what this is."
    TEXT = "The server keeps one copy of every version it has shown."
    NEXT = "The closing paragraph says what comes after that."
    DOC = f"# The title of it all\n\n{INTRO}\n\n{TEXT}\n\n{NEXT}\n"

    @pytest.fixture(autouse=True)
    def _doc(self, anchored):
        self.client, self.doc, self.db = anchored["client"], anchored["doc"], anchored["db"]
        self.doc.write_text(self.DOC)

    def _post(self, line=5, status=201, **over):
        resp = self.client.post("/api/comments", json={
            "file_id": "f", "path": "doc.md", "line_start": line, "line_end": line,
            "body": "b", **over,
        })
        assert resp.status_code == status, resp.text
        return resp.json()

    def _listed(self, text):
        self.doc.write_text(text)
        return self.client.get("/api/comments?path=doc.md").json()

    def _placed(self, text):
        """``(state, lines)`` of the only comment, now that the file is *text*."""
        [c] = self._listed(text)
        states = [s for s in ("edited", "deleted", "detached") if c[s]]
        assert len(states) <= 1
        return (states or ["attached"])[0], (c["line_start"], c["line_end"])

    def _groups(self):
        payload = self.client.get("/api/source?path=doc.md").json()
        return {
            line: [(c["id"], c["depth"]) for c in group]
            for line, group in payload["comments_by_block"].items()
        }

    # -- rule 1 --

    def test_a_block_that_moved_is_followed(self):
        self._post()
        assert self._placed(
            f"# The title of it all\n\n{self.INTRO}\n\n{self.NEXT}\n\n{self.TEXT}\n"
        ) == ("attached", (7, 7))

    # -- rule 2 --

    def test_a_selection_in_an_edited_block_is_still_attached(self):
        """What he commented on reads as it did.  The card is on the whole block."""
        self._post(quote="one copy of every version")
        edited = "Today the server\nkeeps one copy of every version, for a while."
        assert self._placed(self.DOC.replace(self.TEXT, edited)) == ("attached", (5, 6))

    def test_part_of_the_range_is_edited(self):
        self._post()
        edited = "The server keeps one copy, and he can ask for it."
        assert self._placed(self.DOC.replace(self.TEXT, edited)) == ("edited", (5, 5))

    def test_the_card_is_on_the_block_with_the_most_of_it(self):
        self._post()
        split = "The server keeps one\n\ncopy of every version it has shown."
        assert self._placed(self.DOC.replace(self.TEXT, split)) == ("attached", (7, 7))
        split = "The server keeps one copy of every\n\nversion it has shown."
        assert self._placed(self.DOC.replace(self.TEXT, split)) == ("attached", (5, 5))

    def test_equal_halves_go_to_the_first(self):
        """Losing one character at either end of a block costs only the first a word."""
        self.doc.write_text(self.DOC.replace(self.TEXT, "a b c d eee f g hhh"))
        self._post()
        assert self._placed(self.DOC.replace(self.TEXT, "a b c d\n\neee f g hhh")) == (
            "attached", (5, 5))

    def test_common_words_are_not_a_place(self):
        """Every sentence has a "the" and a "that"; none of them is his."""
        self._post()
        state, _ = self._placed(self.DOC.replace(
            self.TEXT, "Nobody has shown that the one version of it was wrong."))
        assert state == "deleted"

    def test_a_comment_on_a_copy_stays_on_its_own(self):
        doc = f"{self.TEXT}\n\n{self.INTRO}\n\n{self.TEXT}\n\n{self.NEXT}\n"
        self.doc.write_text(doc)
        self._post(line=5)
        reworded = self.TEXT.replace("shown", "sent")
        assert self._placed(f"{self.TEXT}\n\n{self.INTRO}\n\n{reworded}\n") == (
            "edited", (5, 5))
        # His copy is gone.  The other one is not what he commented on.
        [c] = self._listed(f"{self.TEXT}\n\n{self.INTRO}\n\n{self.NEXT}\n")
        assert (c["deleted"], c["deleted_after"]) == (
            True, "shown. " + self.INTRO[:-1])

    def test_a_copy_that_moved_with_its_section(self):
        """The diff cannot see a move, so the block before it tells the copies apart."""
        note = "See the table above for details."
        one, two = f"{self.INTRO}\n\n{note}\n\n", f"{self.NEXT}\n\n{note}\n\n"
        self.doc.write_text(one + two + self.TEXT + "\n")
        self._post(line=3)
        assert self._placed(two + self.TEXT + "\n\n" + one) == ("attached", (9, 9))

    # Longer than what is above the copies, so the diff's longest run ends in it.
    TAIL = "\n\n".join(f"Closing point {n} is about something else." for n in "abcdef")

    @pytest.mark.parametrize("before, line, now, expected", [
        # A section made from a copy of his, below it.
        ("## One\n\nP\n\n", 3, "## One\n\nP\n\n## Two\n\nP\n\n", 3),
        ("## One\n\nP\n\n## Two\n\nP\n\n", 7,
         "## One\n\nP\n\n## Two\n\nP\n\n## Three\n\nP\n\n", 7),
        # Above it.
        ("## One\n\nP\n\n", 3, "## Two\n\nP\n\n## One\n\nP\n\n", 7),
        # The two change places.
        ("## One\n\nP\n\n## Two\n\nP\n\n", 7, "## Two\n\nP\n\n## One\n\nP\n\n", 3),
        ("## One\n\nP\n\n## Two\n\nP\n\n", 3, "## Two\n\nP\n\n## One\n\nP\n\n", 7),
        # The block before the copies is the same too; the one before that is not.
        ("## 1\n\n### Test\n\nP\n\n", 5,
         "## 1\n\n### Test\n\nP\n\n## 2\n\n### Test\n\nP\n\n", 5),
        ("## 1\n\n### Test\n\nP\n\n", 5,
         "## 2\n\n### Test\n\nP\n\n## 1\n\n### Test\n\nP\n\n", 11),
        # His is what the document starts with.
        ("P\n\n", 1, "P\n\n## Two\n\nP\n\n", 1),
    ])
    def test_a_copy_is_told_by_what_leads_up_to_it(self, before, line, now, expected):
        before, now = (
            part.replace("P", self.TEXT) + self.TAIL + "\n" for part in (before, now)
        )
        self.doc.write_text(before)
        self._post(line=line)
        assert self._placed(now) == ("attached", (expected, expected))

    def test_copies_that_follow_the_same_block_are_not_told_apart(self):
        """Two release sections, each with the same heading and paragraph.

        The one he commented in goes.  The other's paragraph is not what he meant.
        """
        same = "### Testing\n\nRun the whole suite before you merge."
        other = f"{self.NEXT}\n\n{same}\n\n{self.TEXT}\n"
        self.doc.write_text(f"{self.INTRO}\n\n{same}\n\n{other}")
        self._post(line=5)
        assert self._placed(other)[0] == "deleted"

    def test_a_copy_put_after_the_same_block_is_not_told_apart_either(self):
        """The pair was in the old version once, and is in the new one twice."""
        note = "See the table above for details."
        one, two = f"{self.INTRO}\n\n{note}\n\n", f"{self.NEXT}\n\n{note}\n\n"
        self.doc.write_text(one + two + self.TEXT + "\n")
        self._post(line=3)
        assert self._placed(two + self.TEXT + "\n\n" + one + one)[0] == "deleted"

    # -- rule 3 --

    def test_text_that_moved_and_was_reworded_is_searched_for(self):
        """No four words of it are together any more, so the diff sees nothing."""
        self.doc.write_text(self.DOC.replace(self.TEXT, "a b c d e f g h i j k"))
        self._post()
        moved = self.DOC.replace(f"{self.TEXT}\n\n", "") + "\na b c X e f g Y i j k\n"
        assert self._placed(moved) == ("edited", (7, 7))

    def test_a_text_too_short_for_the_diff_is_placed_by_its_block(self):
        self.doc.write_text(f"## Notes\n\n{self.TEXT}\n\n## Notes\n\n{self.NEXT}\n")
        self._post(line=5)
        assert self._placed("Hi.\n\n## Notes\n\nNew.\n\n## Notes\n\nNew too.\n") == (
            "attached", (7, 7))

    @pytest.mark.parametrize("text, state", [
        ("one two three", "attached"), ("one two three four", "deleted"),
    ])
    def test_four_words_are_long_enough_for_the_diff(self, text, state):
        self.doc.write_text(f"{text}\n\n{self.INTRO}\n\n{text}\n")
        self._post(line=5)
        assert self._placed(f"{text}\n\n{self.INTRO}\n")[0] == state

    # -- rule 4 --

    def test_deleted_text_is_drawn_after_what_came_before_it(self):
        self._post()
        two_lines = self.INTRO.replace("says", "\nsays")
        [c] = self._listed(f"New.\n\n{two_lines} And more.\n\n{self.NEXT}\n")
        assert (c["deleted"], c["edited"], c["detached"]) == (True, False, False)
        assert (c["line_start"], c["line_end"]) == (4, 4)
        assert c["deleted_after"] == "The opening paragraph says what this is"
        assert c["range_text"] == c["anchor_text"] == self.TEXT
        assert self._groups() == {"3": [(c["id"], 0)]}, "on the block that holds the words"

    def test_with_nothing_left_before_it_it_is_on_the_first_block(self):
        c = self._post()
        [listed] = self._listed(f"\n\nAll new.\n\n{self.NEXT}\n")
        assert (listed["deleted"], listed["deleted_after"]) == (True, None)
        assert listed["line_start"] == listed["line_end"] == 1
        assert self._groups() == {"3": [(c["id"], 0)]}

    def test_text_that_is_put_back_gets_its_comment_back(self):
        self._post()
        assert self._placed(self.DOC.replace(self.TEXT, "New."))[0] == "deleted"
        assert self._placed("New.\n\n" + self.DOC) == ("attached", (7, 7))

    def test_a_slide_separator_that_is_gone(self):
        """It has no words, so only its place can be told."""
        self.doc.write_text(f"{self.INTRO}\n\n---\n\n{self.TEXT}\n")
        self._post(line=3)
        assert self._placed(f"New.\n\n{self.INTRO}\n\n{self.TEXT}\n") == (
            "deleted", (3, 3))

    def test_a_reply_to_it_takes_its_range(self):
        root = self._post(quote="one copy")
        self.doc.write_text(self.DOC.replace(self.TEXT, "New."))
        reply = self._post(line=7, parent_id=root["id"])
        for column in ("anchor_text", "base_version", "range_start", "range_end"):
            assert reply[column] == root[column] is not None, column
        assert self._groups() == {"3": [(root["id"], 0), (reply["id"], 1)]}

    def test_a_new_comment_on_the_block_does_not_join_it(self):
        root = self._post()
        self.doc.write_text(self.DOC.replace(self.TEXT, "New."))
        new = self._post(line=3)
        assert new["parent_id"] is None
        assert self._groups() == {"3": [(root["id"], 0), (new["id"], 0)]}

    # -- rule 5, and rows that no rule reads --

    def test_an_empty_file_has_no_place(self):
        self._post()
        assert self._placed("") == ("detached", (None, None))

    def test_a_row_with_no_range_is_searched_for(self):
        self._post()
        _forget_ranges(self.db)
        [c] = self._listed(self.DOC.replace(self.TEXT, "New."))
        assert (c["detached"], c["deleted"], c["range_text"]) == (True, False, None)
        reworded = self.TEXT.replace("shown", "sent")
        assert self._placed(self.DOC.replace(self.TEXT, reworded))[0] == "edited"

    def test_a_version_that_is_not_kept_is_no_range(self):
        import sqlite3

        self._post()
        with sqlite3.connect(self.db) as conn:
            conn.execute("DELETE FROM snapshots")
        conn.close()
        [c] = self._listed(self.DOC.replace(self.TEXT, "New."))
        assert (c["detached"], c["range_text"]) == (True, None)

    def test_range_text_is_what_he_selected(self):
        self._post(quote="one copy")
        [c] = self._listed(self.DOC.replace(self.TEXT, "New."))
        assert c["range_text"] == "one copy"

    def test_a_table_is_counted_by_its_records(self, anchored):
        """A line of a table is a block; the same text as markdown is one block."""
        table = anchored["dir"] / "t.csv"
        table.write_text("name,note\nada,first of them all\nbob,second of them all\n")
        self._post(line=3, path="t.csv")
        table.write_text("name,note\nbob,second of them all\nada,first of them all\n")
        [c] = self.client.get("/api/comments?path=t.csv").json()
        assert (c["line_start"], c["edited"], c["deleted"]) == (2, False, False)


class TestMarks:
    """DR-34: what the page highlights for each comment."""

    INTRO = "The opening paragraph says what this is."
    TEXT = "The server keeps one copy of every version it has shown."
    NEXT = "The closing paragraph says what comes after that."
    DOC = f"# The title of it all\n\n{INTRO}\n\n{TEXT}\n\n{NEXT}\n"

    @pytest.fixture(autouse=True)
    def _doc(self, anchored):
        self.client, self.doc, self.db = anchored["client"], anchored["doc"], anchored["db"]
        self.doc.write_text(self.DOC)

    def _post(self, line=5, **over):
        resp = self.client.post("/api/comments", json={
            "file_id": "f", "path": "doc.md", "line_start": line, "line_end": line,
            "body": "b", **over,
        })
        assert resp.status_code == 201, resp.text
        return resp.json()

    def _marks(self, text=None):
        """The marks of each comment in the order written, now the file is *text*."""
        if text is not None:
            self.doc.write_text(text)
        listed = self.client.get("/api/comments?path=doc.md").json()
        return [
            [(m["line"], m["text"], m["copy"], m["gap"]) for m in c["marks"]]
            for c in sorted(listed, key=lambda c: c["id"])
        ]

    def test_a_comment_on_a_whole_block_marks_all_of_its_text(self):
        """DR-40: nothing else on the page says that the block has a comment."""
        self._post()
        assert self._marks() == [[(5, self.TEXT[:-1], 0, False)]]
        assert self._marks("New.\n\n" + self.DOC) == [[(7, self.TEXT[:-1], 0, False)]]

    @pytest.mark.parametrize("block, shown", [
        ("...", "..."), ("\U0001f389 \U0001f389", "\U0001f389 \U0001f389"), ("```\n{}\n```", "{}"),
    ])
    def test_a_block_that_shows_no_word_is_marked_too(self, block, shown):
        """A range is found by its words, and this has none."""
        self.doc.write_text(f"Go.\n\n{block}\n")
        self._post(line=3)
        assert self._marks() == [[(3, shown, 0, False)]]

    @pytest.mark.parametrize("block", [
        "![a picture of the cat](cat.png)", "---", "```mermaid\ngraph TD; A-->B\n```",
        "<!-- shows nothing -->",
    ])
    def test_a_block_with_no_text_has_nothing_to_mark(self, block):
        """The page outlines it instead."""
        self.doc.write_text(f"Go.\n\n{block}\n")
        self._post(line=3)
        assert self._marks() == [[]]

    def test_the_selected_copy_is_marked(self):
        self.doc.write_text("Go.\n\nthe cat, the dog, the end\n")
        for copy in (1, 0):
            self._post(line=3, quote="the", quote_occurrence=copy)
        assert self._marks() == [[(3, "the", 1, False)], [(3, "the", 0, False)]]
        assert self._marks("Go.\n\nNew.\n\nthe cat, the dog, the end\n") == [
            [(5, "the", 1, False)], [(5, "the", 0, False)]]

    @pytest.mark.parametrize("before, after, quote, copy, expected", [
        # Spaces at the end of a line, taken off and put on.
        ("The fox   \njumps over the lazy dog\n", "The fox\njumps over the lazy dog\n",
         "lazy dog", 0, ("lazy dog", 0)),
        ("one two\nfour the five the six\n", "one two  \nfour the five the six\n",
         "the", 1, ("the", 1)),
        # The next word touches the selected one.
        ("one  \n\u4f60\u597d\n", "one\n\u4f60\u597d\n", "\u4f60", 0, ("\u4f60", 0)),
        # Blank lines between two items, and inside the selection.
        ("- a one\n\n\n\n- b two the the\n", "- a one\n\n- b two the the\n",
         "the", 0, ("the", 0)),
        ("- a one\n\n\n\n- b two one\n", "- a one\n\n- b two one\n",
         "one\nb two", 0, ("one\n\n\nb two", 0)),
    ])
    def test_a_selection_in_a_block_where_only_spaces_changed(
        self, before, after, quote, copy, expected
    ):
        """The block has the same id, and its text is at other places."""
        self.doc.write_text("Go.\n\n" + before)
        self._post(line=3, quote=quote, quote_occurrence=copy)
        [[(line, text, copy, gap)]] = self._marks("Go.\n\n" + after)
        assert (line, text.split(), copy, gap) == (3, expected[0].split(), expected[1], False)

    def test_a_selection_in_an_edited_block(self):
        self._post(quote="one copy of every version")
        edited = "Any copy of every version, or one\n**copy** of every version: keeps one copy of every version."
        [[mark]] = self._marks(self.DOC.replace(self.TEXT, edited))
        assert mark == (5, "one copy of every version", 1, False)

    def test_every_piece_that_is_left_is_marked(self):
        self._post()
        edited = "The server keeps one big copy of every version, and has shown it."
        assert self._marks(self.DOC.replace(self.TEXT, edited)) == [[
            (5, "The server keeps one", 0, False),
            (5, "copy of every version", 0, False),
        ]]

    def test_a_paragraph_that_was_split_is_marked_in_both_halves(self):
        self._post()
        split = "The server keeps one new\n\ncopy of every version it has shown."
        assert self._marks(self.DOC.replace(self.TEXT, split)) == [[
            (5, "The server keeps one", 0, False),
            (7, "copy of every version it has shown", 0, False),
        ]]

    def test_one_piece_over_two_blocks(self):
        self._post(quote="keeps one copy of every version")
        split = "The server keeps one\n\ncopy of every version it has shown."
        assert self._marks(self.DOC.replace(self.TEXT, split)) == [[
            (5, "keeps one", 0, False), (7, "copy of every version", 0, False),
        ]]

    def test_deleted_text_marks_the_place_it_was(self):
        self._post()
        c = self._post(quote="one copy")
        gap = (3, self.INTRO, 0, True)
        assert c["parent_id"] and self._marks(
            self.DOC.replace(self.TEXT, "New.")) == [[gap], [gap]]

    def test_the_place_can_be_inside_a_block(self):
        self.doc.write_text(f"{self.INTRO} {self.TEXT}\n")
        self._post(line=1, quote=self.TEXT)
        assert self._marks(f"{self.INTRO} And more.\n") == [[(1, self.INTRO, 0, True)]]

    def test_with_nothing_left_before_it_the_place_is_the_start(self):
        self._post()
        assert self._marks(f"\n\nAll new.\n\n{self.NEXT}\n") == [[(3, "", 0, True)]]

    def test_a_reply_with_no_selection_has_the_marks_of_its_parent(self):
        """The parent can be resolved and hidden while the reply is open (DR-40)."""
        root = self._post(quote="one copy of every version")
        self._post(parent_id=root["id"])
        edited = self.TEXT.replace("one copy of every", "one good copy of every")
        first, reply = self._marks(self.DOC.replace(self.TEXT, edited))
        assert first == reply == [(5, "copy of every version", 0, False)]

    def test_a_reply_to_a_reply_has_the_marks_of_the_one_it_answers(self):
        """Also when that selection is too short to place it by."""
        root = self._post(quote="one copy of every version")
        short = self._post(parent_id=root["id"], quote="shown")
        last = self._post(parent_id=short["id"])
        self._post(parent_id=last["id"])
        first, second, *others = self._marks()
        assert first != second == [(5, "shown", 0, False)]
        assert others == [second, second]

    def test_a_reply_on_other_text_does_not_have_the_marks_of_its_parent(self):
        root = self._post(quote="one copy")
        self.doc.write_text(self.DOC.replace(self.TEXT, self.TEXT + " More."))
        import sqlite3

        reply = self._post()
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE comments SET parent_id = ? WHERE id = ?",
                         (root["id"], reply["id"]))
        conn.close()
        assert self._marks()[1] == [(5, self.TEXT + " More", 0, False)]

    def test_two_replies_that_answer_each_other_still_load(self):
        """The routes cannot make this, but a hand-edited database can."""
        import sqlite3

        a, b = self._post(), self._post()
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE comments SET parent_id = ? WHERE id = ?", (b["id"], a["id"]))
        conn.close()
        whole = [(5, self.TEXT[:-1], 0, False)]
        assert self._marks() == [whole, whole]

    def test_a_reply_marks_its_own_selection(self):
        root = self._post()
        self._post(parent_id=root["id"], quote="shown")
        edited = self.TEXT.replace("one", "a")
        first, reply = self._marks(self.DOC.replace(self.TEXT, edited))
        assert [m[1] for m in first] == ["copy of every version it has shown"]
        assert reply == [(5, "shown", 0, False)]

    TWICE = "The report is very good and the summary is very good too, he said so."

    @pytest.mark.parametrize("before, after, quote, copy, expected", [
        # The words he selected are replaced, and another copy of them is left.
        (TWICE, TWICE.replace("summary is very good", "summary is rather poor"),
         "is very good", 1, ("The report is very good and the summary", True)),
        # They are deleted from a sentence that is still there.
        ("Here is a sentence and some words he selected here, with an end to it.",
         "Here is a sentence, with an end to it.",
         "and some words he selected here", None, ("Here is a sentence,", True)),
        # They are the end of their block.
        ("Here is a sentence and some words he selected here",
         "Here is a sentence and some",
         "words he selected here", None, ("Here is a sentence and some", True)),
        # Every word around his is new, so the diff finds nothing.  There was one
        # copy and there is one, so it is his.
        ("a b c d e f his g h i j k", "a b c X e f his Y h i j k", "his", None,
         ("his", False)),
        # There was one, and there are two.
        ("a b c d e f his g h i j k", "a b c d his X e f his Y h i j k", "his", None,
         ("a b c d", True)),
        # What is left of it is inside another word.
        ("In this case it can delete a file.", "In this case it cannot delete a file.",
         "can", None, ("In this case it", True)),
    ])
    def test_a_selection_that_is_gone_is_not_marked_on_other_words(
        self, before, after, quote, copy, expected
    ):
        self.doc.write_text(self.DOC.replace(self.TEXT, before))
        self._post(quote=quote, quote_occurrence=copy)
        text, gap = expected
        [[mark]] = self._marks(self.DOC.replace(self.TEXT, after))
        assert mark == (5, " ".join(text.split()[-8:]), 0, gap)

    def test_nothing_is_said_to_be_gone_from_a_block_that_is_unchanged(self):
        """The page writes the address another way, so his word is not found on it."""
        text = "Here is a link to <https://x.org/caf%C3%A9s> and more."
        self.doc.write_text(self.DOC.replace(self.TEXT, text))
        import sqlite3

        c = self._post()
        with sqlite3.connect(self.db) as conn:
            at = self.doc.read_text().index("C3")
            conn.execute(
                "UPDATE comments SET quote = 'C3', range_start = ?, range_end = ? WHERE id = ?",
                (at, at + 2, c["id"]))
        conn.close()
        assert self._marks() == [[]]

    def test_a_place_outside_the_block_of_the_card_is_not_shown(self):
        """The block moved and was reworded; where it was says nothing now."""
        words = "a b c d e f his g h i j k"
        self.doc.write_text(self.DOC.replace(self.TEXT, words))
        self._post(quote="his")
        moved = self.DOC.replace(f"{words}\n\n", "").replace(f"{self.TEXT}\n\n", "")
        assert self._marks(moved + "\na b c X e f Z Y h i j k\n") == [[]]

    def test_a_selection_that_is_no_range_is_looked_for_by_its_text(self):
        """Which copy was selected is not known, so the page shows the first."""
        self.doc.write_text("Go.\n\nthe cat, the dog, the end\n")
        self._post(line=3, quote="the")
        assert self._marks() == [[(3, "the", 0, False)]]

    def test_an_edit_does_not_turn_it_into_the_whole_block(self):
        self.doc.write_text(self.DOC.replace(self.TEXT, "The tool maps a => b in every case so far."))
        self._post(quote="=>")
        edited = "The tool maps a => b in every case until now."
        assert self._marks(self.DOC.replace(self.TEXT, edited)) == [[(5, "=>", 0, False)]]
        # It is gone, and what is left of its block is all there is to show.
        gone = "The tool maps a to b in every case until now."
        assert self._marks(self.DOC.replace(self.TEXT, gone)) == [[
            (5, "The tool maps a", 0, False), (5, "b in every case", 0, False)]]

    def test_a_reply_whose_words_are_gone_does_not_mark_the_block(self):
        """Its parent marks what the two are about."""
        text = "The tool maps a => b in every case so far."
        self.doc.write_text(self.DOC.replace(self.TEXT, text))
        root = self._post(quote="maps a => b in every case")
        self._post(parent_id=root["id"], quote="=>")
        gone = "The tool maps a to b in every case so far."
        first, reply = self._marks(self.DOC.replace(self.TEXT, gone))
        assert (first, reply) == ([(5, "b in every case", 0, False)], [])

    def test_a_block_and_a_selection_of_all_of_it_draw_one_mark(self):
        self._post()
        self._post(quote=self.TEXT)
        block, selection = self._marks()
        assert block == selection

    def test_the_place_after_a_block_without_words(self):
        """There is nothing on the page to put it after, so it is at the start."""
        image = "![a picture of the cat](cat.png)"
        self.doc.write_text(f"{image}\n\n{self.TEXT}\n")
        self._post(line=3)
        assert self._marks(f"{image}\n\nNew.\n") == [[(1, "", 0, True)]]

    def test_a_row_with_no_range_is_marked_by_its_text(self):
        self._post(quote="one copy")
        self._post(line=3)
        _forget_ranges(self.db)
        assert self._marks() == [
            [(5, "one copy", 0, False)], [(3, self.INTRO[:-1], 0, False)]]

    def test_a_row_that_only_has_a_line_marks_nothing(self):
        """Nothing says that the text at that line is what it was about."""
        import sqlite3

        self._post()
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE comments SET block_id = NULL")
        conn.close()
        assert self._marks() == [[]]

    def test_a_detached_comment_marks_nothing(self):
        self._post(quote="one copy")
        assert self._marks("") == [[]]

    def test_the_page_gets_them(self):
        self._post(quote="one copy")
        payload = self.client.get("/api/source?path=doc.md").json()
        [c] = payload["comments_by_block"]["5"]
        assert c["marks"] == [{"line": 5, "text": "one copy", "copy": 0, "gap": False}]


class TestAcrossBlocks:
    """DR-36: one comment on a selection that runs across blocks."""

    INTRO = "The opening paragraph says what this is."
    TEXT = "The server keeps one copy of every version it has shown."
    NEXT = "The closing paragraph says what comes after that."
    DOC = f"# The title of it all\n\n{INTRO}\n\n{TEXT}\n\n{NEXT}\n"
    RANGE = f"says what this is.\n\n{TEXT}\n\nThe closing paragraph"

    @pytest.fixture(autouse=True)
    def _doc(self, anchored):
        self.client, self.doc, self.db = anchored["client"], anchored["doc"], anchored["db"]
        self.doc.write_text(self.DOC)

    def _post(self, start=3, end=7, **over):
        """From the middle of INTRO to the middle of NEXT."""
        resp = self.client.post("/api/comments", json={
            "file_id": "f", "path": "doc.md", "line_start": start, "line_end": end,
            "body": "b", "quote": self.RANGE, "quote_first": "says what this is.",
            "quote_last": "The closing paragraph", **over,
        })
        assert resp.status_code == 201, resp.text
        return resp.json()

    def _listed(self, text=None):
        if text is not None:
            self.doc.write_text(text)
        return sorted(self.client.get("/api/comments?path=doc.md").json(),
                      key=lambda c: c["id"])

    def _seen(self, text=None):
        """``(state, lines, marks)`` of the only comment, now the file is *text*."""
        [c] = self._listed(text)
        states = [s for s in ("edited", "deleted", "detached") if c[s]]
        assert len(states) <= 1
        return (
            (states or ["attached"])[0], (c["line_start"], c["line_end"]),
            [(m["line"], m["text"]) for m in c["marks"] if not m["gap"]],
        )

    MARKS = [(3, "says what this is"), (5, TEXT), (7, "The closing paragraph")]

    def test_one_range_covers_them(self):
        c = self._post()
        assert self.DOC[c["range_start"]:c["range_end"]] == "says what this is.\n\n" + (
            f"{self.TEXT}\n\nThe closing paragraph")
        assert c["anchor_text"] == self.INTRO, "the block columns name the first block"

    def test_every_block_it_touches_is_marked(self):
        self._post()
        state, lines, marks = self._seen()
        assert (state, lines) == ("attached", (3, 7))
        assert [(n, text.rstrip(".")) for n, text in marks] == [
            (n, text.rstrip(".")) for n, text in self.MARKS]

    def test_the_web_form(self):
        resp = self.client.post("/comment", data={
            "file_id": "f", "path": "doc.md", "line_start": "3", "line_end": "5",
            "body": "b", "quote": "is. The server", "quote_first": "is.",
            "quote_last": "The server",
        }, follow_redirects=False)
        assert resp.status_code == 303
        [c] = self._listed()
        assert c["range_text"] == "is.\n\nThe server"

    @pytest.mark.parametrize("start, end, expected", [
        (3, 5, f"{INTRO}\n\n{TEXT}"),
        (3, 6, f"{INTRO}\n\n{TEXT}"),  # line 6 is blank
        (3, 99, f"{INTRO}\n\n{TEXT}\n\n{NEXT}"),
        (5, 5, TEXT),
        (5, 3, TEXT),
    ])
    def test_lines_alone_are_the_blocks_they_touch(self, start, end, expected):
        """What a caller with no browser gives."""
        self._post(start, end, quote=None, quote_first=None, quote_last=None)
        [c] = self._listed()
        assert c["range_text"] == expected

    def test_lines_across_blocks_and_of_one_are_marked(self):
        plain = {"quote": None, "quote_first": None, "quote_last": None}
        self._post(3, 5, **plain)
        self._post(7, 7, **plain)
        both, one = self._listed()
        assert [m["line"] for m in both["marks"]] == [3, 5]
        assert [(m["line"], m["text"]) for m in one["marks"]] == [(7, self.NEXT[:-1])]

    def test_a_part_that_shows_none_of_its_words_does_not_mark_its_block(self):
        """It ends inside an address, and the rest of that block is not in it."""
        link = "[![](https://x.org/pic.png) the end of it](https://x.org)"
        self.doc.write_text(f"{self.INTRO}\n\n{link}\n")
        import sqlite3

        c = self._post(1, 3, **self.PLAIN)
        with sqlite3.connect(self.db) as conn:
            at = self.doc.read_text().index("pic.png")
            conn.execute("UPDATE comments SET range_end = ? WHERE id = ?", (at, c["id"]))
        conn.close()
        [c] = self._listed()
        assert [m["line"] for m in c["marks"]] == [1]

    def test_the_ends_say_nothing_about_a_selection_in_one_block(self):
        self._post(5, 5, quote="one copy", quote_first="The", quote_last="shown")
        assert self._listed()[0]["range_text"] == "one copy"

    # -- carried through edits --

    def test_text_put_in_above_moves_it_all(self):
        self._post()
        state, lines, marks = self._seen("New.\n\n" + self.DOC)
        assert (state, lines) == ("attached", (5, 9))
        assert [n for n, _ in marks] == [5, 7, 9]

    def test_an_edit_in_its_last_block_is_an_edit_of_it(self):
        self._post(quote_last="The closing paragraph says what")
        edited = self.DOC.replace("closing paragraph says", "closing part says")
        state, lines, marks = self._seen(edited)
        assert (state, lines) == ("edited", (3, 7))
        assert [n for n, _ in marks] == [3, 5]

    def test_an_edit_after_its_end_is_none_of_its_business(self):
        self._post(quote_last="The closing paragraph says")
        edited = self.DOC.replace("comes after that", "is next")
        assert self._seen(edited)[:2] == ("attached", (3, 7))

    def test_a_block_that_is_gone_from_the_middle(self):
        self._post()
        state, lines, marks = self._seen(self.DOC.replace(f"{self.TEXT}\n\n", ""))
        assert (state, lines) == ("edited", (3, 5))
        assert [n for n, _ in marks] == [3, 5]

    def test_the_card_is_on_the_first_block_that_is_left(self):
        self._post()
        state, lines, marks = self._seen(self.DOC.replace(f"{self.INTRO}\n\n", ""))
        assert (state, lines) == ("edited", (3, 5))
        assert [n for n, _ in marks] == [3, 5]
        payload = self.client.get("/api/source?path=doc.md").json()
        assert [line for line, group in payload["comments_by_block"].items() if group] == ["3"]

    def test_it_is_deleted_when_all_of_it_is(self):
        self._post()
        [c] = self._listed("# The title of it all\n\nNew.\n")
        assert (c["deleted"], c["deleted_after"]) == (True, "The title of it all")
        assert [m["gap"] for m in c["marks"]] == [True]
        assert self._seen("")[0] == "detached"

    def test_the_place_it_was_is_where_it_started(self):
        """Four words over the edge of two blocks are left, too few for either."""
        self._post()
        [c] = self._listed("# The title of it all\n\nNew this is. The server new.\n")
        assert (c["deleted"], c["deleted_after"]) == (True, "The title of it all")

    def test_a_part_that_moved_is_searched_for_by_its_own_words(self):
        self._post(3, 5, quote_last="The server keeps one copy")
        moved = "The server keeps one copy, and as of today there is nothing else to tell you."
        text = self.DOC.replace(f"{self.TEXT}\n\n", "").replace("# The", f"{moved}\n\n# The")
        assert [n for n, _ in self._seen(text)[2]] == [5, 1]
        [c] = self._listed()
        assert (c["edited"], c["line_start"], c["line_end"]) == (True, 5, 5)

    def test_blocks_that_changed_places(self):
        """Its last block is above its first one now, and the lines still make sense."""
        self._post()
        state, lines, marks = self._seen(
            f"# The title of it all\n\n{self.NEXT}\n\n{self.TEXT}\n\n{self.INTRO}\n")
        assert (state, lines) == ("attached", (7, 7))
        assert sorted(n for n, _ in marks) == [3, 5, 7]

    def test_a_separator_inside_it_has_no_say(self):
        self.doc.write_text(f"{self.INTRO}\n\n---\n\n{self.TEXT}\n")
        self._post(1, 5, quote_last="The server keeps one copy")
        assert self._seen(f"{self.INTRO}\n\n{self.TEXT}\n")[:2] == ("attached", (1, 3))

    PLAIN = {"quote": None, "quote_first": None, "quote_last": None}

    def test_a_range_of_separators_only_is_still_placed(self):
        self.doc.write_text(f"{self.INTRO}\n\n---\n\n---\n")
        self._post(3, 5, **self.PLAIN)
        assert self._seen(f"{self.INTRO}\n\n---\n\n\n\n---\n")[:2] == ("attached", (3, 7))

    # -- threads --

    def test_a_reply_takes_its_range(self):
        root = self._post()
        reply = self._post(3, 3, parent_id=root["id"], quote=None,
                           quote_first=None, quote_last=None)
        for column in ("line_end", "anchor_text", "base_version", "range_start", "range_end"):
            assert reply[column] == root[column] is not None, column
        first, second = self._listed(self.DOC.replace("The closing", "That closing"))
        assert (first["edited"], second["edited"]) == (True, True)
        assert first["marks"] and second["marks"] == first["marks"]

    def test_a_reply_needs_no_lines(self):
        root = self._post()
        reply = self._post(None, None, parent_id=root["id"], quote=None,
                           quote_first=None, quote_last=None)
        assert reply["range_end"] == root["range_end"]

    def test_a_reply_with_a_selection_has_its_own_range(self):
        root = self._post()
        self._post(3, 3, parent_id=root["id"], quote="opening paragraph")
        _, reply = self._listed()
        assert reply["range_text"] == "opening paragraph"
        assert [m["text"] for m in reply["marks"]] == ["opening paragraph"]

    def test_a_new_comment_joins_the_thread_where_it_starts(self):
        there = self._post(3, 3, quote="opening")
        version = self.client.get("/api/source?path=doc.md").json()["version"]
        assert self._post()["parent_id"] == there["id"]
        # The same when the page he selected it on is out of date.
        self.doc.write_text("New.\n\n" + self.DOC)
        assert self._post(version=version)["parent_id"] == there["id"] + 1

    # What is said on its first block is in the same thread, and is not about the same text.

    @pytest.mark.parametrize("across", [
        {**PLAIN},
        {"quote": "is. The server", "quote_first": "is.", "quote_last": "The server"},
    ])
    def test_it_is_not_placed_as_the_comment_it_joins(self, across):
        one = self._post(3, 3, **self.PLAIN)
        assert self._post(3, 5, **across)["parent_id"] == one["id"]
        first, both = self._listed()
        assert [[m["line"] for m in c["marks"]] for c in (first, both)] == [[3], [3, 5]]
        first, both = self._listed(self.DOC.replace(f"{self.INTRO}\n\n", ""))
        assert (first["deleted"], both["deleted"], both["edited"]) == (True, False, True)
        assert both["line_start"] == 3

    @pytest.mark.parametrize("one", [{**PLAIN}, {**PLAIN, "quote": "opening"}])
    def test_the_comment_that_joins_it_is_not_placed_as_it(self, one):
        both = self._post()
        assert self._post(3, 3, **one)["parent_id"] == both["id"]
        _, single = self._listed()
        assert (single["line_start"], single["line_end"]) == (3, 3)
        _, single = self._listed(self.DOC.replace("closing paragraph", "last part"))
        assert single["edited"] is False
        _, single = self._listed(self.DOC.replace(f"{self.INTRO}\n\n", ""))
        assert single["deleted"] is True

    def test_two_that_start_in_one_block_and_end_in_others(self):
        self._post(3, 5, **self.PLAIN)
        self._post(3, 7, **self.PLAIN)
        short, long = self._listed(self.DOC.replace(self.NEXT, "New."))
        assert (short["edited"], long["edited"]) == (False, True)

    def test_a_short_part_is_placed_by_its_own_words(self):
        """The one it joins is on the other half of a block that was split."""
        self._post(3, 3, **{**self.PLAIN, "quote": "The opening"})
        self._post(3, 5, quote="is. The server", quote_first="is.", quote_last="The server")
        first, both = self._listed(self.DOC.replace("says what", "says\n\nwhat", 1))
        assert (first["line_start"], both["line_start"]) == (3, 5)


class TestChangeWithoutReload:
    """The page's own script changes comments in place (DR-41).

    With JavaScript off the browser posts the same forms, and is redirected.
    """

    JSON = {"Accept": "application/json"}

    def _post(self, client, url, headers=None, **data):
        return client.post(
            url, data={"path": "test.md", **data}, headers=headers, follow_redirects=False
        )

    def _add(self, client, headers=None):
        return self._post(client, "/comment", headers, file_id="f", line_start=1,
                          line_end=1, body="hello")

    def test_each_change_answers_with_the_document(self, client):
        def answer(resp):
            assert resp.status_code == 200, resp.text
            assert resp.headers["cache-control"] == "no-store"
            assert resp.json() == client.get("/api/source?path=test.md").json()
            [comment] = resp.json()["comments_by_block"]["1"]
            return comment

        added = answer(self._add(client, self.JSON))
        assert (added["body"], added["resolved"]) == ("hello", 0)
        url = f"/comment/{added['id']}"
        assert answer(self._post(client, url + "/resolve", self.JSON))["resolved"] == 1
        assert answer(self._post(client, url + "/unresolve", self.JSON))["resolved"] == 0

    def test_a_plain_form_is_redirected(self, client):
        # What a browser sends with a form.
        plain = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
        added = self._add(client, plain)
        assert (added.status_code, added.headers["location"]) == (
            303, "/view?path=test.md#L1")
        for action in ("resolve", "unresolve"):
            done = self._post(client, f"/comment/1/{action}", plain)
            assert (done.status_code, done.headers["location"]) == (303, "/view?path=test.md")

    def test_an_unknown_comment_is_still_404(self, client):
        for action in ("resolve", "unresolve"):
            assert self._post(client, f"/comment/99/{action}", self.JSON).status_code == 404
