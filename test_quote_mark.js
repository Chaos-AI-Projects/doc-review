#!/usr/bin/env node
/**
 * Behavioral test for selection-anchored comments (DR-7).
 *
 * Loads the real module the browser runs (static/quote_mark.js), following
 * test_spa_nav.js.  The matching rules are tested as plain data, and
 * markQuotes against a small DOM stub, since jsdom is not a dependency.
 *
 * Exit 0 = all pass, exit 1 = failure (message on stderr).
 */
"use strict";

var path = require("path");
var qm = require(path.join(__dirname, "static", "quote_mark.js"));

var failures = [];

function assertDeep(label, actual, expected) {
    var a = JSON.stringify(actual);
    var e = JSON.stringify(expected);
    if (a !== e) failures.push(label + ":\n      expected " + e + "\n      got      " + a);
}

/* ── quoteSegments: where a quote lands across a block's text nodes ── */

assertDeep("quote inside one text node",
    qm.quoteSegments(["The quick brown fox"], "quick brown"),
    [{ node: 0, start: 4, end: 15 }]);

// "a *b* c" renders as three text nodes; a selection across the <em> is one
// quote that must be wrapped piecewise, never by moving the <em>.
assertDeep("quote spanning an inline element",
    qm.quoteSegments(["one ", "two", " three"], "ne two th"),
    [
        { node: 0, start: 1, end: 4 },
        { node: 1, start: 0, end: 3 },
        { node: 2, start: 0, end: 3 },
    ]);

assertDeep("first occurrence only",
    qm.quoteSegments(["ab ab"], "ab"),
    [{ node: 0, start: 0, end: 2 }]);

assertDeep("text that changed since the comment: no mark",
    qm.quoteSegments(["The slow fox"], "quick"),
    []);

assertDeep("empty quote marks nothing",
    qm.quoteSegments(["anything"], ""),
    []);

assertDeep("null quote marks nothing",
    qm.quoteSegments(["anything"], null),
    []);

// The browser's Selection.toString() and the DOM's text disagree on runs of
// whitespace (a soft line break in a paragraph is "\n" in one, " " in the
// other), so whitespace runs match each other.
assertDeep("whitespace runs match across a line break",
    qm.quoteSegments(["first line\nsecond line"], "line second"),
    [{ node: 0, start: 6, end: 17 }]);

assertDeep("and across one in the quote",
    qm.quoteSegments(["first line second line"], "line\n second"),
    [{ node: 0, start: 6, end: 17 }]);

assertDeep("whitespace run spanning nodes",
    qm.quoteSegments(["end of one ", " start"], "one start"),
    [
        { node: 0, start: 7, end: 11 },
        { node: 1, start: 0, end: 6 },
    ]);

assertDeep("regex metacharacters are literal",
    qm.quoteSegments(["cost is $5 (approx.)"], "$5 (approx.)"),
    [{ node: 0, start: 8, end: 20 }]);

/* ── selectionAnchor: what the form sends for a selection (DR-36) ── */

function part(line, quote, text, before) {
    return { startLine: line, endLine: line + 1, quote: quote,
             text: text || quote, before: before || 0 };
}

assertDeep("a selection in one block says which copy it is",
    qm.selectionAnchor([part(3, "the", "the cat, the dog", 9)]),
    { startLine: 3, endLine: 4, quote: "the", occurrence: 1,
      quoteFirst: "", quoteLast: "" });

assertDeep("one across blocks reaches from the first to the last",
    qm.selectionAnchor([part(3, "the end"), part(5, "all of it"), part(9, "the start")]),
    { startLine: 3, endLine: 10, quote: "the end\n\nall of it\n\nthe start",
      occurrence: null, quoteFirst: "the end", quoteLast: "the start" });

assertDeep("the copy that is asked for",
    qm.quoteSegments(["ab ", "ab ab"], "ab", 2),
    [{ node: 1, start: 3, end: 5 }]);

assertDeep("copies that overlap are counted",
    qm.quoteSegments(["a a a"], "a a", 1),
    [{ node: 0, start: 2, end: 5 }]);

assertDeep("a copy that is not there: no mark",
    qm.quoteSegments(["ab ab"], "ab", 2),
    []);

// One pattern for this many words overflows V8's stack, and the error would
// stop app.js, so nobody could comment on the page any more.
var many = new Array(20001).join("word ");
assertDeep("a text of many words",
    qm.quoteSegments(["a ", many + "end"], many + "end"),
    [{ node: 1, start: 0, end: 100003 }]);

/* ── marksByLine: what each block highlights (DR-34) ── */

function M(line, text, copy, gap) {
    return { line: line, text: text, copy: copy || 0, gap: !!gap, comments: [7] };
}

