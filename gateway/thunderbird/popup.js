// Libre Thinker Mail - popup for the email view and the compose window.
// The background page does the work; this page starts actions and shows progress.
// SPDX-License-Identifier: GPL-3.0-or-later
"use strict";

const mode = document.body.dataset.mode;   // "message" | "compose"
const $ = (id) => document.getElementById(id);
const port = browser.runtime.connect({ name: "lta" });
let tabId = null;
let key = "";

async function send(cmd) {
  const r = await browser.runtime.sendMessage(cmd);
  if (!r || !r.ok) throw new Error((r && r.error) || "Something went wrong.");
  return r;
}

function button(label, onClick, primary) {
  const b = document.createElement("button");
  b.textContent = label;
  if (primary) b.className = "primary";
  b.addEventListener("click", async () => {
    b.disabled = true;
    try { await onClick(); } catch (e) { showError(e.message); } finally { b.disabled = false; }
  });
  return b;
}

function showError(message) {
  $("result").className = "show";
  $("label").textContent = "Problem";
  $("output").className = "error";
  $("output").textContent = message;
  $("actions").replaceChildren();
}

function render(state) {
  if (!state || state.key !== key) return;
  const actions = $("actions");
  actions.replaceChildren();
  if (state.status === "idle") { $("result").className = ""; return; }
  $("result").className = "show";
  if (state.status === "error") { showError(state.error); return; }
  $("output").className = "";
  $("label").textContent = state.label || "";
  $("label").classList.toggle("busy", state.status === "running");
  $("output").textContent = state.text || (state.thinking ? "Thinking" : "Working");
  $("output").classList.toggle("busy", state.status === "running" && !state.text);

  if (state.status === "running") {
    actions.append(button("Stop", () => send({ type: "cancel", key })));
    return;
  }
  actions.append(button("Copy", async () => {
    await navigator.clipboard.writeText(state.text);
  }));
  if (mode === "message" && state.canApply) {
    actions.append(button("Open reply with this text", async () => {
      await send({ type: "replyWith", key });
      window.close();
    }, true));
  }
  if (mode === "compose" && state.canApply) {
    actions.append(button("Insert into email", async () => {
      await send({ type: "apply", key });
      window.close();
    }, true));
  }
}

port.onMessage.addListener(render);

async function start(action) {
  const note = $("note").value.trim();
  const btn = document.querySelector(`[data-action="${action}"]`);
  if (btn.hasAttribute("data-needs-note") && !note) {
    $("note").focus();
    showError(mode === "compose" ? "Type what the email should say in the box first." : "Type your question in the box first.");
    return;
  }
  const r = await send({ type: mode, action, tabId, note });
  // The answer appears in a card at the top of the email; the menu is done.
  if (r.card) { window.close(); return; }
  key = r.key;
  if (r.target) $("scope").textContent = r.target === "selection" ? "selected text" : "your text";
  port.postMessage({ watch: key });
}

async function init() {
  const [tab] = await browser.tabs.query({ active: true, currentWindow: true });
  tabId = tab && tab.id;
  const config = await send({ type: "config" });
  if (!config.gateway || !config.hasToken) {
    showError("Libre Thinker is not set up on this PC yet. Ask IT to run the setup, or open the add-on's settings.");
  }
  for (const b of document.querySelectorAll("button[data-action]")) {
    b.addEventListener("click", () => start(b.dataset.action).catch((e) => showError(e.message)));
  }
  $("note").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      start(mode === "compose" ? "write" : ($("note").value.trim().endsWith("?") ? "ask" : "reply")).catch((er) => showError(er.message));
    }
  });
  // Show a result that is still running or finished for this email/draft.
  // (Email results show in the card on the email itself, not here.)
  if (mode === "compose") {
    key = `compose:${tabId}`;
  }
  if (key) port.postMessage({ watch: key });
}

init().catch((e) => showError(e.message));
