#!/usr/bin/env node
/**
 * Tests for static/comment_pane.js, the list in the Comments pane (DR-40).
 * Loads the module the browser runs; test_pane_browser.py drives the page.
 *
 * Exit 0 = all pass, exit 1 = failure (message on stderr).
 */
"use strict";

var assert = require("assert");
var fs = require("fs");
var path = require("path");
var vm = require("vm");

var FILE = path.join(__dirname, "static", "comment_pane.js");
var pane = require(FILE);
var visibleComments = require(path.join(__dirname, "static", "resolved_switch.js"))
    .visibleComments;

function c(id, resolved) { return { id: id, depth: 0, resolved: resolved }; }

function list(byBlock, showResolved, detached) {
    return pane.listHtml(byBlock, {
        visible: function (comments) { return visibleComments(comments, showResolved); },
        endOf: function (line) { return { 9: 12 }[line] || line; },
        cardHtml: function (comment) { return "<" + comment.id + ">"; },
        detached: detached,
    });
}

/* What a reader sees of it: headings and cards, in order. */
function shape(html) {
    return (html.match(/<h3>[^<]*|<\d+>/g) || []).join(" ").replace(/<h3>/g, "");
}

// Every open comment of the document, by block, in document order: 9 before 11.
var doc = { 11: [c(4, 0)], 9: [c(2, 0), c(3, 1)], 3: [c(1, 1)] };
assert.strictEqual(shape(list(doc, false, 0)), "Lines 9-12 <2> Line 11 <4>");
assert.strictEqual(shape(list(doc, true, 0)),
    "Line 3 <1> Lines 9-12 <2> <3> Line 11 <4>");

// Each block's cards are in a box that names its line.
assert.ok(list(doc, false, 0).includes(
    '<div class="block-cards" data-line="9"><2></div>'));

// Nothing to show says what to do.
var empty = '<p class="sidebar-hint">No open comments. Select text to comment on it.</p>';
assert.strictEqual(list({}, false, 0), empty);
assert.strictEqual(list({ 3: [c(1, 1)] }, false, 0), empty);

// The detached ones are named last, and they are open comments too.
assert.strictEqual(list({}, false, 1),
    '<p class="sidebar-hint"><a href="#detached-comments">1 detached comment ' +
    "above the document</a></p>");
var both = list(doc, false, 2);
assert.ok(both.endsWith("2 detached comments above the document</a></p>"));
assert.strictEqual(shape(both), "Lines 9-12 <2> Line 11 <4>");

// In a page: no `module`, and app.js reads the module off `window`.
var win = { window: {} };
vm.runInNewContext(fs.readFileSync(FILE, "utf8"), win);
assert.strictEqual(win.window.docReviewPane.lineLabel(3, 5), "Lines 3-5");

console.log("ok");