/* A mark as the server sends it, and as marksByLine gives it to markQuotes. */
function sent(line, text, copy, gap) {
    return { line: line, text: text, copy: copy || 0, gap: !!gap };
}

function drawn(ids, line, text, copy, gap) {
    return Object.assign({ comments: ids }, sent(line, text, copy, gap));
}

assertDeep("marks go to the block they name, whichever block the card is on",
    qm.marksByLine([
        { id: 1, marks: [sent(3, "alpha"), sent(5, "beta")] },
        { id: 2, marks: [] },
        { id: 3, marks: [sent(3, "gamma", 1)] },
    ]),
    { 3: [drawn([1], 3, "alpha"), drawn([3], 3, "gamma", 1)], 5: [drawn([1], 5, "beta")] });

assertDeep("two comments on the same words, or at the same gap, draw one mark",
    qm.marksByLine([
        { id: 1, marks: [sent(3, "alpha")] }, { id: 2, marks: [sent(3, "alpha")] },
        { id: 3, marks: [sent(3, "alpha", 0, true)] },
        { id: 4, marks: [sent(3, "alpha", 0, true)] },
        { id: 5, marks: [sent(3, "alpha", 1)] },
    ]),
    { 3: [drawn([1, 2], 3, "alpha"), drawn([3, 4], 3, "alpha", 0, true),
          drawn([5], 3, "alpha", 1)] });

// The words of the second are inside the first, whichever was written first.
assertDeep("the longest text is drawn first",
    qm.marksByLine([
        { id: 1, marks: [sent(3, "beta")] },
        { id: 2, marks: [sent(3, "alpha beta gamma")] },
    ])[3].map(function (m) { return m.text; }),
    ["alpha beta gamma", "beta"]);

assertDeep("no comments", qm.marksByLine([]), {});

/* ── markQuotes: the DOM half, on a stub just deep enough to split text ──
 *
 * Elements and text nodes with the handful of APIs markQuotes calls.  The
 * markup mirrors what renderer.py emits, including the "\n" text nodes
 * markdown-it leaves between <li>, <tr> and <td> elements.
 */

function T(data) {
    return {
        nodeType: 3, data: data, parentNode: null,
        get parentElement() { return this.parentNode; },
        get length() { return this.data.length; },
        get nextSibling() {
            var kids = this.parentNode.childNodes;
            return kids[kids.indexOf(this) + 1] || null;
        },
        splitText: function (at) {
            var rest = T(this.data.slice(at));
            this.data = this.data.slice(0, at);
            var p = this.parentNode, i = p.childNodes.indexOf(this);
            p.childNodes.splice(i + 1, 0, rest);
            rest.parentNode = p;
            return rest;
        },
    };
}

function E(tag, className, kids) {
    var el = {
        nodeType: 1, nodeName: tag.toUpperCase(), className: className || "",
        childNodes: [], parentNode: null,
        get firstChild() { return this.childNodes[0] || null; },
        appendChild: function (n) { return this.insertBefore(n, null); },
        insertBefore: function (n, ref) {
            if (n.parentNode) n.parentNode.childNodes.splice(n.parentNode.childNodes.indexOf(n), 1);
            var i = ref ? this.childNodes.indexOf(ref) : this.childNodes.length;
            this.childNodes.splice(i, 0, n);
            n.parentNode = this;
            return n;
        },
        remove: function () {
            this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this), 1);
            this.parentNode = null;
        },
        closest: function (sel) {
            var tags = sel.split(/\s*,\s*/);
            for (var n = this; n; n = n.parentNode) {
                for (var i = 0; i < tags.length; i++) {
                    var t = tags[i];
                    if (t[0] === "." ? (" " + n.className + " ").indexOf(" " + t.slice(1) + " ") !== -1
                                     : n.nodeName === t.toUpperCase()) return n;
                }
            }
            return null;
        },
        setAttribute: function (name, value) { this[name] = value; },
        querySelectorAll: function () {  // only ever "mark.comment-quote, .comment-gap"
            return walk(this).filter(function (n) {
                return n.className === "comment-quote" || n.className === "comment-gap";
            });
        },
        normalize: function () {
            for (var i = this.childNodes.length - 1; i > 0; i--) {
                var a = this.childNodes[i - 1], b = this.childNodes[i];
                if (a.nodeType === 3 && b.nodeType === 3) { a.data += b.data; this.childNodes.splice(i, 1); }
            }
            this.childNodes.forEach(function (c) { if (c.nodeType === 1) c.normalize(); });
        },
    };
    (kids || []).forEach(function (k) { el.appendChild(typeof k === "string" ? T(k) : k); });
    return el;
}

function walk(root) {
    var out = [];
    root.childNodes.forEach(function (c) { out.push(c); if (c.nodeType === 1) out = out.concat(walk(c)); });
    return out;
}

