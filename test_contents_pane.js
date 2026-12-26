#!/usr/bin/env node
/**
 * Behavioral test for hiding the Contents pane (DR-23).
 *
 * Loads the *real* module the browser runs (static/contents_pane.js), like
 * test_theme.js, and drives install() against a fake window.
 *
 * Exit 0 = all pass, exit 1 = failure (message on stderr).
 */
"use strict";

var fs = require("fs");
var path = require("path");
var vm = require("vm");
var pane = require(path.join(__dirname, "static", "contents_pane.js"));

var KEY = "doc-review-contents";
var failures = [];

function assert(label, actual, expected) {
    if (actual !== expected) {
        failures.push(label + ": expected " + expected + ", got " + actual);
    }
}

/* ── Fakes ── */

function element() {
    var classes = {};
    return {
        attributes: {},
        listeners: {},
        textContent: "",
        setAttribute: function (n, v) { this.attributes[n] = String(v); },
        addEventListener: function (type, fn) { this.listeners[type] = fn; },
        classList: {
            contains: function (c) { return !!classes[c]; },
            toggle: function (c, force) {
                classes[c] = force === undefined ? !classes[c] : !!force;
                return classes[c];
            },
        },
    };
}

function storage(initial) {
    var data = {};
    if (initial !== undefined) data[KEY] = initial;
    return {
        data: data,
        getItem: function (k) { return k in data ? data[k] : null; },
        setItem: function (k, v) { data[k] = String(v); },
    };
}

// Private browsing in some engines: the property exists and every call throws.
var throwingStorage = {
    getItem: function () { throw new Error("SecurityError"); },
    setItem: function () { throw new Error("QuotaExceededError"); },
};

function load(opts) {
    var install = opts.install || pane.install;
    var els = {
        "file-nav": element(),
        "nav-col-handle": element(),
        "nav-col-toggle": element(),
    };
    var mq = {
        matches: !!opts.narrow,
        addEventListener: function (type, fn) { if (type === "change") this.listener = fn; },
        flip: function (to) { this.matches = to; this.listener({ matches: to }); },
    };
    install({
        localStorage: opts.storage,
        matchMedia: function (q) {
            assert("media query is the phone breakpoint", q, "(max-width: 768px)");
            return mq;
        },
        document: { getElementById: function (id) { return els[id] || null; } },
    });
    return {
        mq: mq,
        nav: els["file-nav"],
        handle: els["nav-col-handle"],
        button: els["nav-col-toggle"],
        hidden: function () { return els["file-nav"].classList.contains("col-hidden"); },
        open: function () { return els["file-nav"].classList.contains("open"); },
        lit: function () { return els["nav-col-toggle"].classList.contains("active"); },
    };
}

/* ── Desktop ── */

// 1. With nothing stored the pane shows, and the handle offers to hide it.
(function () {
    var s = storage();
    var p = load({ storage: s });
    assert("default: pane shows", p.hidden(), false);
    assert("default: header button is lit", p.lit(), true);
    assert("default: handle points left", p.handle.textContent, "«");
    assert("default: handle says hide", p.handle.attributes["aria-label"], "Hide Contents");
    assert("default: tooltip says hide", p.handle.attributes.title, "Hide Contents");
    assert("default: nothing written", s.data[KEY], undefined);
})();

// 2. The handle hides the pane, and shows it again.
(function () {
    var s = storage();
    var p = load({ storage: s });
    p.handle.listeners.click();
    assert("hide: pane hidden", p.hidden(), true);
    assert("hide: header button follows", p.lit(), false);
    assert("hide: handle points right", p.handle.textContent, "»");
    assert("hide: handle says show", p.handle.attributes["aria-label"], "Show Contents");
    assert("hide: tooltip says show", p.handle.attributes.title, "Show Contents");
    assert("hide: remembered", s.data[KEY], "hidden");
    p.handle.listeners.click();
    assert("show: pane back", p.hidden(), false);
    assert("show: header button follows", p.lit(), true);
    assert("show: handle points left", p.handle.textContent, "«");
    assert("show: remembered", s.data[KEY], "shown");
})();

// 3. The header button is the same switch.
(function () {
    var s = storage();
    var p = load({ storage: s });
    p.button.listeners.click();
    assert("header: pane hidden", p.hidden(), true);
    assert("header: handle follows", p.handle.textContent, "»");
    assert("header: remembered", s.data[KEY], "hidden");
})();

// 4. The next page load starts where the last one stopped.
(function () {
    var s = storage();
    load({ storage: s }).handle.listeners.click();
    var p = load({ storage: s });
    assert("reload: still hidden", p.hidden(), true);
    assert("reload: header button unlit", p.lit(), false);
    assert("reload: handle offers to show", p.handle.textContent, "»");
    assert("stored shown: pane shows", load({ storage: storage("shown") }).hidden(), false);
    assert("stored junk: pane shows", load({ storage: storage("purple") }).hidden(), false);
})();

// 5. Storage that throws, or is absent, costs the memory and not the switch.
[throwingStorage, undefined].forEach(function (s, i) {
    var p = load({ storage: s });
    assert("no storage " + i + ": pane shows", p.hidden(), false);
    p.handle.listeners.click();
    assert("no storage " + i + ": still hides", p.hidden(), true);
});

/* ── Phone ── */

// 6. A phone starts closed in CSS and the header button opens it.  That is a
//    look at the Contents, not a choice about the desktop pane.
(function () {
    var s = storage();
    var p = load({ storage: s, narrow: true });
    assert("phone: button unlit", p.lit(), false);
    p.button.listeners.click();
    assert("phone: opens", p.open(), true);
    assert("phone: button lit", p.lit(), true);
    assert("phone: pane not hidden for desktop", p.hidden(), false);
    assert("phone: nothing written", s.data[KEY], undefined);
    p.button.listeners.click();
    assert("phone: closes", p.open(), false);
})();

// 7. Crossing the breakpoint relights the button for the new layout.
(function () {
    var p = load({ storage: storage(), narrow: true });
    p.mq.flip(false);
    assert("widen: pane shows, button lit", p.lit(), true);
    p.mq.flip(true);
    assert("narrow: closed, button unlit", p.lit(), false);
})();

/* ── Browser entry ── */

// 8. A browser has no `module`, so the script installs itself on the window.
(function () {
    var src = fs.readFileSync(
        path.join(__dirname, "static", "contents_pane.js"), "utf8"
    );
    var p = load({
        storage: storage("hidden"),
        install: function (win) { vm.runInNewContext(src, { window: win }); },
    });
    assert("browser: applies the stored choice", p.hidden(), true);
    p.handle.listeners.click();
    assert("browser: handle works", p.hidden(), false);
})();

if (failures.length) {
    console.error("FAIL\n  " + failures.join("\n  "));
    process.exit(1);
}
console.log("PASS contents pane");
