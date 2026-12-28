/* doc-review — the Comments pane as a list of the whole document (DR-40).
 *
 * The comments on screen, by the block each is drawn on, in document order.
 * Strings out, so test_comment_pane.js can `require()` the code the browser runs.
 * app.js consumes it as `window.docReviewPane` and owns the DOM.
 */
(function (root) {
    "use strict";

    var EMPTY = "No open comments. Select text to comment on it.";

    function hint(html) {
        return '<p class="sidebar-hint">' + html + "</p>";
    }

    function lineLabel(start, end) {
        return start === end ? "Line " + start : "Lines " + start + "-" + end;
    }

    /* The cards of the block at `line`, in a box that knows its line: a reply
     * form says which block to come back to. */
    function cardsBoxHtml(line, comments, cardHtml) {
        return '<div class="block-cards" data-line="' + line + '">' +
            comments.map(cardHtml).join("") + "</div>";
    }

    /* The list.  `byBlock` has the comments of the document by the first line of
     * their block, and an object keeps such keys in order.  `page` says what is
     * on it: `visible(comments)` are the ones on screen, `endOf(line)` is the
     * last line of a block, `cardHtml(comment)` draws one, and `detached` is how
     * many are in the section above the document. */
    function listHtml(byBlock, page) {
        var html = Object.keys(byBlock).map(function (key) {
            var line = Number(key);
            var comments = page.visible(byBlock[key]);
            if (!comments.length) return "";
            return '<section class="comment-group"><h3>' +
                lineLabel(line, page.endOf(line)) + "</h3>" +
                cardsBoxHtml(line, comments, page.cardHtml) + "</section>";
        }).join("");
        if (page.detached) {
            html += hint('<a href="#detached-comments">' + page.detached +
                " detached comment" + (page.detached === 1 ? "" : "s") +
                " above the document</a>");
        }
        return html || hint(EMPTY);
    }

    var api = {
        lineLabel: lineLabel, cardsBoxHtml: cardsBoxHtml, listHtml: listHtml,
    };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    } else {
        root.docReviewPane = api;
    }
})(typeof window !== "undefined" ? window : this);
