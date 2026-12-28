"""Drive the Libre Thinker Agent end to end, the way the sidebar does.

LibreOffice (isolated profile, the gateway's patched extension) runs the real
tools through its MCP server. This script plays the sidebar: it builds the real
system prompt + [DOCUMENT CONTENT] from the live document, calls the model on
OpenRouter, executes tool calls in LibreOffice, refreshes the context after
each round, and stops after max_tool_rounds (8).

Started by run.py, which copies it into a lane folder and sets the environment.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

import uno
from com.sun.star.beans import PropertyValue

E = os.path.dirname(os.path.abspath(__file__))
BUILT = os.path.join(os.path.dirname(E), "built")
sys.path.insert(0, BUILT)
import plugin.framework.config as _wa_config  # noqa: E402

# Remote UNO cannot read PathSettings.UserConfig; point at the test profile's config directly.
_wa_config._resolved_config_path = os.path.join(E, "loprofile", "user", "config", "writeragent.json")

MCP = "http://127.0.0.1:%s/mcp" % os.environ["LANE_PORT"]
MODEL = os.environ["CS_MODEL"]
MAX_ROUNDS = 8


def prop(name, value):
    p = PropertyValue()
    p.Name, p.Value = name, value
    return p


class Office:
    def __init__(self):
        local = uno.getComponentContext()
        resolver = local.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", local)
        self.ctx = resolver.resolve("uno:pipe,name=cs_%s;urp;StarOffice.ComponentContext" % os.environ["LANE_PORT"])
        self.desktop = self.ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", self.ctx)

    def open_csv(self, path):
        comps = self.desktop.getComponents().createEnumeration()
        while comps.hasMoreElements():
            try:
                comps.nextElement().close(True)
            except Exception:
                pass
        # comma, double quote, UTF-8, start row 1, auto column types, detect special numbers
        opts = "44,34,76,1,,1033,false,true,true,false,false"
        doc = self.desktop.loadComponentFromURL(
            uno.systemPathToFileUrl(path), "_blank", 0,
            (prop("FilterName", "Text - txt - csv (StarCalc)"), prop("FilterOptions", opts)))
        doc.getCurrentController().getFrame().getContainerWindow().setFocus()
        return doc


class Mcp:
    def __init__(self):
        self.session = None
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "cs-e2e", "version": "1"}})

    def rpc(self, method, params, doc_url=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": "2025-06-18"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        if doc_url:
            headers["X-Document-URL"] = doc_url
        body = json.dumps({"jsonrpc": "2.0", "id": int(time.time() * 1000), "method": method, "params": params}).encode()
        resp = urllib.request.urlopen(urllib.request.Request(MCP, body, headers), timeout=600)
        self.session = resp.headers.get("Mcp-Session-Id") or self.session
        raw = resp.read().decode()
        if raw.lstrip().startswith("event:") or raw.lstrip().startswith("data:"):
            raw = [l[5:] for l in raw.splitlines() if l.startswith("data:")][-1]
        data = json.loads(raw)
        if "error" in data:
            raise RuntimeError(f"MCP {method}: {data['error']}")
        return data["result"]

    def tools(self, doc_url):
        res = self.rpc("tools/list", {}, doc_url)["tools"]
        return [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                   "parameters": t.get("inputSchema") or {"type": "object", "properties": {}}}}
                for t in res]

    def call(self, name, args, doc_url):
        res = self.rpc("tools/call", {"name": name, "arguments": args}, doc_url)
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        return text, bool(res.get("isError"))


def system_message(office, doc):
    from plugin.doc.document_helpers import get_document_context_for_chat
    from plugin.framework.constants import CHAT_DOCUMENT_CONTEXT_MAX_CHARS
    from plugin.framework.prompts import get_chat_system_prompt_for_document

    base = get_chat_system_prompt_for_document(doc, "", ctx=office.ctx)
    ctx_text = get_document_context_for_chat(doc, CHAT_DOCUMENT_CONTEXT_MAX_CHARS, include_end=True, include_selection=True, ctx=office.ctx)
    return base + f"\n\n[DOCUMENT CONTENT]\n{ctx_text}\n[END DOCUMENT]", len(base), len(ctx_text)


def llm(messages, tools):
    """Direct OpenRouter call (benchmark only; the key is never printed or stored)."""
    body = {"model": MODEL, "messages": messages, "tools": tools, "max_tokens": 8000,
            "parallel_tool_calls": False, "usage": {"include": True}}
    if os.environ.get("EFFORT"):
        body["reasoning"] = {"effort": os.environ["EFFORT"]}
    last = None
    for attempt in range(3):
        req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", json.dumps(body).encode(),
                                     {"Authorization": "Bearer " + os.environ["OPENROUTER_API_KEY"], "Content-Type": "application/json"})
        try:
            return json.load(urllib.request.urlopen(req, timeout=600))
        except urllib.error.HTTPError as exc:
            last = exc.read().decode()[:300]
            if exc.code not in (429, 500, 502, 503, 504):
                break
        except Exception as exc:
            last = str(exc)
        time.sleep(3 + attempt * 4)
    raise RuntimeError("LLM request failed: " + str(last))


def run(office, mcp, doc, prompt, log=print):
    doc_url = doc.getURL()
    tools = mcp.tools(doc_url)
    messages = [{"role": "system", "content": system_message(office, doc)[0]}, {"role": "user", "content": prompt}]
    stats = {"rounds": 0, "tool_calls": [], "tool_errors": 0, "prompt_tokens": 0, "completion_tokens": 0, "llm_s": 0.0, "tool_s": 0.0, "cost": 0.0}
    t0 = time.time()
    final = ""
    for rnd in range(1, MAX_ROUNDS + 1):
        stats["rounds"] = rnd
        t = time.time()
        resp = llm(messages, tools)
        stats["llm_s"] += time.time() - t
        usage = resp.get("usage") or {}
        stats["cost"] += float(usage.get("cost") or 0)
        stats["prompt_tokens"] += usage.get("prompt_tokens") or 0
        stats["completion_tokens"] += usage.get("completion_tokens") or 0
        msg = resp["choices"][0]["message"]
        calls = msg.get("tool_calls") or []
        content = msg.get("content") or ""
        assistant = {"role": "assistant", "content": content}
        if calls:
            assistant["tool_calls"] = calls
        if msg.get("reasoning_content"):
            assistant["reasoning_content"] = msg["reasoning_content"]
        messages.append(assistant)
        if not calls:
            final = content
            break
        for c in calls:
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"]["arguments"] or "{}")
            except ValueError:
                args = {}
            t = time.time()
            try:
                out, is_err = mcp.call(name, args, doc_url)
            except Exception as exc:  # report like the sidebar would
                out, is_err = json.dumps({"status": "error", "message": str(exc)}), True
            stats["tool_s"] += time.time() - t
            if not is_err and '"status": "error"' in out[:200]:
                is_err = True
            stats["tool_errors"] += int(is_err)
            stats["tool_calls"].append({"name": name, "args": args, "error": is_err, "result": out[:300]})
            log(f"    [{rnd}] {name} {json.dumps(args)[:160]}{'  -> ERROR ' + out[:200] if is_err else ''}")
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": out[:20000]})
        # The sidebar refreshes [DOCUMENT CONTENT] after mutating tools.
        messages[0]["content"] = system_message(office, doc)[0]
    else:
        final = "(stopped: max tool rounds reached)"
    stats["total_s"] = time.time() - t0
    stats["final"] = final
    return stats
