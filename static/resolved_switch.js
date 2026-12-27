/* doc-review — hiding resolved comments (DR-29).
 *
 * A resolved comment leaves the page: its card, its block's tint and marker,
 * and its quote highlight.  "Show resolved (N)" in the header brings them
 * back.  The choice is kept in localStorage, like the Contents pane's.
 *
 * This module decides which comments show; app.js draws what it returns.
 * UMD-shaped like quote_mark.js, so test_resolved_switch.js can require() it.
 */
(function (root) {
    "use strict";

    var STORAGE_KEY = "doc-review-resolved";

    /* Storage can be absent, or throw on every call.  The switch still works
     * for this page then; it is just not remembered. */
    function readShown(win) {
        try { return win.localStorage.getItem(STORAGE_KEY) === "shown"; }
        catch (e) { return false; }
    }

    function writeShown(win, shown) {
        try { win.localStorage.setItem(STORAGE_KEY, shown ? "shown" : "hidden"); }
        catch (e) { /* this page only */ }
    }

    /* The comments of one list that are on screen.  Resolve is per comment, so
     * an open reply stays when its root is hidden.  The server orders a root
     * before its replies: the first comment left of a thread takes the root's
     * place, rather than being indented under a comment nobody can see. */
    function visibleComments(comments, showResolved) {
        if (showResolved) return comments || [];
        var out = [];
        var headed = false;
        (comments || []).forEach(function (c) {
            if (!c.depth) headed = false;
            if (c.resolved) return;
            out.push(headed ? c : Object.assign({}, c, { depth: 0 }));
            headed = true;
        });
        return out;
    }

    /* `redraw` runs after each change of the switch. */
    function install(win, redraw) {
        var button = win.document.getElementById("resolved-toggle");
        var shown = readShown(win);

        function draw() {
            button.classList.toggle("active", shown);
            button.setAttribute("aria-pressed", String(shown));
        }

        button.addEventListener("click", function () {
            shown = !shown;
            writeShown(win, shown);
            draw();
            redraw();
        });
        draw();

        return {
            visible: function (comments) { return visibleComments(comments, shown); },
            /* Count the resolved comments of the document now on screen. */
            setDocument: function (byBlock, detached) {
                var count = Object.values(byBlock).concat([detached || []])
                    .flat().filter(function (c) { return c.resolved; }).length;
                button.textContent = "Show resolved (" + count + ")";
                button.hidden = !count;
            },
        };
    }

    var api = { visibleComments: visibleComments, install: install };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    } else {
        root.docReviewResolved = api;
    }
})(typeof window !== "undefined" ? window : this);
