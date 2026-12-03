// Libre Thinker Mail - background page: settings, AI jobs, compose editing.
// Jobs run here, not in the popup, so closing the popup does not lose an answer.
// SPDX-License-Identifier: GPL-3.0-or-later
"use strict";

// ------------------------------------------------------------------ settings

// config.json is written into the add-on by the gateway for each PC
// (gateway URL, device token, model). It is copied into storage when the
// add-on is installed or when setup ships a new one.
async function seedConfig() {
  let shipped = null;
  try {
    shipped = await (await fetch(browser.runtime.getURL("config.json"))).json();
  } catch (e) { /* add-on installed by hand: settings page */ }
  if (!shipped || !shipped.serial) return;
  const { configSerial } = await browser.storage.local.get("configSerial");
  if (configSerial === shipped.serial) return;
  await browser.storage.local.set({
    gateway: shipped.gateway, token: shipped.token, model: shipped.model, configSerial: shipped.serial,
  });
}

async function getConfig() {
  const c = await browser.storage.local.get(["gateway", "token", "model"]);
  return { gateway: String(c.gateway || "").replace(/\/+$/, ""), token: c.token || "", model: c.model || "" };
}

const ready = seedConfig().catch((e) => console.error("Libre Thinker: config", e));

// ------------------------------------------------------------------ jobs

// key -> {action, status: running|done|error, text, error, thinking, controller}
const jobs = new Map();
const ports = new Set();

function publicJob(key) {
  const j = jobs.get(key);
  if (!j) return { key, status: "idle" };
  return { key, action: j.action, status: j.status, text: j.text, error: j.error, thinking: j.thinking, label: (LTA.ACTIONS[j.action] || {}).label, canApply: j.canApply };
}

function publish(key) {
  const state = publicJob(key);
  for (const p of ports) if (p.ltaKey === key) p.postMessage(state);
}

async function runJob(key, action, inputs, extra = {}) {
  const old = jobs.get(key);
  if (old && old.controller) old.controller.abort();
  const job = { action, inputs, extra, status: "running", text: "", error: "", thinking: false, controller: new AbortController(), ...extra };
  jobs.set(key, job);
  publish(key);
  try {
    await ready;
    const text = await LTA.chat(await getConfig(), LTA.messagesFor(action, inputs), (t, thinking) => {
      if (jobs.get(key) !== job) return;
      job.text = t; job.thinking = thinking;
      publish(key);
    }, job.controller.signal);
    if (jobs.get(key) !== job) return;
    Object.assign(job, { status: "done", text, thinking: false, controller: null });
  } catch (e) {
    if (jobs.get(key) !== job) return;
    Object.assign(job, { status: e.name === "AbortError" ? "idle" : "error", error: e.message || String(e), controller: null });
  }
  publish(key);
}

// ------------------------------------------------------------------ messages

async function emailText(messageId) {
  const header = await browser.messages.get(messageId);
  let body = "";
  // Thunderbird 128+ can decode inline text parts itself.
  if (browser.messages.listInlineTextParts) {
    try {
      const parts = await browser.messages.listInlineTextParts(messageId);
      const plain = parts.find((p) => p.contentType === "text/plain");
      const html = parts.find((p) => p.contentType === "text/html");
      body = plain ? plain.content : html ? LTA.htmlToText(html.content) : "";
    } catch (e) { body = ""; }
  }
  if (!body) body = LTA.bodyFromParts(await browser.messages.getFull(messageId));
  return LTA.formatEmail(header, body);
}

async function displayedMessageId(tabId) {
  const api = browser.messageDisplay;
  if (api.getDisplayedMessage) {
    const m = await api.getDisplayedMessage(tabId);
    if (m) return m.id;
  }
  if (api.getDisplayedMessages) {
    const r = await api.getDisplayedMessages(tabId);
    const list = Array.isArray(r) ? r : (r && r.messages) || [];
    if (list.length) return list[0].id;
  }
  return null;
}

// ------------------------------------------------------------------ result card in the email view

// The card script is added to every displayed email; an email that was already
// open when the add-on started gets it on demand.
browser.messageDisplayScripts.register({ js: [{ file: "message-script.js" }] })
  .catch((e) => console.error("Libre Thinker: messageDisplayScripts", e));

async function showCard(tabId, key, waitMs = 0) {
  const until = Date.now() + waitMs;
  for (;;) {
    try {
      if (await browser.tabs.sendMessage(tabId, { lta: "ping" })) {
        return await browser.tabs.sendMessage(tabId, { lta: "show", key });
      }
    } catch (e) { /* not injected yet */ }
    try {
      await browser.tabs.executeScript(tabId, { file: "message-script.js" });
      if (await browser.tabs.sendMessage(tabId, { lta: "ping" })) {
        return await browser.tabs.sendMessage(tabId, { lta: "show", key });
      }
    } catch (e) { /* retry below */ }
    if (Date.now() >= until) return false;
    await new Promise((r) => setTimeout(r, 250));
  }
}

// Coming back to an email shows its last result again.
browser.messageDisplay.onMessageDisplayed.addListener((tab, message) => {
  const m = message && (message.id !== undefined ? message : (message.messages || [])[0]);
  const key = m ? `msg:${m.id}` : "";
  const job = jobs.get(key);
  if (job && job.status !== "idle") showCard(tab.id, key, 3000);
});

// ------------------------------------------------------------------ compose windows

