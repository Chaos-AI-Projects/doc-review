#!/usr/bin/env node
/**
 * Tests for static/resolved_switch.js, which hides resolved comments (DR-29).
 * Loads the module the browser runs; test_resolved_browser.py drives the page.
 *
 * Exit 0 = all pass, exit 1 = failure (message on stderr).
 */
"use strict";

var assert = require("assert");
var fs = require("fs");
var path = require("path");
var vm = require("vm");

var FILE = path.join(__dirname, "static", "resolved_switch.js");
var KEY = "doc-review-resolved";
var mod = require(FILE);

/* ── Which comments show ── */

function c(id, depth, resolved) {
    return { id: id, depth: depth, resolved: resolved };
}

function shape(comments) {
    return comments.map(function (x) { return x.id + ":" + x.depth; }).join(" ");
}

var thread = [c(1, 0, 0), c(2, 1, 1), c(3, 1, 0), c(4, 0, 1), c(5, 0, 0)];
assert.strictEqual(shape(mod.visibleComments(thread, false)), "1:0 3:1 5:0");
assert.strictEqual(shape(mod.visibleComments(thread, true)), "1:0 2:1 3:1 4:0 5:0");

// Resolve is per comment, so an open reply outlives its resolved root.  The
// first one left heads the thread, because indenting it would claim a comment
// that is not on screen.
var headless = [c(1, 0, 0), c(2, 0, 1), c(3, 1, 0), c(4, 1, 0), c(5, 0, 1), c(6, 1, 0)];
assert.strictEqual(shape(mod.visibleComments(headless, false)), "1:0 3:0 4:1 6:0");
assert.strictEqual(headless[2].depth, 1, "the comment itself is not rewritten");
assert.strictEqual(
    shape(mod.visibleComments([c(1, 0, 1), c(2, 1, 1), c(3, 1, 0)], false)), "3:0");
assert.strictEqual(shape(mod.visibleComments([c(1, 1, 0)], false)), "1:0");
assert.deepStrictEqual(mod.visibleComments([c(1, 0, 1)], false), []);
assert.deepStrictEqual(mod.visibleComments(undefined, false), []);
assert.deepStrictEqual(mod.visibleComments(undefined, true), []);

/* ── The switch ── */

function storage(initial) {
    var data = {};
    if (initial !== undefined) data[KEY] = initial;
    return {
        data: data,
        getItem: function (k) { return k in data ? data[k] : null; },
        setItem: function (k, v) { data[k] = String(v); },
    };
}

var throwing = {
    getItem: function () { throw new Error("SecurityError"); },
    setItem: function () { throw new Error("QuotaExceededError"); },
};

function load(store, install) {
    var classes = {};
    var button = {
        hidden: true,
        textContent: "",
        attributes: {},
        setAttribute: function (n, v) { this.attributes[n] = v; },
        addEventListener: function (type, fn) { this[type] = fn; },
        classList: { toggle: function (name, on) { classes[name] = on; } },
    };
    var page = { button: button, classes: classes, redraws: 0 };
    page.control = (install || mod.install)({
        localStorage: store,
        document: { getElementById: function (id) {
            assert.strictEqual(id, "resolved-toggle");
            return button;
        } },
    }, function () {
        page.redraws += 1;
        page.sawWhileDrawing = page.control.visible([c(1, 0, 1)]).length;
    });
    return page;
}

// Hidden is the default, and nothing is stored until the reader chooses.
var store = storage();
var page = load(store);
assert.strictEqual(page.button.attributes["aria-pressed"], "false");
assert.strictEqual(page.classes.active, false);
assert.strictEqual(shape(page.control.visible(thread)), "1:0 3:1 5:0");
assert.deepStrictEqual(store.data, {});

// The count is of every resolved comment in the document, detached included.
page.control.setDocument({ "3": thread, "9": [c(6, 0, 0)] }, [c(7, 0, 1), c(8, 0, 0)]);
assert.strictEqual(page.button.textContent, "Show resolved (3)");
assert.strictEqual(page.button.hidden, false);
page.control.setDocument({ "3": [c(1, 0, 0)] }, []);
assert.strictEqual(page.button.hidden, true, "nothing resolved, no switch");
page.control.setDocument({}, [c(1, 0, 1)]);
assert.strictEqual(page.button.hidden, false);
page.control.setDocument({}, undefined);
assert.strictEqual(page.button.hidden, true);

// A click shows them, redraws with the new state, and is remembered.
page.button.click();
assert.strictEqual(page.button.attributes["aria-pressed"], "true");
assert.strictEqual(page.classes.active, true);
assert.strictEqual(page.redraws, 1);
assert.strictEqual(page.sawWhileDrawing, 1);
assert.strictEqual(store.data[KEY], "shown");
assert.strictEqual(load(store).control.visible(thread).length, 5);
page.button.click();
assert.strictEqual(page.button.attributes["aria-pressed"], "false");
assert.strictEqual(page.sawWhileDrawing, 0);
assert.strictEqual(store.data[KEY], "hidden");
assert.strictEqual(load(store).control.visible(thread).length, 3);
assert.strictEqual(load(storage("purple")).control.visible(thread).length, 3);

// Storage that throws, or is absent, costs the memory and not the switch.
[throwing, undefined].forEach(function (s) {
    var p = load(s);
    assert.strictEqual(p.control.visible(thread).length, 3);
    p.button.click();
    assert.strictEqual(p.control.visible(thread).length, 5);
});

// In a page: no `module`, and app.js reads the module off `window`.
var win = { window: {} };
vm.runInNewContext(fs.readFileSync(FILE, "utf8"), win);
page = load(storage("shown"), win.window.docReviewResolved.install);
assert.strictEqual(page.control.visible(thread).length, 5);

console.log("ok");
