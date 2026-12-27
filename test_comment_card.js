#!/usr/bin/env node
/**
 * Tests for static/comment_card.js, the markup of one comment and of the
 * detached section (DR-26).  Loads the module the browser runs.
 *
 * Exit 0 = all pass, exit 1 = failure (message on stderr).
 */
"use strict";

var path = require("path");
var card = require(path.join(__dirname, "static", "comment_card.js"));

var failures = [];

function assert(label, actual, expected) {
    if (actual !== expected) {
        failures.push(label + ": expected " + expected + ", got " + actual);
    }
}

function has(label, html, part) {
    if (html.indexOf(part) === -1) failures.push(label + ": no " + part + " in " + html);
}

function lacks(label, html, part) {
    if (html.indexOf(part) !== -1) failures.push(label + ": " + part + " in " + html);
}

function count(html, part) {
    return html.split(part).length - 1;
}

function comment(over) {
    var base = {
        id: 7, author: "chaos", body: "why?", quote: null, parent_id: null,
        line_start: 5, line_end: 5, created_at: "2026-12-27T01:02:03+00:00",
        resolved: 0, detached: false, depth: 0, anchor_text: "the block",
    };
    for (var k in over) base[k] = over[k];
    return base;
}

function detached(over) {
    var c = comment({ detached: true, line_start: null, line_end: null });
    for (var k in over) c[k] = over[k];
    return c;
}

// ── One card ──

var html = card.commentCardHtml(comment({}), "a.md");
has("author and line", html, "<strong>chaos</strong> &middot; L5 &middot; 2026-12-27T01:02<");
has("resolve posts the path", html,
    'action="/comment/7/resolve" style="display:inline">' +
    '<input type="hidden" name="path" value="a.md">');
has("every card can be answered", html,
    '<button type="button" class="reply-btn" data-comment-id="7">Reply</button>');
lacks("a placed card does not repeat its block", html, "the block");
lacks("a root has no reply badge", html, "reply-badge");
lacks("a root is not indented", html, "comment-card reply");

has("a range", card.commentCardHtml(comment({ line_end: 7 }), "a.md"), "L5-7");
html = card.commentCardHtml(comment({ parent_id: 3, depth: 1 }), "a.md");
has("reply badge", html, "reply-badge");
has("reply indent", html, "comment-card reply");
// Its root is not on screen, so the server put it at depth 0.
html = card.commentCardHtml(comment({ parent_id: 3, depth: 0 }), "a.md");
has("a stray reply keeps its badge", html, "reply-badge");
lacks("a stray reply is not indented under nothing", html, "comment-card reply");
html = card.commentCardHtml(comment({ resolved: 1 }), "a.md");
has("a resolved card can be unresolved", html, "/comment/7/unresolve");
has("a resolved card says so", html, "<em>resolved</em>");
has("quote", card.commentCardHtml(comment({ quote: "a <b>" }), "a.md"),
    '<blockquote class="comment-quote-text">a &lt;b&gt;</blockquote>');

html = card.commentCardHtml(
    comment({ body: '<img src=x>&', author: "<i>" }), 'x"y.md'
);
has("body is escaped", html, "&lt;img src=x&gt;&amp;");
has("author is escaped", html, "<strong>&lt;i&gt;</strong>");
has("path is escaped inside its attribute", html, 'value="x&quot;y.md"');

html = card.commentCardHtml(detached({}), "a.md");
lacks("a detached card names no line", html, "L");
has("a detached card keeps author and time", html,
    "<strong>chaos</strong> &middot; 2026-12-27T01:02<");
has("a detached card can be answered", html,
    '<button type="button" class="reply-btn" data-comment-id="7">Reply</button>');

html = card.commentCardHtml(comment({ edited: true, anchor_text: "old <b>" }), "a.md");
has("an edited card says so", html, '<span class="edited-badge">edited</span>');
has("an edited card shows the old text", html, '<pre class="anchor-text">old &lt;b&gt;</pre>');
has("an edited card keeps its line", html, "L5 &middot; ");
lacks("an unedited card has no badge",
    card.commentCardHtml(comment({ edited: false }), "a.md"), "edited-badge");

