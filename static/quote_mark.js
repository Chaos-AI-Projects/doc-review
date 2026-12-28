/* doc-review — selection-anchored comments (DR-7).
 *
 * A comment can carry a `quote`: the text the reviewer selected, in one block or
 * across several (DR-36).  A comment without one is on the whole block, and all
 * of the block's text is highlighted (DR-40).
 *
 * What is highlighted comes from the server, as the `marks` of each comment
 * (DR-34).  A mark names a text on a block, and which copy of it.  One with
 * `gap` set highlights nothing: it shows where deleted text used to follow.
 *
 * The matching rules (quoteSegments, quoteOccurrence, selectionAnchor,
 * marksByLine) are DOM-free so test_quote_mark.js can `require()` the code the
 * browser runs.  hasText, selectionParts and markQuotes are the DOM half; app.js
 * consumes all of it as `window.docReviewQuote`.
 */
(function (root) {
    "use strict";

    /* Where copy number `copy` of `quote`, counting from 0, is across a block's
     * text nodes, as one {node, start, end} slice per node it touches.  `texts`
     * holds each text node's data in document order.  Whitespace runs match each
     * other, because Selection.toString() and the DOM disagree on soft line
     * breaks.  Copies may overlap: the server counts them so (char_range.py).
     *
     * It is a plain search, not a pattern.  A mark can be a whole block, and V8
     * refuses a pattern of some thousand words. */
    function quoteSegments(texts, quote, copy) {
        var q = (quote || "").trim().replace(/\s+/g, " ");
        if (!q) return [];
        // The text with each run of whitespace as one space, and where in the
        // text each character of that is.
        var text = texts.join("");
        var flat = text.replace(/\s+/g, " ");
        var found = -1;
        for (var n = 0; n <= (copy || 0); n++) {
            found = flat.indexOf(q, found + 1);
            if (found < 0) return [];
        }
        var at = [];
        for (var c = 0; c < text.length; c++) {
            if (BLANK.test(text[c]) && c && BLANK.test(text[c - 1])) continue;
            at.push(c);
        }
        var from = at[found];
        var to = at[found + q.length - 1] + 1;
        var segments = [];
        var offset = 0;
        for (var i = 0; i < texts.length; i++) {
            var len = texts[i].length;
            var start = Math.max(from, offset) - offset;
            var end = Math.min(to, offset + len) - offset;
            if (start < end) segments.push({ node: i, start: start, end: end });
            offset += len;
        }
        return segments;
    }

    /* Which copy of `quote` in `text` was selected, counting from 0, or null.
     * `before` is how much of `text` comes before the selection (DR-31).  The
     * server finds the same copy in the markdown source, so this counts by the
     * rule of _quote_pattern in char_range.py: words, with anything between. */
    function quoteOccurrence(text, before, quote) {
        var words = (quote || "").match(/[\p{L}\p{N}]+/gu);
        if (!words) return null;
        var lead = /[\p{L}\p{N}]/u.exec(text.slice(before));
        if (!lead) return null;
        // With one space between words, a plain search finds what the pattern
        // does.  V8 refuses a pattern of some thousand words.
        function spaced(part) { return part.replace(/[^\p{L}\p{N}]+/gu, " "); }
        var page = spaced(text);
        var picked = spaced(text.slice(0, before + lead.index)).length;
        var wanted = words.join(" ");
        var at = page.indexOf(wanted);
        for (var n = 0; at >= 0; n++) {
            if (at === picked) return n;
            at = page.indexOf(wanted, at + wanted.length);
        }
        return null;
    }

    /* What the comment form sends for a selection of `parts`, as selectionParts
     * gives them: the lines it reaches from and to, the whole quote, which copy
     * of it in its block, and the words in the first and the last block of a
     * selection across blocks.  The server places that one by its two ends. */
    function selectionAnchor(parts) {
        var first = parts[0];
        var last = parts[parts.length - 1];
        var one = first === last;
        return {
            startLine: first.startLine,
            endLine: last.endLine,
            quote: parts.map(function (p) { return p.quote; }).join("\n\n"),
            occurrence: one
                ? quoteOccurrence(first.text, first.before, first.quote) : null,
            quoteFirst: one ? "" : first.quote,
            quoteLast: one ? "" : last.quote,
        };
    }

    /* The marks of the comments on screen (DR-29 hides the resolved ones before
     * they get here), by the line of the block each is on.  That is not always
     * the block with the card: a paragraph that was split has marks in both
     * halves.  Two comments on the same words draw one mark, and its `comments`
     * has the id of each.  The longest text is drawn first, so that a mark on
     * some words of it is inside it, and a click on them finds that one. */
    function marksByLine(comments) {
        var byLine = {};
        var seen = {};
        comments.forEach(function (c) {
            c.marks.forEach(function (m) {
                var key = JSON.stringify([m.line, m.text, m.copy, m.gap]);
                if (!seen[key]) {
                    seen[key] = Object.assign({ comments: [] }, m);
                    (byLine[m.line] = byLine[m.line] || []).push(seen[key]);
                }
                seen[key].comments.push(c.id);
            });
        });
        Object.values(byLine).forEach(function (marks) {
            marks.sort(function (a, b) { return b.text.length - a.text.length; });
        });
        return byLine;
    }

    /* Rendered diagrams are SVG, and mermaid reads its source from text that
     * must stay unwrapped; neither may gain a <mark>. */
    var SKIP = "svg, .mermaid, script, style, textarea";

    /* markdown-it leaves "\n" text nodes between block elements: list items,
     * table cells, the paragraphs of a quote or a loose item.  They stay in
     * the text a quote is matched against, so a selection across two items
     * still matches, but whitespace alone is never wrapped.  A <mark> between
     * two blocks is an anonymous box: a phantom blank line or table column.
     * The cost inside a sentence is an unhighlighted space between two marks. */
    var BLANK = /^\s*$/;

    function textNodes(cell, doc) {
        var nodes = [];
        var walker = doc.createTreeWalker(cell, 4 /* NodeFilter.SHOW_TEXT */);
        var n;
        while ((n = walker.nextNode())) {
            if (n.parentElement && n.parentElement.closest(SKIP)) continue;
            nodes.push(n);
        }
        return nodes;
    }

    /* False for a block with nothing to select, such as an image, a diagram or
     * a separator. */
    function hasText(cell, doc) {
        return textNodes(cell, doc).some(function (n) { return !BLANK.test(n.data); });
    }

    /* What `sel` selects in one block, or null.  `text` is the text of the block
     * and `before` how much of it is before the selection.  `end` is the place
     * after the last character selected.  The text comes from the nodes and not
     * from String(sel), which has the line numbers and the markers of the rows
     * between, and the style sheet of a diagram. */
    function selectedIn(range, cell, doc) {
        var text = "", quote = "", before = null, end = null, box = null;
        textNodes(cell, doc).forEach(function (node) {
            if (range.intersectsNode(node)) {
                var from = node === range.startContainer ? range.startOffset : 0;
                var to = node === range.endContainer ? range.endOffset : node.length;
                var picked = node.data.slice(from, to);
                if (before === null) before = text.length + from;
                // Nothing is between two cells of a row in a CSV table.
                if (box && box !== node.parentElement.closest("td, th")) quote += "\t";
                box = node.parentElement.closest("td, th");
                quote += picked;
                if (!BLANK.test(picked)) {
                    end = { node: node, offset: from + picked.trimEnd().length };
                }
            }
            text += node.data;
        });
        return end && {
            startLine: Number(cell.getAttribute("data-line-start")),
            endLine: Number(cell.getAttribute("data-line-end")),
            quote: quote.trim(), text: text, before: before, end: end,
        };
    }

    /* What `sel` selects in each of `cells`, the blocks of the document in order.
     * A block of which only blanks are selected is left out: a triple click ends
     * at the start of the next block.  So is one of which only punctuation is,
     * unless there is nothing else, because the server places words. */
    function selectionParts(sel, cells, doc) {
        if (!sel || sel.isCollapsed) return [];
        // Firefox cuts a selection in several ranges at what cannot be selected,
        // as the buttons in the margin.
        var last = sel.getRangeAt(sel.rangeCount - 1);
        var range = sel.getRangeAt(0).cloneRange();
        range.setEnd(last.endContainer, last.endOffset);
        var parts = [];
        for (var i = 0; i < cells.length; i++) {
            var part = range.intersectsNode(cells[i]) &&
                selectedIn(range, cells[i], doc);
            if (part) parts.push(part);
        }
        var worded = parts.filter(function (p) { return /[\p{L}\p{N}]/u.test(p.quote); });
        return worded.length ? worded : parts;
    }

    var GAP_TITLE = "Text that a comment is about was deleted after this point";

    /* Draw a gap after the last of `segs`, or at the start of the block when it
     * has no text to follow. */
    function markGap(cell, mark, nodes, segs, doc) {
        if (mark.text && !segs.length) return;
        var gap = doc.createElement("span");
        gap.className = "comment-gap";
        gap.setAttribute("data-comments", mark.comments.join(" "));
        gap.title = GAP_TITLE;
        gap.setAttribute("role", "img");
        gap.setAttribute("aria-label", GAP_TITLE);
        if (mark.text) {
            var last = segs[segs.length - 1];
            var before = nodes[last.node];
            var after = last.end < before.data.length
                ? before.splitText(last.end) : before.nextSibling;
            before.parentNode.insertBefore(gap, after);
            return;
        }
        var first = nodes.filter(function (n) { return !BLANK.test(n.data); })[0];
        if (first) first.parentNode.insertBefore(gap, first);
        else cell.insertBefore(gap, cell.firstChild);
    }

    /* Wrap the text of each mark in `cell` in <mark class="comment-quote">, and
     * draw each gap.  Those of an earlier pass are removed first, so calling
     * this again after a re-render never nests them. */
    function markQuotes(cell, marks, doc) {
        var old = cell.querySelectorAll("mark.comment-quote, .comment-gap");
        for (var i = 0; i < old.length; i++) {
            var mark = old[i];
            while (mark.firstChild) mark.parentNode.insertBefore(mark.firstChild, mark);
            mark.remove();
        }
        if (old.length) cell.normalize();

        for (var q = 0; q < marks.length; q++) {
            var nodes = textNodes(cell, doc);
            var segs = quoteSegments(
                nodes.map(function (t) { return t.data; }), marks[q].text, marks[q].copy
            );
            if (marks[q].gap) {
                markGap(cell, marks[q], nodes, segs, doc);
                continue;
            }
            for (var s = 0; s < segs.length; s++) {
                var t = nodes[segs[s].node];
                if (BLANK.test(t.data.slice(segs[s].start, segs[s].end))) continue;
                if (segs[s].end < t.data.length) t.splitText(segs[s].end);
                var mid = segs[s].start > 0 ? t.splitText(segs[s].start) : t;
                var wrap = doc.createElement("mark");
                wrap.className = "comment-quote";
                wrap.setAttribute("data-comments", marks[q].comments.join(" "));
                mid.parentNode.insertBefore(wrap, mid);
                wrap.appendChild(mid);
            }
        }
    }

    var api = {
        quoteSegments: quoteSegments,
        quoteOccurrence: quoteOccurrence,
        selectionAnchor: selectionAnchor,
        hasText: hasText,
        selectionParts: selectionParts,
        marksByLine: marksByLine,
        markQuotes: markQuotes,
    };

    if (typeof module !== "undefined" && module.exports) {
        module.exports = api;
    } else {
        root.docReviewQuote = api;
    }
})(typeof window !== "undefined" ? window : this);
