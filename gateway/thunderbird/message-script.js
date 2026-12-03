// Libre Thinker Mail - result card shown at the top of the displayed email.
// Lives in a shadow root so the email's own styles cannot touch it.
// SPDX-License-Identifier: GPL-3.0-or-later
(() => {
  "use strict";
  if (window.__ltaMessage) return;
  window.__ltaMessage = true;

  const CSS = `
    :host { all: initial; display: block !important; margin: 12px 12px 16px !important; }
    * { box-sizing: border-box; }
    .card {
      --bg: #ffffff; --fg: #1d2330; --muted: #5d6677; --line: #d9dee7; --soft: #f4f6fa;
      --accent: #2f6fd6; --accent-fg: #ffffff; --err: #a12121; --err-bg: #fdecec;
      font: 14px/1.55 system-ui, "Noto Sans", "Noto Sans Bengali", sans-serif;
      color: var(--fg); background: var(--bg); border: 1px solid var(--line);
      border-left: 4px solid var(--accent); border-radius: 10px;
      box-shadow: 0 2px 10px rgba(0,0,0,.08); max-width: 860px; overflow: hidden;
    }
    @media (prefers-color-scheme: dark) {
      .card { --bg: #23272f; --fg: #e8eaef; --muted: #a3aab8; --line: #3a404c; --soft: #2b3039;
              --accent: #6a9ff0; --accent-fg: #0f1115; --err: #f3a8a8; --err-bg: #3a2224;
              box-shadow: 0 2px 12px rgba(0,0,0,.35); }
    }
    header { display: flex; align-items: center; gap: 8px; padding: 10px 14px; border-bottom: 1px solid var(--line); background: var(--soft); }
    header img { width: 18px; height: 18px; }
    header .title { font-weight: 650; }
    header .state { color: var(--muted); font-size: 12.5px; }
    header .spacer { flex: 1; }
    button {
      font: inherit; font-size: 13px; color: var(--fg); background: transparent; border: 1px solid var(--line);
      border-radius: 6px; padding: 5px 10px; cursor: pointer;
    }
    button:hover { background: var(--line); }
    button.primary { background: var(--accent); border-color: var(--accent); color: var(--accent-fg); font-weight: 600; }
    button.primary:hover { filter: brightness(1.08); }
    button.icon { border: none; padding: 4px 8px; font-size: 16px; line-height: 1; color: var(--muted); }
    .body { padding: 12px 16px 6px; max-height: 60vh; overflow-y: auto; user-select: text; }
    .body p { margin: 0 0 8px; white-space: pre-wrap; }
    .body ul { margin: 0 0 8px; padding-left: 20px; }
    .body li { margin: 2px 0; }
    .body .action { margin-top: 6px; padding: 8px 10px; border-radius: 6px; background: var(--soft); }
    .body .action b { color: var(--accent); }
    .body .wait { color: var(--muted); }
    .body .wait::after { content: "…"; animation: blink 1s infinite; }
    .body.error { color: var(--err); background: var(--err-bg); }
    footer { display: flex; gap: 8px; padding: 8px 16px 12px; flex-wrap: wrap; }
    footer:empty { display: none; }
    .cursor::after { content: "▍"; animation: blink 1s infinite; color: var(--accent); }
    @keyframes blink { 50% { opacity: .2; } }
  `;

  let host = null, root = null, port = null, key = "", lastText = "";

  function el(tag, props = {}, ...children) {
    const e = document.createElement(tag);
    Object.assign(e, props);
    for (const c of children) e.append(c);
    return e;
  }

  function ensureCard() {
    if (host && host.isConnected) return;
    host = document.createElement("lta-result");
    root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `<style>${CSS}</style>
      <div class="card" role="region" aria-label="Libre Thinker">
        <header>
          <img alt="" src="${browser.runtime.getURL("icons/logo_32.png")}">
          <span class="title"></span><span class="state"></span>
          <span class="spacer"></span>
          <button class="icon close" title="Close">✕</button>
        </header>
        <div class="body" aria-live="polite"></div>
        <footer></footer>
      </div>`;
    root.querySelector(".close").addEventListener("click", close);
    (document.body || document.documentElement).prepend(host);
  }

  function close() {
    if (port) { port.disconnect(); port = null; }
    if (host) host.remove();
    host = null; key = "";
  }

  // Plain text -> paragraphs, "- " lines -> a list, "Action needed:" highlighted.
  function renderText(container, text, running) {
    container.replaceChildren();
    let list = null;
    for (const raw of text.split("\n")) {
      const line = raw.trimEnd();
      const bullet = line.match(/^\s*[-•*]\s+(.*)$/);
      if (bullet) {
        if (!list) container.append(list = el("ul"));
        list.append(el("li", { textContent: bullet[1] }));
        continue;
      }
      list = null;
      if (!line.trim()) continue;
      const action = line.match(/^(Action needed:)\s*(.*)$/i);
      if (action) container.append(el("div", { className: "action" }, el("b", { textContent: action[1] + " " }), action[2]));
      else container.append(el("p", { textContent: line }));
    }
    if (running) {
      const last = container.lastElementChild && (container.lastElementChild.lastElementChild || container.lastElementChild);
      if (last) last.classList.add("cursor");
    }
  }

  function button(label, onClick, primary) {
    const b = el("button", { textContent: label, className: primary ? "primary" : "" });
    b.addEventListener("click", async () => {
      b.disabled = true;
      try { await onClick(b); } catch (e) { render({ key, status: "error", error: e.message }); } finally { b.disabled = false; }
    });
    return b;
  }

  async function send(cmd) {
    const r = await browser.runtime.sendMessage(cmd);
    if (!r || !r.ok) throw new Error((r && r.error) || "Something went wrong.");
    return r;
  }

  function render(state) {
    if (!state || state.key !== key || !root) return;
    if (state.status === "idle") { close(); return; }
    const body = root.querySelector(".body");
    const footer = root.querySelector("footer");
    root.querySelector(".title").textContent = state.label || "Libre Thinker";
    footer.replaceChildren();
    body.className = "body";

    if (state.status === "error") {
      root.querySelector(".state").textContent = "";
      body.className = "body error";
      body.replaceChildren(el("p", { textContent: state.error }));
      footer.append(button("Try again", () => send({ type: "retry", key })));
      return;
    }
    if (state.status === "running") {
      root.querySelector(".state").textContent = state.text ? "· writing" : "";
      if (state.text) renderText(body, state.text, true);
      else body.replaceChildren(el("p", { className: "wait", textContent: state.thinking ? "Reading the email and thinking" : "Reading the email" }));
      footer.append(button("Stop", () => send({ type: "cancel", key })));
      return;
    }
    root.querySelector(".state").textContent = "";
    lastText = state.text;
    renderText(body, state.text, false);
    if (state.canApply) {
      footer.append(button("Open reply with this text", () => send({ type: "replyWith", key }), true));
    }
    footer.append(button("Copy", async (b) => {
      await send({ type: "copy", text: lastText });
      b.textContent = "Copied ✓";
      setTimeout(() => { b.textContent = "Copy"; }, 1500);
    }));
    footer.append(button("Try again", () => send({ type: "retry", key })));
  }

  browser.runtime.onMessage.addListener((msg) => {
    if (!msg || !msg.lta) return undefined;
    if (msg.lta === "ping") return Promise.resolve(true);
    if (msg.lta === "show") {
      if (key !== msg.key || !host || !host.isConnected) {
        close();
        key = msg.key;
        ensureCard();
        port = browser.runtime.connect({ name: "lta" });
        port.onMessage.addListener(render);
        port.postMessage({ watch: key });
      }
      host.scrollIntoView({ block: "start", behavior: "smooth" });
      return Promise.resolve(true);
    }
    return undefined;
  });
})();
