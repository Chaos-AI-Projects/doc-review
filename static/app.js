/* doc-review — minimal JS for comment interaction (block-anchored) */

(function () {
    "use strict";

    var commentsData = JSON.parse(
        document.getElementById("comments-data").textContent
    );

    var newCommentEl = document.getElementById("new-comment");
    var listEl = document.getElementById("comment-list");
    var formTpl = document.getElementById("comment-form-tpl");
    var narrow = window.matchMedia("(max-width: 768px)");  // read per use: a phone rotates
    var presenting = false;  // presentation mode is read-only (#452)
    var quoteLogic = window.docReviewQuote;  // selection anchors (DR-7)
    var cards = window.docReviewCard;  // comment markup (DR-26)
    var pane = window.docReviewPane;  // the list of them (DR-40)
    var resolved = window.docReviewResolved.install(window, drawComments);

    /* The Files button and its panel live in static/files_panel.js (DR-14),
     * and hiding the Contents pane in static/contents_pane.js (DR-23). */

    var fileNav = document.getElementById("file-nav");

    /* ── Comments column hide/show toggle ──
     *
     * On a phone the column is closed by the stylesheet, and the button opens it
     * above the text (DR-40), as the Contents button does for its pane. */

    var commentsColToggle = document.getElementById("comments-col-toggle");
    var commentSidebar = document.getElementById("sidebar");

    function drawCommentsToggle() {
        commentsColToggle.classList.toggle("active", narrow.matches
            ? commentSidebar.classList.contains("open")
            : !commentSidebar.classList.contains("col-hidden"));
    }
    commentsColToggle.addEventListener("click", function () {
        commentSidebar.classList.toggle(narrow.matches ? "open" : "col-hidden");
        drawCommentsToggle();
    });
    narrow.addEventListener("change", drawCommentsToggle);
    drawCommentsToggle();

    /* ── File navigator: directory tree + filter ── */

    var allFiles = JSON.parse(
        document.getElementById("files-data").textContent
    );
    var currentPath = JSON.parse(
        document.getElementById("current-path-data").textContent
    );
    var navTreeEl = document.getElementById("file-nav-tree");
    var navFilterEl = document.getElementById("nav-filter");

    function buildTree(files) {
        var root = {};
        for (var i = 0; i < files.length; i++) {
            var parts = files[i].split("/");
            var node = root;
            for (var j = 0; j < parts.length; j++) {
                if (j === parts.length - 1) {
                    if (!node._files) node._files = [];
                    node._files.push({ name: parts[j], path: files[i] });
                } else {
                    if (!node[parts[j]]) node[parts[j]] = {};
                    node = node[parts[j]];
                }
            }
        }
        return root;
    }

    function renderTree(node, container, prefix) {
        var dirs = [];
        var key;
        for (key in node) {
            if (key !== "_files" && node.hasOwnProperty(key)) {
                dirs.push(key);
            }
        }
        dirs.sort();
        for (var d = 0; d < dirs.length; d++) {
            var dirName = dirs[d];
            var dirPath = prefix ? prefix + "/" + dirName : dirName;
            var details = document.createElement("details");
            details.className = "nav-dir";
            details.open = currentPath === dirPath ||
                currentPath.indexOf(dirPath + "/") === 0;
            var summary = document.createElement("summary");
            summary.className = "nav-dir-name";
            summary.textContent = dirName + "/";
            details.appendChild(summary);
            var inner = document.createElement("div");
            inner.className = "nav-dir-children";
            renderTree(node[dirName], inner, dirPath);
            details.appendChild(inner);
            container.appendChild(details);
        }
        var files = node._files || [];
        for (var f = 0; f < files.length; f++) {
            container.appendChild(fileLink(files[f].path, files[f].name));
        }
    }

    function renderFilteredFlat(files) {
        for (var i = 0; i < files.length; i++) {
            navTreeEl.appendChild(fileLink(files[i], files[i]));
        }
    }

    /* A PDF or image links to /download, and an HTML file to /open in a new
     * tab (DR-20).  Neither carries a data-path, so the SPA click handler
     * leaves it to the browser (DR-5). */
    function fileLink(path, label) {
        var a = document.createElement("a");
        a.className = "file-nav-link";
        a.textContent = label;
        var logic = window.docReviewNavLogic;
        if (logic && logic.isDownload(path)) {
            a.href = logic.downloadUrl(path);
            a.setAttribute("download", "");
            return a;
        }
        if (logic && logic.isOpen(path)) {
            a.href = logic.openUrl(path);
            a.target = "_blank";
            a.rel = "noopener";
            return a;
        }
        a.href = "/view?path=" + encodeURIComponent(path);
        if (path === currentPath) a.className += " active";
        a.setAttribute("data-path", path);
        return a;
    }

    var tree = buildTree(allFiles);
    renderTree(tree, navTreeEl, "");

    if (navFilterEl) {
        navFilterEl.addEventListener("input", function () {
            var q = navFilterEl.value.toLowerCase();
            navTreeEl.innerHTML = "";
            if (q === "") {
                renderTree(buildTree(allFiles), navTreeEl, "");
            } else {
                var filtered = allFiles.filter(function (f) {
                    return f.toLowerCase().indexOf(q) !== -1;
                });
                renderFilteredFlat(filtered);
            }
        });
    }

    function getPath() {
        return new URLSearchParams(window.location.search).get("path") || "";
    }

    /* The comment form for `anchor`: what selectionAnchor gives for a selection,
     * or only the lines of a block, for a comment on all of it. */
    function commentFormHtml(anchor) {
        var frag = formTpl.content.cloneNode(true);
        var values = {
            line_start: anchor.startLine,
            line_end: anchor.endLine,
            quote: anchor.quote,
            quote_occurrence: anchor.occurrence,
            quote_first: anchor.quoteFirst,
            quote_last: anchor.quoteLast,
        };
        Object.keys(values).forEach(function (name) {
            frag.querySelector('[name="' + name + '"]')
                .setAttribute("value", values[name] == null ? "" : values[name]);
        });
        if (anchor.quote) {
            var preview = frag.querySelector(".comment-quote-preview");
            preview.textContent = anchor.quote;
            preview.removeAttribute("hidden");
        }
        var tmp = document.createElement("div");
        tmp.appendChild(frag);
        return tmp.innerHTML;
    }

    /* The comments on screen for the block that starts at `line` (DR-29). */
    function visibleAt(line) {
        return resolved.visible(commentsData[String(line)]);
    }

    /* A card in the pane or in the phone panel.  A swap draws them before it
     * pushes the new URL, so the path of their file is `currentPath`, and
     * getPath() may still give the one before it. */
    function cardHtml(comment) {
        return cards.commentCardHtml(comment, currentPath);
    }

    function drawList() {
        // Every comment on screen, in document order (DR-40).  The form for a new
        // one is above the list, in a box of its own, so this leaves it alone.
        listEl.innerHTML = pane.listHtml(commentsData, {
            visible: resolved.visible,
            endOf: function (line) { return lineEnd(document.getElementById("L" + line)); },
            cardHtml: cardHtml,
            detached: resolved.visible(detachedData).length,
        });
    }

    /* A panel with nothing left in it goes, because it has no Cancel. */
    function dropIfEmpty(panel) {
        if (!panel.querySelector(".comment-card, .comment-form")) panel.remove();
    }

    /* The list, and the panel under a block that a phone may have open. */
    function redrawCards() {
        keepingReplyForms(listEl, drawList);
        document.querySelectorAll(".inline-comments").forEach(function (panel) {
            var el = panel.querySelector(".block-cards");
            keepingReplyForms(el, function () {
                el.innerHTML = visibleAt(el.getAttribute("data-line")).map(cardHtml).join("");
            });
            dropIfEmpty(panel);
        });
    }

    /* Draw every trace of the comments again.  A form is taken out and put back
     * on the way, so the reader's cursor has to be put back too.  Drawing the
     * highlights can move a selection to other words, and then it goes. */
    function drawComments() {
        var focused = document.activeElement;
        var selection = window.getSelection();
        var selected = selection.toString();
        drawRowComments();
        markAllQuotes();
        redrawDetached();
        redrawCards();
        if (selection.toString() !== selected) {
            selection.removeAllRanges();
            hideCommentButton();
        }
        if (focused.isConnected) focused.focus({ preventScroll: true });
    }

    /* Show the comments in `data`, which is what /api/source answers. */
    function applyComments(data) {
        commentsData = data.comments_by_block;
        detachedData = data.detached_comments;
        // Keep the embedded blobs consistent with what is on screen.
        setEmbeddedJson("comments-data", commentsData);
        setEmbeddedJson("detached-data", detachedData);
        drawComments();
    }

    /* Redraw the cards in `box`, keeping each open reply form and the text in it.
     * If the comment it answers was just hidden, the form goes to the end. */
    function keepingReplyForms(box, draw) {
        var forms = box.querySelectorAll(".comment-form");
        draw();
        forms.forEach(function (form) {
            var card = cardIn(box, form.querySelector('[name="parent_id"]').value);
            if (card) card.after(form);
            else box.appendChild(form);
        });
    }

    /* The card of comment `id` in `box`, or null when it is hidden. */
    function cardIn(box, id) {
        var button = box.querySelector('.reply-btn[data-comment-id="' + id + '"]');
        return button && button.closest(".comment-card");
    }

    /* A block with no text to select, such as an image, gets a "+" that comments
     * on all of it (DR-36).  There is nothing to highlight when it has a comment,
     * so what it shows is outlined (DR-40).  A comment on deleted text is not
     * about the block its card is on. */
    function drawRowComments() {
        document.querySelectorAll("#source tr.source-line").forEach(function (row) {
            var margin = row.querySelector(".line-marker");
            var cell = row.querySelector(".line-content");
            // A block that shows nothing at all, such as an HTML comment, has
            // an empty cell.
            var textless = cell.firstElementChild && !quoteLogic.hasText(cell, document);
            margin.textContent = "";
            if (textless) {
                var add = document.createElement("button");
                add.type = "button";
                add.className = "add-btn";
                add.title = "Comment on this block";
                add.textContent = "+";
                margin.appendChild(add);
            }
            var about = !textless ? [] : visibleAt(
                row.getAttribute("data-line-start")
            ).filter(function (c) { return !c.deleted; });
            cell.classList.toggle("comment-outline", !!about.length);
            if (about.length) {
                cell.setAttribute("data-comments", about.map(function (c) {
                    return c.id;
                }).join(" "));
            } else {
                cell.removeAttribute("data-comments");
            }
        });
    }
    drawRowComments();

    /* Highlight what every visible comment is about.  Called after each render
     * that replaces block HTML: the server's, the Pyodide re-render that
     * overwrites it, and a soft swap (the double-render trap). */
    function markAllQuotes() {
        if (!quoteLogic) return;
        var marks = quoteLogic.marksByLine(
            Object.keys(commentsData).map(visibleAt).flat()
        );
        var rows = document.querySelectorAll("#source tr.source-line");
        for (var i = 0; i < rows.length; i++) {
            var cell = rows[i].querySelector(".line-content");
            if (!cell) continue;
            var key = rows[i].getAttribute("data-line-start");
            quoteLogic.markQuotes(cell, marks[key] || [], document);
        }
    }
    window.docReviewMarkQuotes = markAllQuotes;
    markAllQuotes();

    /* ── The comments of a block, and the form ── */

    /* On a phone, the cards of the block at `startLine` in a panel under the
     * block that ends at `endLine`, and the form for a comment on `anchor`. */
    function openPanel(startLine, endLine, anchor) {
        document.querySelectorAll(".inline-comments").forEach(function (el) {
            el.remove();
        });
        var panel = document.createElement("tr");
        panel.className = "inline-comments";
        // It spans the two columns that show: the line numbers are hidden, and a
        // third would take its width from the text.
        panel.innerHTML = '<td colspan="2">' +
            pane.cardsBoxHtml(startLine, visibleAt(startLine), cardHtml) +
            (anchor ? commentFormHtml(anchor) : "") + "</td>";
        panel.style.display = "table-row";
        document.querySelector('#source tr[data-line-end="' + endLine + '"]').after(panel);
        return panel;
    }

    /* Open the form for a comment on `anchor`, which is what was selected, or the
     * lines of a block with no text (DR-36). */
    function openForm(anchor) {
        var box = newCommentEl;
        if (narrow.matches) {
            box = openPanel(anchor.startLine, anchor.endLine, anchor);
        } else {
            showColumn();
            box.innerHTML = "<h3>" + pane.lineLabel(anchor.startLine, anchor.endLine) +
                "</h3>" + commentFormHtml(anchor);
        }
        var form = box.querySelector("form.comment-form");
        form.querySelector(".cancel-btn").addEventListener("click", function () {
            if (!box.contains(form)) return;  // another form has its place (DR-41)
            if (box === newCommentEl) box.innerHTML = "";
            else box.remove();
        });
        box.querySelector("textarea").focus();
    }

    /* What the reader asked for is in the column, so a hidden one comes back. */
    function showColumn() {
        if (commentSidebar.classList.contains("col-hidden")) commentsColToggle.click();
    }

    /* A second tap on a block puts its cards away, because a panel without a
     * form has no Cancel.  One with a form stays: it can hold a draft. */
    function togglePanel(startLine, endLine) {
        var open = document.querySelector(".inline-comments");
        var same = open && open.querySelector(
            '.block-cards[data-line="' + startLine + '"]'
        );
        if (!same) openPanel(startLine, endLine);
        else if (!open.querySelector("form.comment-form")) open.remove();
    }

    /* What comments `ids` are about, in the document. */
    function textOf(ids) {
        return ids.flatMap(function (id) {
            return Array.from(document.querySelectorAll(
                '#source [data-comments~="' + id + '"]'
            ));
        });
    }

    /* Make the cards of comments `ids` and their text stand out together. */
    function pointAt(ids) {
        document.querySelectorAll(".comment-active").forEach(function (el) {
            el.classList.remove("comment-active");
        });
        ids.map(function (id) { return cardIn(listEl, id); }).concat(textOf(ids))
            .forEach(function (el) { el.classList.add("comment-active"); });
    }

    /* Only the pane scrolls: the text that was clicked stays where it is. */
    function showCards(ids) {
        showColumn();
        pointAt(ids);
        commentSidebar.scrollTop += cardIn(listEl, ids[0]).getBoundingClientRect().top -
            commentSidebar.getBoundingClientRect().top - 12;
    }

    document.addEventListener("click", function (e) {
        var card = e.target.closest("#comment-list .comment-card");
        if (!card || e.target.closest("button")) return;
        if (!window.getSelection().isCollapsed) return;  // he is copying from it
        var ids = [card.querySelector(".reply-btn").getAttribute("data-comment-id")];
        pointAt(ids);
        // Nothing may be left of its text, and then its block is the place.
        var text = textOf(ids)[0] || document.getElementById(
            "L" + card.closest(".block-cards").getAttribute("data-line")
        );
        text.scrollIntoView({ block: "center" });
    });

    var hideCommentButton = window.docReviewCommentButton.install(
        window,
        function (selection) {
            return quoteLogic.selectionParts(
                selection, document.querySelectorAll("#source .line-content"), document
            );
        },
        function (parts) {
            var anchor = quoteLogic.selectionAnchor(parts);
            openForm(anchor);
        }
    );

    /* ── Detached comments, above the document (DR-26) ──
     *
     * Drawn on load and again after a soft swap.  The Pyodide re-render writes
     * table cells only, so it leaves the section alone. */

    var detachedEl = document.getElementById("detached-comments");
    var detachedData = [];

    function drawDetached(comments) {
        detachedData = comments;
        resolved.setDocument(commentsData, detachedData);
        detachedEl.innerHTML = cards.detachedSectionHtml(
            resolved.visible(comments), currentPath
        );
    }

    function redrawDetached() {
        keepingReplyForms(detachedEl, function () { drawDetached(detachedData); });
    }
    drawDetached(JSON.parse(document.getElementById("detached-data").textContent));
    drawList();

    /* The comment form, answering one comment.  The server gives the reply its
     * parent's anchor.  A line only says which block to come
     * back to, so a reply in the detached section sends none. */
    function openReplyForm(button) {
        var cardsBox = button.closest(".block-cards");
        var old = (cardsBox || detachedEl).querySelector(".comment-form");
        if (old) old.remove();
        var form = formTpl.content.cloneNode(true).querySelector("form");
        ["line_start", "line_end"].forEach(function (name) {
            var input = form.querySelector('[name="' + name + '"]');
            if (cardsBox) input.value = cardsBox.getAttribute("data-line");
            else input.remove();
        });
        var parent = document.createElement("input");
        parent.type = "hidden";
        parent.name = "parent_id";
        parent.value = button.getAttribute("data-comment-id");
        form.appendChild(parent);
        form.querySelector(".cancel-btn").addEventListener("click", function () {
            form.remove();
        });
        button.closest(".comment-card").after(form);
        form.querySelector("textarea").focus();
    }

    document.addEventListener("click", function (e) {
        var button = e.target.closest(".reply-btn");
        if (button) openReplyForm(button);
    });

    /* ── Changes without a page load (DR-41) ── */

    function versionOnScreen() {
        return formTpl.content.querySelector('[name="version"]').value;
    }

    /* The comments after a change that `form` asked for. */
    function onChanged(data, form) {
        var added = form.classList.contains("comment-form");
        // The reader may have gone to another file.
        if (data.path === currentPath) {
            if (data.version === versionOnScreen()) {
                applyComments(data);
            } else if (!swapText(data)) {
                reloadUnlessTyping(form, added);
                return;
            }
        }
        if (added || form.closest(".unsent")) closeForm(form);
        if (data.path === currentPath && added && !narrow.matches) showNewest();
    }

    /* The comments count their lines in a text that is not the one on screen, so
     * show that text.  Returns false when the renderer cannot. */
    function swapText(data) {
        var renderer = warmRenderer();
        var top = window.scrollY;
        if (!renderer) return false;
        try {
            applyDocument(renderer, data, renderer.renderBlocks(data.source, data.path));
        } catch (err) {
            console.warn("Swapping the text failed, falling back:", err);
            return false;
        }
        window.scrollTo({ top: top });
        if (typeof renderer.initMermaid === "function") renderer.initMermaid();
        return true;
    }

    function closeForm(form) {
        var panel = form.closest(".inline-comments");
        if (form.parentNode === newCommentEl) newCommentEl.innerHTML = "";
        else (form.closest(".unsent") || form).remove();
        if (panel) dropIfEmpty(panel);
    }

    function reloadUnlessTyping(form, added) {
        var typing = Array.from(document.querySelectorAll(".comment-form textarea"))
            .some(function (text) { return !form.contains(text) && text.value.trim(); });
        if (!typing) {
            window.location.reload();
            return;
        }
        var place = form;
        if (added) {
            // The text in the form is saved, so it must not look unsent.
            place = document.createElement("div");
            if (form.closest(".unsent")) closeForm(form);
            else form.replaceWith(place);
        }
        sender.say(place, "Saved. The document changed. Reload to see it.");
    }

    /* Bring the card that was just added into the pane.  A reply in the detached
     * section has none there. */
    function showNewest() {
        var newest = Math.max.apply(null, Object.values(commentsData).concat([detachedData])
            .flat().map(function (c) { return c.id; }));
        if (cardIn(listEl, newest)) showCards([newest]);
    }

    var sender = window.docReviewSend.install(window, onChanged);

    function lineEnd(row) { return Number(row.getAttribute("data-line-end")); }

    /* The line of the block that has the card of comment `id`. */
    function blockOf(id) {
        return Object.keys(commentsData).find(function (line) {
            return commentsData[line].some(function (c) { return String(c.id) === id; });
        });
    }

    /* ── Clicks on the document ──
     *
     * The "+" of a block with no text opens the form.  A click on a highlight, or
     * on an outlined block, shows its comments: in the pane, or on a phone in a
     * panel under the block.  A drag that selects text ends in a click too, and
     * that one is not a request for them. */

    document.addEventListener("click", function (e) {
        if (presenting) return;  // read-only while presenting (#452)
        var row = e.target.closest("#source tr.source-line");
        if (!row) return;
        var startLine = Number(row.getAttribute("data-line-start"));
        var endLine = lineEnd(row);
        if (e.target.closest(".add-btn")) {
            openForm({ startLine: startLine, endLine: endLine });
            return;
        }
        var text = e.target.closest("[data-comments]");
        if (!text || !window.getSelection().isCollapsed) return;
        var ids = text.getAttribute("data-comments").split(" ");
        if (narrow.matches) togglePanel(blockOf(ids[0]), endLine);
        else showCards(ids);
    });

    /* ── SPA file switching (#447) ──
     *
     * Nav-tree clicks fetch /api/source and re-render through the already-warm
     * Pyodide runtime instead of doing a full page load (which would re-boot
     * it).  The URL scheme is unchanged (?path=, via history.pushState), and
     * every failure path falls back to the plain full-page /view navigation,
     * so the server-side render stays the no-JS / degraded fallback.
     *
     * The DOM-free decision/derivation logic lives in static/nav_logic.js so
     * it can be unit-tested directly (test_spa_nav.js).
     */

    var navLogic = window.docReviewNavLogic;
    var sourceBody = document.querySelector("#source tbody");
    var navSeq = 0;  // guards against a slow response clobbering a newer one

    /* A renderer is only "warm" once it can do everything a swap needs: render
     * blocks AND build the row/TOC/header specs (the Python builders, #451).
     * Anything less falls back to a full-page /view. */
    function warmRenderer() {
        var r = window.docReviewRenderer;
        if (!r) return null;
        var needed = [
            "renderBlocks", "sourceRowSpecs", "tocItemSpecs", "headerFields",
            "presentationSpecs",
        ];
        for (var i = 0; i < needed.length; i++) {
            if (typeof r[needed[i]] !== "function") return null;
        }
        return r;
    }

    function setLineAttrs(el, spec) {
        el.setAttribute("data-line-start", spec.startLine);
        el.setAttribute("data-line-end", spec.endLine);
    }

    function buildSourceRows(renderer, blocks) {
        var specs = renderer.sourceRowSpecs(blocks);
        var frag = document.createDocumentFragment();
        for (var i = 0; i < specs.length; i++) {
            var spec = specs[i];

            var tr = document.createElement("tr");
            tr.id = spec.id;
            tr.className = "source-line";
            setLineAttrs(tr, spec);

            var num = document.createElement("td");
            num.className = "line-num";
            setLineAttrs(num, spec);
            num.textContent = spec.label;
            tr.appendChild(num);

            var content = document.createElement("td");
            content.className = "line-content";
            setLineAttrs(content, spec);
            content.innerHTML = spec.html;
            tr.appendChild(content);

            var marker = document.createElement("td");
            marker.className = "line-marker";  // filled by drawRowComments
            tr.appendChild(marker);

            frag.appendChild(tr);
        }
        return frag;
    }

    function renderToc(renderer, toc) {
        if (!fileNav) return;
        var existing = fileNav.querySelector(".toc-section");
        if (existing) existing.remove();

        var specs = renderer.tocItemSpecs(toc);
        if (!specs.length) return;

        var section = document.createElement("div");
        section.className = "toc-section";
        var heading = document.createElement("div");
        heading.className = "toc-heading";
        heading.textContent = "Contents";
        section.appendChild(heading);

        var list = document.createElement("ul");
        list.className = "toc-list";
        for (var i = 0; i < specs.length; i++) {
            var li = document.createElement("li");
            li.className = specs[i].className;
            var a = document.createElement("a");
            a.href = specs[i].href;
            a.className = "toc-link";
            a.textContent = specs[i].text;
            li.appendChild(a);
            list.appendChild(li);
        }
        section.appendChild(list);
        fileNav.appendChild(section);
    }

    function updateNavActive() {
        var links = navTreeEl.querySelectorAll(".file-nav-link");
        for (var i = 0; i < links.length; i++) {
            var link = links[i];
            var active = link.getAttribute("data-path") === currentPath;
            link.classList.toggle("active", active);
            if (!active) continue;
            // Expand the ancestor directories of the newly active file.
            var parent = link.parentNode;
            while (parent && parent !== navTreeEl) {
                if (parent.tagName === "DETAILS") parent.open = true;
                parent = parent.parentNode;
            }
        }
    }

    function updateHeader(renderer, data) {
        var fields = renderer.headerFields(data);
        var title = document.querySelector(".file-header h1");
        if (title) {
            // Same shape as view.html: the folder links home (DR-14).
            title.textContent = "";
            if (fields.titleFolder) {
                var folder = document.createElement("a");
                folder.className = "title-folder";
                folder.href = "/";
                folder.title = "All files";
                folder.textContent = fields.titleFolder;
                title.appendChild(folder);
            }
            var name = document.createElement("span");
            name.className = "title-name";
            name.textContent = fields.titleName;
            title.appendChild(name);
        }
        var fidEl = document.querySelector(".file-header .file-id");
        if (fidEl) fidEl.textContent = fields.fileIdLabel;
        document.title = fields.documentTitle;
        var dl = document.getElementById("download-source");
        if (dl) dl.href = fields.downloadUrl;

        // Comments must be posted against the file now on screen, not the one
        // the page was originally served with.
        var tpl = formTpl.content;
        tpl.querySelector('[name="file_id"]').value = fields.formFileId;
        tpl.querySelector('[name="path"]').value = fields.formPath;
        tpl.querySelector('[name="version"]').value = data.version;
    }

    function setEmbeddedJson(id, value) {
        var el = document.getElementById(id);
        if (el) el.textContent = JSON.stringify(value);
    }

    /* The blocks on screen that read the same as `row`. */
    function likeRow(row) {
        var text = row.querySelector(".line-content").textContent;
        return Array.from(sourceBody.querySelectorAll("tr.source-line")).filter(function (r) {
            return r.querySelector(".line-content").textContent === text;
        });
    }

    /* A phone's panel, under the block it was opened on: `old`, copy number `copy`
     * of that text.  If it was edited, under the one that has its line now. */
    function putPanelBack(panel, old, copy) {
        var box = panel.querySelector(".block-cards");
        var line = Number(box.getAttribute("data-line"));
        var rows = Array.from(sourceBody.querySelectorAll("tr.source-line"));
        var row = likeRow(old)[copy] ||
            rows.filter(function (r) {
                return Number(r.getAttribute("data-line-start")) <= line;
            }).pop() || rows[0];
        if (row) {
            row.after(panel);
            box.setAttribute("data-line", row.getAttribute("data-line-start"));
        } else {
            sourceBody.appendChild(panel);
        }
    }

    function applyDocument(renderer, data, blocks) {
        // First, because it can fail, and then the page must be as it was.
        var rows = buildSourceRows(renderer, blocks);
        // A swap replaces the document under the deck; never present the
        // previous file's slides over the new one.
        if (presenting) exitPresentation();
        // Forms are about the file they were opened on.  The same file comes back
        // when its text changed, and then they stay (DR-41).
        var panel = null;
        var panelRow = null;
        var panelCopy = 0;
        if (data.path === currentPath) {
            panel = document.querySelector(".inline-comments");
        } else {
            [newCommentEl, listEl, detachedEl].forEach(function (el) { el.innerHTML = ""; });
        }
        currentPath = data.path;
        currentBlocks = blocks;
        deckSpecs = null;  // the new file is a different deck (or none)
        updateHeader(renderer, data);
        hideCommentButton();
        if (panel) {
            panelRow = document.getElementById(
                "L" + panel.querySelector(".block-cards").getAttribute("data-line")
            );
            panelCopy = likeRow(panelRow).indexOf(panelRow);
        }
        sourceBody.innerHTML = "";
        sourceBody.appendChild(rows);
        if (panel) putPanelBack(panel, panelRow, panelCopy);
        applyComments(data);
        renderToc(renderer, data.toc);
        updateNavActive();
        setEmbeddedJson("current-path-data", currentPath);
        setEmbeddedJson("source-data", data.source);
        refreshPresentToggle();
    }

    /* Restore the "#L42" line anchor after a swap (Back/Forward onto a deep
     * link), otherwise start at the top of the new document. */
    function restoreScroll() {
        var anchorId = navLogic.lineAnchorId(window.location.hash);
        var target = anchorId ? document.getElementById(anchorId) : null;
        if (target) {
            target.scrollIntoView();
        } else {
            window.scrollTo(0, 0);
        }
    }

    /* Returns true when a soft swap was started (the caller then suppresses
     * the default navigation), false when soft navigation is impossible. */
    function softNavigate(path, push) {
        var renderer = warmRenderer();
        if (!renderer || !sourceBody) return false;

        var seq = ++navSeq;
        fetch(navLogic.apiSourceUrl(path), {
            headers: { Accept: "application/json" },
        })
            .then(function (resp) {
                if (!resp.ok) throw new Error("HTTP " + resp.status);
                return resp.json();
            })
            .then(function (data) {
                if (seq !== navSeq) return;  // superseded by a later click
                // data.path, not currentPath: applyDocument has not run yet,
                // so currentPath still names the file being navigated away
                // from, and every relative link would resolve in its directory.
                applyDocument(
                    renderer, data, renderer.renderBlocks(data.source, data.path)
                );
                if (push) {
                    history.pushState(
                        { path: path }, "", navLogic.viewUrl(path)
                    );
                }
                restoreScroll();
                if (typeof renderer.initMermaid === "function") {
                    renderer.initMermaid();
                }
            })
            .catch(function (err) {
                if (seq !== navSeq) return;
                console.warn("Soft navigation failed, falling back:", err);
                if (push) {
                    window.location.href = navLogic.viewUrl(path);
                } else {
                    window.location.reload();
                }
            });
        return true;
    }

    if (navLogic) {
        document.addEventListener("click", function (e) {
            var link = e.target.closest && e.target.closest("a.file-nav-link");
            if (!link) return;
            var path = link.getAttribute("data-path");
            if (!navLogic.shouldIntercept(e, path, currentPath, warmRenderer())) {
                return;  // plain href → full-page /view navigation
            }
            if (softNavigate(path, true)) e.preventDefault();
        });

        window.addEventListener("popstate", function (e) {
            var path = (e.state && e.state.path) || getPath();
            var action = navLogic.popstateAction(
                path, currentPath, warmRenderer()
            );
            if (action === "ignore") return;  // hash-only change: keep the DOM
            if (action === "soft" && softNavigate(path, false)) return;
            window.location.reload();
        });
    }

    /* ── Marp presentation mode (#452) ──
     *
     * Strictly read-only: the comment UI is unmounted while presenting and
     * restored, with every comment still on its original block, on the way
     * back.  That holds because a slide is only a *grouping* of the same row
     * specs review mode renders (view_specs.slide_specs) — the blocks keep
     * their token.map line ranges and their id="L{start}" anchors in both
     * modes, so nothing re-anchors.
     *
     * The toggle is pure client-side: the review DOM is hidden, not destroyed,
     * and Pyodide is never re-booted.
     */

    var presentBtn = document.getElementById("present-toggle");
    var viewLayout = document.querySelector(".view-layout");
    var currentBlocks = null;   // blocks for the file on screen
    var deckSpecs = null;       // cached presentation_specs for that file
    var deckEl = null;
    var slideIndex = 0;
    var deckFullscreen = false; // did requestFullscreen() actually take?
    var detachStageFit = null;  // undoes attachStageFit's resize listener

    /* The deck DOM itself is built by static/deck_dom.js, shared with the
     * standalone presentation page on ChaosEternal.github.io (MS-619).  Its
     * on-screen controls hand back the SAME action strings
     * navLogic.presentationAction() produces for keys, so both input routes end
     * in the one dispatcher below. */
    var deckDom = window.docReviewDeck;

    function documentSource() {
        var el = document.getElementById("source-data");
        return el ? JSON.parse(el.textContent) : "";
    }

    /* Slide specs for the file on screen, built once per document.  The blocks
     * are reused from the last render when we have them, so a toggle costs no
     * markdown re-parse and — crucially — no Pyodide re-boot. */
    function presentationSpecs(renderer) {
        if (deckSpecs) return deckSpecs;
        var source = documentSource();
        if (!currentBlocks) {
            currentBlocks = renderer.renderBlocks(source, currentPath);
        }
        deckSpecs = renderer.presentationSpecs(currentBlocks, source);
        return deckSpecs;
    }

    function refreshPresentToggle() {
        if (!presentBtn) return;
        var renderer = warmRenderer();
        var specs = null;
        if (renderer) {
            try {
                specs = presentationSpecs(renderer);
            } catch (err) {
                console.warn("Presentation mode unavailable:", err);
            }
        }
        presentBtn.hidden = !(specs && specs.available);
    }

    /* A control press resolves through navLogic and lands in the same
     * dispatcher the keys do.  deck_dom.js hands back the raw action string
     * off the button; turning it into a presentation action stays here, so the
     * static page can route the same press differently. */
    function onControlAction(action) {
        applyPresentationAction(navLogic.presentationControlAction(action));
    }

    function showSlide(index) {
        if (!deckEl) return;
        var sections = deckEl.querySelectorAll(".slide");
        slideIndex = navLogic.clampSlide(index, sections.length);
        for (var i = 0; i < sections.length; i++) {
            sections[i].hidden = i !== slideIndex;
        }
        window.scrollTo(0, 0);
    }

    /* The ONE place a presentation action is carried out.  The keyboard
     * handler and the on-screen controls both funnel through here, so the two
     * input routes cannot drift into separate navigation paths.  Bounds are
     * clampSlide's job, not this function's. */
    function applyPresentationAction(action) {
        if (action === "exit") exitPresentation();
        else if (action === "next") showSlide(slideIndex + 1);
        else if (action === "prev") showSlide(slideIndex - 1);
        // Anything else — null, or an action added to nav_logic without a
        // branch here — is a no-op.  A trailing `else` would instead make a
        // new action silently navigate backwards.
    }

    function fullscreenElement() {
        return document.fullscreenElement || document.webkitFullscreenElement || null;
    }

    /* Real full screen (#455): `position: fixed` covers the viewport but not
     * the browser chrome.  Strictly an enhancement — requestFullscreen() can
     * reject (denied, not from a user gesture) or be missing entirely (iOS
     * Safari has no element fullscreen), and every one of those paths must
     * leave the fixed overlay presenting normally rather than throw. */
    function requestDeckFullscreen(el) {
        deckFullscreen = false;
        var request = el.requestFullscreen || el.webkitRequestFullscreen;
        if (!request) return;
        var result;
        try {
            result = request.call(el);
        } catch (err) {
            console.warn("Fullscreen unavailable, presenting as an overlay:", err);
            return;
        }
        if (!result || typeof result.then !== "function") {
            deckFullscreen = true;  // legacy, non-promise API
            return;
        }
        result.then(function () {
            // A resolve that lands after the deck is gone must not flag a
            // presentation that already ended.
            deckFullscreen = deckEl === el;
        }).catch(function (err) {
            deckFullscreen = false;
            console.warn("Fullscreen unavailable, presenting as an overlay:", err);
        });
    }

    function releaseDeckFullscreen() {
        // Cleared first: the fullscreenchange this triggers is our own doing,
        // not the browser dropping us out from under the deck.
        deckFullscreen = false;
        var release = document.exitFullscreen || document.webkitExitFullscreen;
        // Gated on the DOM, not on the flag: a request still in flight has not
        // set the flag yet, and skipping the release would strand the browser
        // in fullscreen with no deck in it.
        if (!release || fullscreenElement() !== deckEl) return;
        try {
            var result = release.call(document);
            if (result && typeof result.catch === "function") {
                result.catch(function () { /* already out */ });
            }
        } catch (err) { /* already out */ }
    }

    function onFullscreenChange() {
        applyPresentationAction(navLogic.fullscreenChangeAction(
            presenting, deckFullscreen, fullscreenElement()
        ));
    }

    function enterPresentation() {
        var renderer = warmRenderer();
        if (!renderer || presenting) return;
        var specs = presentationSpecs(renderer);
        if (!specs || !specs.slides.length) return;

        // Unmount the comment UI — presenting is read-only, so it must not be
        // reachable, not merely invisible.
        hideCommentButton();
        document.querySelectorAll(".inline-comments").forEach(function (el) {
            el.remove();
        });
        newCommentEl.innerHTML = "";

        deckEl = deckDom.buildDeck(document, specs, onControlAction);
        // The review DOM is hidden, never destroyed: coming back is a re-show,
        // with every comment still attached to its block.
        if (viewLayout) viewLayout.hidden = true;
        document.body.classList.add("presenting");
        document.body.appendChild(deckEl);
        detachStageFit = deckDom.attachStageFit(deckEl, window);
        presentBtn.classList.add("active");
        showSlide(0);
        deckEl.focus();
        // The deck carries the same un-rendered `<div class="mermaid">` the
        // review rows do, so it needs a render pass of its own (MS-605).  Pass
        // the deck rather than letting the root default to the document: the
        // review DOM is hidden, not destroyed, and its already-rendered
        // containers hold SVG whose textContent is not diagram source.
        if (typeof renderer.initMermaid === "function") renderer.initMermaid(deckEl);
        // Last, and only after the deck is on screen: the request must come
        // from the click that got us here, and it must not be able to stop the
        // deck from being shown.
        requestDeckFullscreen(deckEl);
    }

    function exitPresentation() {
        if (!presenting && !deckEl) return;
        releaseDeckFullscreen();
        if (detachStageFit) {
            detachStageFit();
            detachStageFit = null;
        }
        if (deckEl) {
            deckEl.remove();
            deckEl = null;
        }
        if (viewLayout) viewLayout.hidden = false;
        document.body.classList.remove("presenting");
        if (presentBtn) presentBtn.classList.remove("active");
        presenting = false;
    }

    // deckDom joins the gate: without it there is no deck to build, and
    // offering a Present button that throws on click is worse than not
    // offering one.
    if (presentBtn && navLogic && deckDom) {
        presentBtn.addEventListener("click", function () {
            if (presenting) {
                exitPresentation();
            } else {
                enterPresentation();
                presenting = !!deckEl;
            }
        });

        document.addEventListener("keydown", function (e) {
            if (!presenting) return;
            var action = navLogic.presentationAction(e.key);
            if (!action) return;
            e.preventDefault();
            applyPresentationAction(action);
        });

        // The browser can drop us out of fullscreen by its own gesture (Esc,
        // system chrome).  Leaving the deck up but un-fullscreened would be a
        // half-state, so treat it as leaving presentation mode.
        document.addEventListener("fullscreenchange", onFullscreenChange);
        document.addEventListener("webkitfullscreenchange", onFullscreenChange);

        // The Present button only makes sense once the Python builders are
        // reachable, which is when the Pyodide runtime finishes warming.
        document.addEventListener("docreview:renderer-ready", refreshPresentToggle);
    }
})();
