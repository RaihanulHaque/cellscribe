// Libre Thinker Mail - runs inside a compose window's editor.
// Reads the selection (or the user's own text above the quoted email) and
// puts the AI text back in its place, through the editor so Ctrl+Z undoes it.
// SPDX-License-Identifier: GPL-3.0-or-later
(() => {
  "use strict";
  if (window.__ltaCompose) return;
  window.__ltaCompose = true;

  // Where the user's own text ends: quoted email, forward block or signature.
  const BOUNDARY = "div.moz-cite-prefix, blockquote[type=cite], .moz-forward-container, .moz-signature, pre.moz-signature";
  const BLOCK = /^(P|DIV|LI|UL|OL|H[1-6]|BLOCKQUOTE|PRE|TR|TABLE)$/;
  let saved = null;

  const body = () => document.body;

  function boundaryChild() {
    const b = body().querySelector(BOUNDARY);
    if (!b) return null;
    let n = b;
    while (n.parentNode && n.parentNode !== body()) n = n.parentNode;
    return n.parentNode === body() ? n : null;
  }

  function ownRange() {
    const r = document.createRange();
    r.setStart(body(), 0);
    const end = boundaryChild();
    if (end) r.setEndBefore(end);
    else r.setEnd(body(), body().childNodes.length);
    return r;
  }

  function textOf(range) {
    const out = [];
    const walk = (node) => {
      if (node.nodeType === Node.TEXT_NODE) { out.push(node.nodeValue); return; }
      if (node.nodeType !== Node.ELEMENT_NODE && node.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
      if (node.nodeName === "BR") { out.push("\n"); return; }
      node.childNodes.forEach(walk);
      if (BLOCK.test(node.nodeName)) out.push("\n");
    };
    walk(range.cloneContents());
    return out.join("").replace(/ /g, " ").replace(/\n{3,}/g, "\n\n").trim();
  }

  function select(range) {
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }

  function insert(html, text, plain) {
    const done = plain
      ? document.execCommand("insertText", false, text)
      : document.execCommand("insertHTML", false, html);
    if (done) return;
    // Fallback when the editor refuses the command.
    const sel = window.getSelection();
    const r = sel.getRangeAt(0);
    r.deleteContents();
    const tpl = document.createElement("template");
    tpl.innerHTML = plain ? text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/\n/g, "<br>") : html;
    r.insertNode(tpl.content);
  }

  browser.runtime.onMessage.addListener((msg) => {
    if (!msg || !msg.lta) return undefined;
    switch (msg.lta) {
      case "ping":
        return Promise.resolve(true);
      case "get": {
        const sel = window.getSelection();
        if (sel && sel.rangeCount && !sel.isCollapsed && sel.toString().trim()) {
          saved = { range: sel.getRangeAt(0).cloneRange(), kind: "selection" };
        } else {
          saved = { range: ownRange(), kind: "own" };
        }
        return Promise.resolve({ kind: saved.kind, text: textOf(saved.range) });
      }
      case "apply": {
        // Replace what "get" read; "top" puts text at the start (new replies).
        let range = saved && msg.mode !== "top" ? saved.range : null;
        let html = msg.html, text = msg.text;
        if (!range) {
          range = document.createRange();
          range.setStart(body(), 0);
          range.setEnd(body(), 0);
        }
        // Keep an empty line between the new text and a quote/signature below it.
        const kind = range === (saved && saved.range) ? saved.kind : "top";
        // (A new reply already has one empty line above the quote.)
        if (kind === "top") {
          html += "<br>";
          text += "\n";
        } else if (kind !== "selection" && boundaryChild()) {
          html += "<br><br>";
          text += "\n\n";
        }
        body().focus();
        select(range);
        insert(html, text, !!msg.plain);
        saved = null;
        return Promise.resolve(true);
      }
    }
    return undefined;
  });
})();