async function composeCall(tabId, msg, waitMs = 0) {
  const until = Date.now() + waitMs;
  for (;;) {
    try {
      if (!(await browser.tabs.sendMessage(tabId, { lta: "ping" }))) throw new Error("no answer");
      return await browser.tabs.sendMessage(tabId, msg);
    } catch (e) {
      try { await browser.tabs.executeScript(tabId, { file: "compose-script.js" }); } catch (e2) { /* editor not ready */ }
      try {
        if (await browser.tabs.sendMessage(tabId, { lta: "ping" })) return await browser.tabs.sendMessage(tabId, msg);
      } catch (e3) { /* retry below */ }
      if (Date.now() >= until) throw new Error("Could not reach the email editor. Click into the email text and try again.");
      await new Promise((r) => setTimeout(r, 300));
    }
  }
}

async function applyToCompose(tabId, text, mode) {
  const details = await browser.compose.getComposeDetails(tabId);
  await composeCall(tabId, {
    lta: "apply", mode, html: LTA.textToHtml(text), text, plain: !!details.isPlainText,
  }, mode === "top" ? 15000 : 3000);
}

// The original message of a reply/forward, if Thunderbird tells us.
async function relatedEmail(details) {
  const id = details.relatedMessageId;
  if (!id) return "";
  try { return await emailText(id); } catch (e) { return ""; }
}

// ------------------------------------------------------------------ popup commands

async function handle(cmd) {
  await ready;
  switch (cmd.type) {
    case "config": {
      const c = await getConfig();
      return { gateway: c.gateway, model: c.model, hasToken: !!c.token };
    }

    case "message": {   // run an action on the displayed email
      const messageId = await displayedMessageId(cmd.tabId);
      if (!messageId) throw new Error("Open an email first.");
      const key = `msg:${messageId}`;
      const email = await emailText(messageId);
      runJob(key, cmd.action, { email, note: cmd.note || "" }, { messageId, canApply: cmd.action === "reply" });
      const card = await showCard(cmd.tabId, key, 1500);
      return { key, card: !!card };
    }

    case "retry": {
      const job = jobs.get(cmd.key);
      if (!job) throw new Error("Nothing to retry.");
      runJob(cmd.key, job.action, job.inputs, job.extra);
      return { ok: true };
    }

    case "copy":
      await navigator.clipboard.writeText(String(cmd.text || ""));
      return { ok: true };

    case "messageKey": {
      const messageId = await displayedMessageId(cmd.tabId);
      return { key: messageId ? `msg:${messageId}` : "" };
    }

    case "replyWith": {   // open a reply containing the suggested text
      const job = jobs.get(cmd.key);
      if (!job || job.status !== "done") throw new Error("No reply is ready yet.");
      const tab = await browser.compose.beginReply(job.messageId, cmd.replyAll ? "replyToAll" : "replyToSender");
      const tabId = tab && tab.id;
      if (!tabId) throw new Error("Thunderbird did not open the reply window.");
      await applyToCompose(tabId, job.text, "top");
      return { ok: true };
    }

    case "compose": {   // run an action on the draft being written
      const key = `compose:${cmd.tabId}`;
      const details = await browser.compose.getComposeDetails(cmd.tabId);
      const target = await composeCall(cmd.tabId, { lta: "get" }, 3000);
      const needsText = !["write"].includes(cmd.action);
      if (needsText && !target.text) throw new Error("Write some text first (or select the part to change).");
      const email = cmd.action === "write" ? await relatedEmail(details) : "";
      runJob(key, cmd.action, { text: target.text, note: cmd.note || "", email }, { tabId: cmd.tabId, target: target.kind, canApply: true });
      return { key, target: target.kind };
    }

    case "apply": {   // put a finished compose result into the draft
      const job = jobs.get(cmd.key);
      if (!job || job.status !== "done") throw new Error("Nothing to insert yet.");
      await applyToCompose(job.tabId, job.text, "replace");
      jobs.delete(cmd.key);
      return { ok: true };
    }

    case "cancel": {
      const job = jobs.get(cmd.key);
      if (job && job.controller) job.controller.abort();
      jobs.delete(cmd.key);
      publish(cmd.key);
      return { ok: true };
    }

    case "test": {   // settings page: check gateway + token
      const c = await getConfig();
      if (!c.gateway || !c.token) throw new Error("Gateway URL and token are required.");
      let res;
      try {
        res = await fetch(`${c.gateway}/v1/models`, { headers: { Authorization: `Bearer ${c.token}` } });
      } catch (e) {
        throw new Error(`Cannot reach ${c.gateway}.`);
      }
      if (!res.ok) throw new Error(LTA.friendlyError(res.status, await res.text()));
      const models = ((await res.json()).data || []).map((m) => m.id);
      return { ok: true, models };
    }
  }
  throw new Error(`Unknown command ${cmd.type}`);
}

browser.runtime.onMessage.addListener((cmd, sender) => {
  if (!cmd || !cmd.type) return undefined;   // compose-script traffic is not for us
  return handle(cmd).then(
    (r) => ({ ok: true, ...r }),
    (e) => ({ ok: false, error: e.message || String(e) }),
  );
});

browser.runtime.onConnect.addListener((port) => {
  if (port.name !== "lta") return;
  ports.add(port);
  port.onMessage.addListener((m) => {
    if (m && m.watch !== undefined) { port.ltaKey = m.watch; port.postMessage(publicJob(m.watch)); }
  });
  port.onDisconnect.addListener(() => ports.delete(port));
});

// Forget compose jobs when their window closes.
browser.tabs.onRemoved.addListener((tabId) => {
  const key = `compose:${tabId}`;
  const job = jobs.get(key);
  if (job && job.controller) job.controller.abort();
  jobs.delete(key);
});
