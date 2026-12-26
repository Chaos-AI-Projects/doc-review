/* doc-review — hiding the Contents pane (DR-23).
 *
 * Two controls work one switch: the handle on the pane's edge, which stays on
 * screen while the text scrolls, and the Contents button in the header.  The
 * choice is kept in localStorage, so the next page load starts with it.  A
 * soft swap keeps the pane element, and with it the class set here.
 *
 * On a phone the pane is closed by the stylesheet and the header button opens
 * it.  That is not stored, because it says nothing about the desktop pane.
 *
 * UMD-shaped like theme.js, so test_contents_pane.js can drive install().
 */
(function (root) {
    "use strict";

    var STORAGE_KEY = "doc-review-contents";

    /* Storage can be absent, or throw on every call.  The switch still works
     * for this page then; it is just not remembered. */
    function readHidden(win) {
        try { return win.localStorage.getItem(STORAGE_KEY) === "hidden"; }
        catch (e) { return false; }
    }

    function writeHidden(win, hidden) {
        try { win.localStorage.setItem(STORAGE_KEY, hidden ? "hidden" : "shown"); }
        catch (e) { /* this page only */ }
    }

    function install(win) {
        var nav = win.document.getElementById("file-nav");
        var handle = win.document.getElementById("nav-col-handle");
        var button = win.document.getElementById("nav-col-toggle");
        // Read per click, so a rotated phone keeps a working button.
        var narrow = win.matchMedia("(max-width: 768px)");

        function draw() {
            var hidden = nav.classList.contains("col-hidden");
            var label = hidden ? "Show Contents" : "Hide Contents";
            handle.textContent = hidden ? "»" : "«";
            handle.setAttribute("aria-label", label);
            handle.setAttribute("title", label);
            button.classList.toggle(
                "active", narrow.matches ? nav.classList.contains("open") : !hidden
            );
        }

        function toggle() {
            if (narrow.matches) {
                nav.classList.toggle("open");
            } else {
                writeHidden(win, nav.classList.toggle("col-hidden"));
            }
            draw();
        }

        nav.classList.toggle("col-hidden", readHidden(win));
        handle.addEventListener("click", toggle);
        button.addEventListener("click", toggle);
        narrow.addEventListener("change", draw);
        draw();
    }

    if (typeof module !== "undefined" && module.exports) {
        module.exports = { install: install };
    } else {
        install(root);
    }
})(typeof window !== "undefined" ? window : this);