var doc = {
    createElement: function (tag) { return E(tag); },
    createTreeWalker: function (root) {
        var texts = walk(root).filter(function (n) { return n.nodeType === 3; }), i = 0;
        return { nextNode: function () { return texts[i++] || null; } };
    },
};

function html(n) {
    if (n.nodeType === 3) return n.data.replace(/\n/g, "\\n");
    var tag = n.nodeName.toLowerCase();
    var cls = n.className ? ' class="' + n.className + '"' : "";
    return "<" + tag + cls + ">" + n.childNodes.map(html).join("") + "</" + tag + ">";
}

var cellP = E("td", "line-content", [E("p", "", ["one ", E("em", "", ["two"]), " three"])]);
qm.markQuotes(cellP, [M(1, "ne two th")], doc);
assertDeep("mark spans an inline element piecewise", html(cellP),
    '<td class="line-content"><p>o<mark class="comment-quote">ne </mark>' +
    '<em><mark class="comment-quote">two</mark></em>' +
    '<mark class="comment-quote"> th</mark>ree</p></td>');

qm.markQuotes(cellP, [M(1, "ne two th")], doc);
qm.markQuotes(cellP, [M(1, "ne two th")], doc);
assertDeep("re-marking never nests", html(cellP),
    '<td class="line-content"><p>o<mark class="comment-quote">ne </mark>' +
    '<em><mark class="comment-quote">two</mark></em>' +
    '<mark class="comment-quote"> th</mark>ree</p></td>');

qm.markQuotes(cellP, [], doc);
assertDeep("no quotes restores the original text", html(cellP),
    '<td class="line-content"><p>one <em>two</em> three</p></td>');

// A <mark> directly inside <ul> or <tr> is an anonymous box: a phantom
// blank line in a list, a phantom column or row in a table.
var cellList = E("td", "line-content", [E("ul", "", ["\n", E("li", "", ["item one"]), "\n", E("li", "", ["item two"]), "\n"])]);
qm.markQuotes(cellList, [M(1, "item one item two")], doc);
assertDeep("list: no mark between items", html(cellList),
    '<td class="line-content"><ul>\\n<li><mark class="comment-quote">item one</mark></li>' +
    '\\n<li><mark class="comment-quote">item two</mark></li>\\n</ul></td>');

var cellTable = E("td", "line-content", [E("table", "", ["\n", E("tbody", "", ["\n",
    E("tr", "", ["\n", E("td", "", ["c"]), "\n", E("td", "", ["d"]), "\n"]), "\n"])])]);
qm.markQuotes(cellTable, [M(1, "c d")], doc);
assertDeep("table: no mark between cells", html(cellTable),
    '<td class="line-content"><table>\\n<tbody>\\n<tr>\\n<td><mark class="comment-quote">c</mark></td>' +
    '\\n<td><mark class="comment-quote">d</mark></td>\\n</tr>\\n</tbody></table></td>');

// The same "\n" sits between block children of a blockquote or a loose
// list item, so no parent list is complete: whitespace alone is never marked.
var cellQuote = E("td", "line-content", [E("blockquote", "", ["\n", E("p", "", ["first para"]), "\n", E("p", "", ["second para"]), "\n"])]);
qm.markQuotes(cellQuote, [M(1, "first para second para")], doc);
assertDeep("blockquote: no mark between paragraphs", html(cellQuote),
    '<td class="line-content"><blockquote>\\n<p><mark class="comment-quote">first para</mark></p>' +
    '\\n<p><mark class="comment-quote">second para</mark></p>\\n</blockquote></td>');

var cellLoose = E("td", "line-content", [E("ul", "", ["\n",
    E("li", "", ["\n", E("p", "", ["item a"]), "\n"]), "\n",
    E("li", "", ["\n", E("p", "", ["item b"]), "\n"]), "\n"])]);
qm.markQuotes(cellLoose, [M(1, "item a item b")], doc);
assertDeep("loose list: no mark beside a paragraph in an item", html(cellLoose),
    '<td class="line-content"><ul>\\n<li>\\n<p><mark class="comment-quote">item a</mark></p>\\n</li>' +
    '\\n<li>\\n<p><mark class="comment-quote">item b</mark></p>\\n</li>\\n</ul></td>');

var cellMermaid = E("td", "line-content", [E("div", "mermaid", ["graph TD; A-->B"])]);
qm.markQuotes(cellMermaid, [M(1, "A-->B")], doc);
assertDeep("diagram source stays unwrapped", html(cellMermaid),
    '<td class="line-content"><div class="mermaid">graph TD; A-->B</div></td>');

/* ── the place of deleted text (DR-34) ── */

function gapCell() { return E("td", "line-content", [E("p", "", ["one ", E("em", "", ["two"]), " three"])]); }
var GAP = '<span class="comment-gap"></span>';

