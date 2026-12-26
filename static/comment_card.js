/* doc-review — the markup of a comment, and of the detached section (DR-26).
 *
 * Strings in, strings out, so test_comment_card.js can `require()` the code the
 * browser runs.  app.js consumes it as `window.docReviewCard` and owns the DOM.
 */
(function (root) {
    "use strict";

    var ENTITIES = {
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    };

    function escapeHtml(s) {
        return String(s).replace(/[&<>"']/g, function (ch) { return ENTITIES[ch]; });
    }

    /* A form that posts to `action` for the file at `path`. */
    function actionForm(id, action, label, path) {
        return '<form method="post" action="/comment/' + id + "/" + action +
            '" style="display:inline">' +
            '<input type="hidden" name="path" value="' + escapeHtml(path) + '">' +
            '<button type="submit">' + label + "</button></form>";
    }

    function anchorTextHtml(text) {
        return text
            ? '<pre class="anchor-text">' + escapeHtml(text) + "</pre>"
            : '<p class="anchor-text">The original text was not recorded.</p>';
    }

    function commentCardHtml(c, path) {
        var cls = "comment-card" + (c.resolved ? " resolved" : "");
        // Indent by the depth the server resolved, not by parent_id (#465
        // Phase 2): a reply whose root is not in *this* list — a parent on
        // another file, or one that detached — comes back at depth 0, because
        // indenting it under nothing would claim a thread that is not on
        // screen.  The badge below still says it is a reply.
        if (c.depth) cls += " reply";
        var html = '<div class="' + cls + '"><div class="comment-meta">';
        if (c.parent_id) html += '<span class="reply-badge">reply</span> ';
        if (c.edited) html += '<span class="edited-badge">edited</span> ';
        html += "<strong>" + escapeHtml(c.author) + "</strong> &middot; ";
        if (!c.detached) {
            html += "L" + c.line_start +
                (c.line_end !== c.line_start ? "-" + c.line_end : "") + " &middot; ";
        }
        html += escapeHtml(c.created_at.slice(0, 16)) +
            (c.resolved ? " &middot; <em>resolved</em>" : "") + "</div>";
        if (c.edited) {
            // DR-27: the block was found by its old text, and reads differently now.
            html += anchorTextHtml(c.anchor_text);
        }
        if (c.quote) {
            // DR-7: the span this comment is about, not just its block.
            html += '<blockquote class="comment-quote-text">' +
                escapeHtml(c.quote) + "</blockquote>";
        }
        html += '<div class="comment-body">' + escapeHtml(c.body) + "</div>";
        html += '<div class="comment-actions">';
        if (c.detached) {
            // An attached comment is answered by clicking its block.
            html += '<button type="button" class="reply-btn" data-comment-id="' +
                c.id + '">Reply</button>';
        }
        html += c.resolved
            ? actionForm(c.id, "unresolve", "Unresolve", path)
            : actionForm(c.id, "resolve", "Resolve", path);
        return html + "</div></div>";
    }

    /* The server orders the list by thread: a root, then its replies. */
    function threadsOf(comments) {
        var threads = [];
        for (var i = 0; i < comments.length; i++) {
            if (!comments[i].depth || !threads.length) threads.push([]);
            threads[threads.length - 1].push(comments[i]);
        }
        return threads;
    }

    /* The text a thread was about, then its cards.  A reply written after the
     * block was edited is about the later wording, so it shows that too. */
    function threadHtml(thread, path) {
        var html = '<div class="detached-thread">';
        for (var i = 0; i < thread.length; i++) {
            if (!i || thread[i].anchor_text !== thread[i - 1].anchor_text) {
                html += anchorTextHtml(thread[i].anchor_text);
            }
            html += commentCardHtml(thread[i], path);
        }
        return html + "</div>";
    }

    function countOf(threads) {
        return threads.reduce(function (n, thread) { return n + thread.length; }, 0);
    }

    /* The section above the document, or "" when no comment is detached.
     * Threads with nothing left open fold away, so an old review does not push
     * the document down the page. */
    function detachedSectionHtml(comments, path) {
        if (!comments || !comments.length) return "";
        var threads = threadsOf(comments);
        var isOpen = function (thread) {
            return thread.some(function (c) { return !c.resolved; });
        };
        var open = threads.filter(isOpen);
        var settled = threads.filter(function (thread) { return !isOpen(thread); });
        var render = function (thread) { return threadHtml(thread, path); };

        var html = '<details class="detached-section"' + (open.length ? " open" : "") +
            "><summary>" + comments.length + " detached comment" +
            (comments.length === 1 ? "" : "s") + "</summary>" +
            '<p class="sidebar-hint">These comments match no part of the document ' +
            "as it is now. The text each was written about is shown above it.</p>" +
            open.map(render).join("");
        if (settled.length) {
            html += '<details class="detached-resolved"><summary>' +
                countOf(settled) + " resolved</summary>" +
                settled.map(render).join("") + "</details>";
        }
        return html + "</details>";
    }

    var api = {
        commentCardHtml: commentCardHtml,
        detachedSectionHtml: detachedSectionHtml,
    };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    } else {
        root.docReviewCard = api;
    }
})(typeof window !== "undefined" ? window : this);
