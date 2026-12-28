/* doc-review — posting comment forms without a page load (DR-41).
 *
 * The forms work on their own: with this script absent the browser posts them
 * and follows the redirect.  With it, the server answers with the comments of
 * the document instead, and app.js draws them.
 */
(function (root) {
    "use strict";

    // An expired login redirects to another site, which fetch() reports the same
    // way as no network at all.  The answer can also be lost after the change.
    var UNREACHABLE = "The server did not answer, so this may not be saved. Copy your " +
        "text, then reload the page. You may have to sign in again.";

    /* `onAnswer(data, form)` gets what the server says after a change, and the
     * form that asked for it. */
    function install(win, onAnswer) {
        var doc = win.document;
        var before = Promise.resolve();

        /* Take away the message in `form`. */
        function hush(form) {
            var old = form.querySelector(".form-error");
            if (old) old.remove();
        }

        /* Put `text` in `form`, where the reader can see it. */
        function say(form, text) {
            form = onScreen(form);
            hush(form);
            var message = doc.createElement("p");
            message.className = "form-error";
            message.setAttribute("role", "alert");
            message.textContent = text;
            form.appendChild(message);
        }

        function setBusy(form, busy) {
            form.querySelector("[type=submit]").disabled = busy;
            var text = form.querySelector("textarea");
            if (text) text.readOnly = busy;
        }

        function isShown(el) { return el.getClientRects().length > 0; }

        /* `form`, or what stands for it when it is not on screen.  An earlier
         * answer redraws a card, and its button with it.  A form with text goes
         * when another is opened in its place, or another file: it comes back in
         * a box of its own, and can be posted from there. */
        function onScreen(form) {
            if (isShown(form)) return form;
            var action = form.getAttribute("action");
            var drawnAgain = action !== "/comment" && Array.from(
                doc.querySelectorAll('form[action="' + action + '"]')
            ).find(isShown);
            if (drawnAgain) return drawnAgain;
            var box = doc.createElement("div");
            box.className = "unsent";
            box.appendChild(form);
            if (!form.querySelector(".cancel-btn")) {
                var close = doc.createElement("button");
                close.type = "button";
                close.className = "cancel-btn";
                close.textContent = "Close";
                box.appendChild(close);
            }
            box.addEventListener("click", function (e) {
                if (e.target.closest(".cancel-btn")) box.remove();
            });
            doc.body.appendChild(box);
            return form;
        }

        function send(form, body) {
            return win.fetch(form.getAttribute("action"), {
                method: "POST", body: body, headers: { Accept: "application/json" },
            }).then(function (resp) {
                return resp.ok ? resp.json().then(function (data) { return { data: data }; })
                    : { error: "Not saved: error " + resp.status + " from the server." };
            }).catch(function () {
                return { error: UNREACHABLE };
            }).then(function (result) {
                if (!result.error) {
                    // The form stays busy: what is in it is saved.
                    onAnswer(result.data, form);
                    return;
                }
                setBusy(form, false);
                say(form, result.error);
            });
        }

        doc.addEventListener("submit", function (e) {
            var form = e.target;
            if (!form.matches('form[action="/comment"], form[action^="/comment/"]')) return;
            e.preventDefault();
            if (form.querySelector("[type=submit]").disabled) return;  // on its way
            var body = new win.URLSearchParams(new win.FormData(form));
            hush(form);
            setBusy(form, true);
            // One at a time: answers out of order would draw the older one last.
            before = before.then(function () { return send(form, body); })
                .catch(function (err) { win.console.error(err); });
        });

        return { say: say };
    }

    root.docReviewSend = { install: install };
})(window);
