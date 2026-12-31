/* doc-review — the "Comment" button at the end of a selection (DR-36).
 *
 * Selecting text shows the button, and pressing it hands over what was selected.
 * What a selection holds is decided in quote_mark.js.  app.js consumes this as
 * `window.docReviewCommentButton`.
 */
(function (root) {
    "use strict";

    var MARGIN = 6;

    /* Put `button` below the character that ends the selection, inside the
     * window.  The browser's own menu on a phone is above the selection. */
    function place(button, end, win) {
        var range = win.document.createRange();
        range.setStart(end.node, end.offset - 1);
        range.setEnd(end.node, end.offset);
        var at = range.getBoundingClientRect();
        var page = win.document.documentElement;
        function inside(wanted, room) {
            return Math.max(MARGIN, Math.min(wanted, room - MARGIN));
        }
        button.style.left = win.scrollX +
            inside(at.right, page.clientWidth - button.offsetWidth) + "px";
        button.style.top = win.scrollY +
            inside(at.bottom + MARGIN, win.innerHeight - button.offsetHeight) + "px";
    }

    /* `partsOf(selection)` says what is selected, and `onComment(parts)` opens
     * the form.  Returns a function that hides the button. */
    function install(win, partsOf, onComment) {
        var doc = win.document;
        var button = doc.createElement("button");
        button.type = "button";
        button.className = "comment-here";
        button.textContent = "Comment";
        button.hidden = true;
        doc.body.appendChild(button);

        var parts = [];
        var pressed = false;   // a pointer went down on the button
        var dragging = false;  // the mouse is still selecting

        function hide() {
            parts = [];
            button.hidden = true;
        }

        function update() {
            var now = dragging ? [] : partsOf(win.getSelection());
            // A press can clear the selection before its click arrives, so what was
            // selected is kept until then.  A new selection always replaces it: not
            // every press that no click follows can be told from one that has a click.
            if (pressed && !now.length) return;
            parts = now;
            button.hidden = !parts.length;
            if (parts.length) place(button, parts[parts.length - 1].end, win);
        }

        // The button must not move while it is pressed, or the click misses it.
        function updateUnlessPressed() {
            if (!pressed) update();
        }

        doc.addEventListener("selectionchange", update);
        doc.addEventListener("pointerdown", function (e) {
            pressed = e.target === button;
            dragging = !pressed && e.pointerType === "mouse" && e.button === 0;
            updateUnlessPressed();
        });
        ["pointerup", "pointercancel"].forEach(function (type) {
            doc.addEventListener(type, function (e) {
                dragging = false;
                // No click follows a scroll, or a release somewhere else.
                if (type === "pointercancel" || e.target !== button) pressed = false;
                updateUnlessPressed();
            });
        });
        button.addEventListener("click", function () {
            var picked = parts;
            pressed = false;
            hide();
            if (picked.length) onComment(picked);
        });
        return hide;
    }

    root.docReviewCommentButton = { install: install };
})(window);
