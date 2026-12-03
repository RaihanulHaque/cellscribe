// Libre Thinker Mail - shared helpers (background page; also loaded by node tests).
// SPDX-License-Identifier: GPL-3.0-or-later
"use strict";

const LTA = {};

// Longest email text sent to the model. Long threads quote everything below;
// the newest part is at the top, so the start is what matters.
LTA.MAX_EMAIL_CHARS = 24000;

LTA.SYSTEM = [
  "You are the email assistant in Thunderbird for office staff.",
  "Write plain text only: no Markdown, no asterisks, no headings, no code blocks.",
  "Unless told otherwise, answer in the language of the email or text you are given.",
  "Never invent facts, names, dates, amounts or promises that are not in the email or the user's instruction.",
].join(" ");

// Each action: a label and how to build the user prompt from its inputs.
// Inputs: email (formatted message), text (draft or selection), note (user's instruction).
LTA.ACTIONS = {
  summarize: {
    label: "Summary",
    prompt: (i) => `Summarize this email for a busy reader.
Give 2 to 5 short lines, each starting with "- ".
Then one line "Action needed: ..." saying what the reader has to do and by when, or "Action needed: none".

${i.email}`,
  },
  reply: {
    label: "Suggested reply",
    prompt: (i) => `Write a reply to this email, from the person who received it.
${i.note ? `What the reply should say: ${i.note}\n` : ""}Be polite, clear and short. Include a greeting and a closing line, but no name or signature after it.
Do not write a subject line. Do not use placeholders like [Name] unless the information is truly unknown.
Return only the reply text.

${i.email}`,
  },
  translate_en: {
    label: "English translation",
    prompt: (i) => `Translate this email into English. Keep names, numbers and dates exactly. Return only the translation.

${i.email || i.text}`,
  },
  translate_bn: {
    label: "বাংলা অনুবাদ",
    prompt: (i) => `Translate this into Bangla (বাংলা). Keep names, numbers and dates exactly. Return only the translation.

${i.email || i.text}`,
  },
  ask: {
    label: "Answer",
    prompt: (i) => `Answer the question about this email. Be brief.
Question: ${i.note}

${i.email}`,
  },
  improve: {
    label: "Improved text",
    prompt: (i) => `Correct the grammar, spelling and punctuation of this email text and make it clear and professional.
Keep the meaning, the language and roughly the length. Keep the greeting and closing if present.
Return only the corrected text.

${i.text}`,
  },
  formal: {
    label: "Formal version",
    prompt: (i) => `Rewrite this email text in a formal, respectful business tone. Keep the meaning and the language.
Return only the rewritten text.

${i.text}`,
  },
  friendly: {
    label: "Friendly version",
    prompt: (i) => `Rewrite this email text in a warm, friendly but still professional tone. Keep the meaning and the language.
Return only the rewritten text.

${i.text}`,
  },
  shorter: {
    label: "Shorter version",
    prompt: (i) => `Make this email text shorter and more direct, keeping every important point. Keep the language.
Return only the rewritten text.

${i.text}`,
  },
  write: {
    label: "Draft",
    prompt: (i) => `Write an email body for this request: ${i.note}
${i.text ? `\nUse or build on what is already written:\n${i.text}\n` : ""}${i.email ? `\nIt replies to this email:\n${i.email}\n` : ""}
Include a greeting and a closing line, but no name or signature after it. Do not write a subject line.
Return only the email body.`,
  },
};

LTA.messagesFor = function (action, inputs) {
  const a = LTA.ACTIONS[action];
  if (!a) throw new Error(`Unknown action: ${action}`);
  return [
    { role: "system", content: LTA.SYSTEM },
    { role: "user", content: a.prompt(inputs) },
  ];
};

// ------------------------------------------------------------------ email text

// Very small HTML -> text conversion for email bodies (no DOM needed).
LTA.htmlToText = function (html) {
  return String(html || "")
    .replace(/<(script|style|head)[^>]*>[\s\S]*?<\/\1>/gi, "")
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/<\/(p|div|li|tr|h[1-6]|blockquote|table)>/gi, "\n")
    .replace(/<li[^>]*>/gi, "- ")
    .replace(/<[^>]+>/g, "")
    .replace(/&nbsp;/gi, " ")
    .replace(/&lt;/gi, "<").replace(/&gt;/gi, ">").replace(/&quot;/gi, '"').replace(/&#39;/gi, "'")
    .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
    .replace(/&amp;/gi, "&")
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
};

