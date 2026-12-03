// SPDX-License-Identifier: GPL-3.0-or-later
"use strict";
const $ = (id) => document.getElementById(id);

async function load() {
  const c = await browser.storage.local.get(["gateway", "token", "model"]);
  $("gateway").value = c.gateway || "";
  $("token").value = c.token || "";
  $("model").value = c.model || "";
}

$("save").addEventListener("click", async () => {
  const gateway = $("gateway").value.trim().replace(/\/+$/, "");
  if (gateway && !/^https?:\/\/[^\s/]+$/.test(gateway)) {
    $("status").textContent = "The gateway URL looks wrong. Example: http://192.168.1.10:8080";
    return;
  }
  await browser.storage.local.set({ gateway, token: $("token").value.trim(), model: $("model").value.trim() });
  $("status").textContent = "Saved. Testing…";
  const r = await browser.runtime.sendMessage({ type: "test" });
  $("status").textContent = r.ok
    ? `Connected. Models this PC may use: ${r.models.join(", ") || "(none)"}`
    : `Saved, but the test failed: ${r.error}`;
});

load();