function deleted(over) {
    var c = comment({ deleted: true, deleted_after: "ends <here>", anchor_text: "old <b>" });
    for (var k in over) c[k] = over[k];
    return c;
}

html = card.commentCardHtml(deleted({}), "a.md");
has("a card on deleted text says so", html, '<span class="edited-badge">deleted text</span>');
has("it says what the text came after", html,
    '<p class="deleted-after">deleted after: &ldquo;ends &lt;here&gt;&rdquo;</p>');
has("it shows the old text", html, '<pre class="anchor-text">old &lt;b&gt;</pre>');
has("it names no line, which would be another text's", html,
    "<strong>chaos</strong> &middot; 2026-12-27T01:02<");
has("it can be answered", html, 'class="reply-btn" data-comment-id="7"');
has("nothing is left before it",
    card.commentCardHtml(deleted({ deleted_after: null }), "a.md"),
    '<p class="deleted-after">no text before it is left</p>');
lacks("a placed card is not deleted text", card.commentCardHtml(comment({}), "a.md"), "deleted");

// ── The section ──

assert("nothing detached, no section", card.detachedSectionHtml([], "a.md"), "");
assert("a missing list, no section", card.detachedSectionHtml(undefined, "a.md"), "");

html = card.detachedSectionHtml([
    detached({ id: 1, anchor_text: "## Old <heading>" }),
    detached({ id: 2, parent_id: 1, depth: 1, anchor_text: "## Old <heading>" }),
    detached({ id: 3, anchor_text: "other text" }),
], "a.md");
has("the section starts open", html, '<details class="detached-section" open>');
has("the count is of comments", html, "3 detached comments");
assert("each thread shows its text once", count(html, "## Old &lt;heading&gt;"), 1);
assert("one text per thread", count(html, 'class="anchor-text"'), 2);
if (!(html.indexOf("## Old") < html.indexOf('data-comment-id="1"') &&
      html.indexOf('data-comment-id="1"') < html.indexOf('data-comment-id="2"') &&
      html.indexOf('data-comment-id="2"') < html.indexOf("other text") &&
      html.indexOf("other text") < html.indexOf('data-comment-id="3"'))) {
    failures.push("threads out of order: " + html);
}

// A reply written on another version of the block shows that version.
html = card.detachedSectionHtml([
    detached({ id: 1, anchor_text: "first wording" }),
    detached({ id: 2, parent_id: 1, depth: 1, anchor_text: "second wording" }),
], "a.md");
has("the reply's own text", html, "second wording");

has("singular", card.detachedSectionHtml([detached({})], "a.md"), "1 detached comment<");
has("no recorded text says so",
    card.detachedSectionHtml([detached({ anchor_text: null })], "a.md"),
    "The original text was not recorded.");

// Which comments show is the switch's business (DR-29), so a resolved one that
// gets here is drawn in its place, in an open section.
html = card.detachedSectionHtml([
    detached({ id: 1, resolved: 1, anchor_text: "settled" }),
    detached({ id: 2, anchor_text: "pending" }),
], "a.md");
assert("in the order given", html.indexOf("settled") < html.indexOf("pending"), true);
html = card.detachedSectionHtml([detached({ resolved: 1 })], "a.md");
has("shown resolved comments are not folded", html, '<details class="detached-section" open>');
assert("one disclosure", count(html, "<details"), 1);

// ── In a page: no `module`, and app.js reads the module off `window` ──

var page = { window: {} };
require("vm").runInNewContext(
    require("fs").readFileSync(path.join(__dirname, "static", "comment_card.js"), "utf8"),
    page
);
assert("exported to the page",
    typeof (page.window.docReviewCard || {}).detachedSectionHtml, "function");

if (failures.length) {
    console.error(failures.join("\n"));
    process.exit(1);
}
console.log("ok");