// Best body text from a messages.getFull() part tree: text/plain wins,
// text/html is the fallback. Attachments are skipped.
LTA.bodyFromParts = function (part) {
  let plain = "", html = "";
  const walk = (p) => {
    if (!p) return;
    const type = String(p.contentType || "").toLowerCase();
    const isAttachment = /attachment/i.test(String((p.headers || {})["content-disposition"] || "")) || !!p.name && !type.startsWith("text/");
    if (!isAttachment && typeof p.body === "string") {
      if (type === "text/plain" && !plain) plain = p.body;
      else if (type === "text/html" && !html) html = p.body;
    }
    (p.parts || []).forEach(walk);
  };
  walk(part);
  return (plain || LTA.htmlToText(html)).trim();
};

LTA.formatEmail = function (header, body) {
  const h = header || {};
  const to = Array.isArray(h.recipients) ? h.recipients.join(", ") : (h.recipients || "");
  let text = String(body || "");
  if (text.length > LTA.MAX_EMAIL_CHARS) text = text.slice(0, LTA.MAX_EMAIL_CHARS) + "\n[... rest of the email cut ...]";
  const date = h.date ? new Date(h.date).toISOString().slice(0, 16).replace("T", " ") : "";
  return `From: ${h.author || ""}
To: ${to}
Date: ${date}
Subject: ${h.subject || ""}

${text}`;
};

// AI text -> HTML for the compose editor.
LTA.textToHtml = function (text) {
  return String(text || "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/\r\n?/g, "\n")
    .replace(/\n/g, "<br>");
};

// Models sometimes add Markdown anyway; strip the obvious marks.
LTA.cleanReply = function (text) {
  return String(text || "")
    .replace(/^```[a-z]*\n?|\n?```$/g, "")
    .replace(/\*\*(.+?)\*\*/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .trim();
};

// ------------------------------------------------------------------ gateway

// Parse a chunk of an SSE stream. Returns [deltas, rest] where rest is the
// unfinished line to prepend to the next chunk.
LTA.parseSSE = function (buffer) {
  const lines = buffer.split("\n");
  const rest = lines.pop();
  const deltas = [];
  for (let line of lines) {
    line = line.trim();
    if (!line.startsWith("data:")) continue;
    const data = line.slice(5).trim();
    if (!data || data === "[DONE]") continue;
    try {
      const obj = JSON.parse(data);
      if (obj.error) throw new Error(obj.error.message || "Gateway error");
      const d = ((obj.choices || [])[0] || {}).delta || {};
      deltas.push({ content: d.content || "", thinking: !!(d.reasoning || d.reasoning_content) });
    } catch (e) {
      if (e instanceof SyntaxError) continue;
      throw e;
    }
  }
  return [deltas, rest];
};

LTA.friendlyError = function (status, body) {
  if (status === 401) return "This PC's access token was rejected (revoked or replaced). Ask IT to run the Libre Thinker setup again.";
  if (status === 403) return "This PC is not allowed to use the configured model. Ask IT to check the device in the dashboard.";
  let msg = "";
  try { const j = JSON.parse(body); msg = (j.error && j.error.message) || j.detail || ""; } catch (e) { msg = String(body || "").slice(0, 200); }
  return `The AI service returned an error (${status})${msg ? ": " + msg : ""}.`;
};

// Stream a chat completion. onText(fullTextSoFar, thinking) is called as text arrives.
LTA.chat = async function (config, messages, onText, signal) {
  if (!config.gateway || !config.token) throw new Error("Libre Thinker is not set up on this PC. Ask IT to run the setup.");
  let res;
  try {
    res = await fetch(`${config.gateway}/v1/chat/completions`, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${config.token}`,
        "Content-Type": "application/json",
        "X-LTA-Client": "thunderbird",
      },
      body: JSON.stringify({ model: config.model || undefined, messages, stream: true, temperature: 0.3 }),
      signal,
    });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new Error(`Cannot reach the Libre Thinker server at ${config.gateway}. Check the network, or ask IT.`);
  }
  if (!res.ok) throw new Error(LTA.friendlyError(res.status, await res.text()));
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "", text = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const [deltas, rest] = LTA.parseSSE(buffer);
    buffer = rest;
    for (const d of deltas) {
      text += d.content;
      onText && onText(text, d.thinking && !text);
    }
  }
  for (const d of LTA.parseSSE(buffer + "\n")[0]) text += d.content;
  if (!text.trim()) throw new Error("The AI returned an empty answer. Please try again.");
  return LTA.cleanReply(text);
};

if (typeof module !== "undefined") module.exports = LTA;