var cellGap = gapCell();
qm.markQuotes(cellGap, [M(1, "one two", 0, true)], doc);
assertDeep("a gap goes after its text, and the text is not marked", html(cellGap),
    '<td class="line-content"><p>one <em>two' + GAP + '</em> three</p></td>');
assertDeep("and leaves no empty text node beside it",
    cellGap.childNodes[0].childNodes[1].childNodes.length, 2);
qm.markQuotes(cellGap, [M(1, "one two th", 0, true), M(1, "three")], doc);
assertDeep("a gap inside a text node, moved, beside a mark over it", html(cellGap),
    '<td class="line-content"><p>one <em>two</em> <mark class="comment-quote">th</mark>' + GAP +
    '<mark class="comment-quote">ree</mark></p></td>');
qm.markQuotes(cellGap, [], doc);
assertDeep("taking it away restores the text", [html(cellGap), cellGap.childNodes[0].childNodes.length],
    ['<td class="line-content"><p>one <em>two</em> three</p></td>', 3]);
qm.markQuotes(cellGap, [M(1, "", 0, true)], doc);
assertDeep("a gap with nothing before it is at the start", html(cellGap),
    '<td class="line-content"><p>' + GAP + 'one <em>two</em> three</p></td>');
qm.markQuotes(cellGap, [M(1, "gone", 0, true)], doc);
assertDeep("a gap whose text is not there is not drawn", html(cellGap),
    '<td class="line-content"><p>one <em>two</em> three</p></td>');

var cellGapList = E("td", "line-content", [E("ul", "", ["\n", E("li", "", ["item"]), "\n"])]);
qm.markQuotes(cellGapList, [M(1, "", 0, true)], doc);
assertDeep("the start is inside the first item, not above it", html(cellGapList),
    '<td class="line-content"><ul>\\n<li>' + GAP + 'item</li>\\n</ul></td>');

var cellEmpty = E("td", "line-content", [E("hr", "", [])]);
qm.markQuotes(cellEmpty, [M(1, "", 0, true)], doc);
assertDeep("a block with no text holds it itself", html(cellEmpty),
    '<td class="line-content">' + GAP + '<hr></hr></td>');

/* ── quoteOccurrence: which copy was selected (DR-31) ── */

var three = "the cat, the dog, the end";
assertDeep("the first copy", qm.quoteOccurrence(three, 0, "the"), 0);
assertDeep("the second copy", qm.quoteOccurrence(three, 9, "the"), 1);
assertDeep("the last copy", qm.quoteOccurrence(three, 18, "the"), 2);
assertDeep("a copy inside a word counts",
    qm.quoteOccurrence("other the", 6, "the"), 1);
assertDeep("a selection inside a word", qm.quoteOccurrence("other the", 1, "the"), 0);
assertDeep("a leading space or bracket is skipped",
    qm.quoteOccurrence("the (the) x", 3, "(the)"), 1);
assertDeep("anything but words may sit between",
    qm.quoteOccurrence("a b \u2014 a\n(b)", 6, "a b"), 1);
assertDeep("letters outside ASCII are words",
    qm.quoteOccurrence("caf\u00e9 \u4f60\u597d caf\u00e9", 8, "caf\u00e9"), 1);
assertDeep("an underscore is between words, because it can be emphasis",
    qm.quoteOccurrence("a_b a b", 4, "a b"), 1);
assertDeep("a selection that starts at an underscore",
    qm.quoteOccurrence("b _b", 2, "_b"), 1);
assertDeep("no words", qm.quoteOccurrence("a --- b", 2, "---"), null);
assertDeep("no quote", qm.quoteOccurrence("a b", 0, ""), null);
assertDeep("nothing after the start", qm.quoteOccurrence("a b.", 3, "b"), null);
assertDeep("words that are not there", qm.quoteOccurrence("a b", 0, "a c"), null);
assertDeep("a word that ends as the first one, and one that begins as the last",
    qm.quoteOccurrence("xa bc, a b", 7, "a b"), 1);
// One pattern for this many words overflows V8's stack, and the click that
// should open the form throws.
assertDeep("a selection of many words",
    qm.quoteOccurrence("end " + many + "end, " + many + "end", 100009, many + "end"), 1);
assertDeep("a copy that overlaps the one before is not counted",
    qm.quoteOccurrence("a a a", 2, "a a"), null);
assertDeep("nor when a later copy is",
    qm.quoteOccurrence("a a a a", 2, "a a"), null);

if (failures.length) {
    process.stderr.write("FAIL test_quote_mark.js\n  " + failures.join("\n  ") + "\n");
    process.exit(1);
}
process.stdout.write("ok test_quote_mark.js\n");
