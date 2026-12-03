# Libre Thinker Agent gateway - OpenAI-compatible proxy in front of Mistral
# SPDX-License-Identifier: GPL-3.0-or-later
"""Central AI gateway for LibreOffice WriterAgent clients.

The Mistral API key stays on this server. Each office PC holds a per-device
token that the gateway validates before proxying the request upstream.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import shlex
import time
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse

import mailpack
import packager
import store
import transcripts

def _provider_table() -> dict[str, dict[str, Any]]:
    """Upstream providers that have a key configured.

    Routing is by model id: ids with a vendor prefix ("deepseek/...",
    "mistralai/...") go to OpenRouter, bare ids ("mistral-large-latest") go to
    Mistral directly.
    """
    providers: dict[str, dict[str, Any]] = {}
    mistral_key = os.environ.get("MISTRAL_API_KEY", "").strip()
    if mistral_key:
        providers["mistral"] = {
            "url": os.environ.get("MISTRAL_BASE_URL", "https://api.mistral.ai/v1").rstrip("/"),
            "key": mistral_key,
            "headers": {},
        }
    openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if openrouter_key:
        providers["openrouter"] = {
            "url": os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"),
            "key": openrouter_key,
            # Attribution headers OpenRouter shows in its dashboard.
            "headers": {"HTTP-Referer": "https://github.com/Sysnova-Information-Systems-Ltd/libre-agent", "X-Title": "Libre Thinker Agent"},
        }
    return providers


def provider_for(model: str) -> str:
    return "openrouter" if "/" in model else "mistral"


PROVIDERS = _provider_table()
def _env(name: str, default: str = "") -> str:
    """The LIBRETHINKERAGENT_<name> setting, or *default* when it is not set."""
    return os.environ.get("LIBRETHINKERAGENT_" + name, default)


DEFAULT_MODEL = _env("DEFAULT_MODEL", "deepseek/deepseek-v4.1-flash-1017")
_configured_models = [
    m.strip()
    for m in _env("ALLOWED_MODELS", DEFAULT_MODEL).split(",")
    if m.strip()
] or [DEFAULT_MODEL]
if DEFAULT_MODEL not in _configured_models:
    _configured_models.insert(0, DEFAULT_MODEL)
# Offer only models whose provider has a key; anything else would fail upstream.
ALLOWED_MODELS = [m for m in _configured_models if provider_for(m) in PROVIDERS]
DROPPED_MODELS = [m for m in _configured_models if m not in ALLOWED_MODELS]
ADMIN_TOKEN = _env("ADMIN_TOKEN", "")
DB_PATH = _env("DB", "/data/librethinkeragent.db")
REQUEST_TIMEOUT = float(_env("TIMEOUT", "300"))
# Reasoning level for requests that do not choose one (the sidebar sends none).
# DeepSeek's own default sometimes "thinks" for 2-10k tokens before a single
# tool call (40-108 s per request on the gateway logs), which looked like a
# hang. Only models whose id starts with a REASONING_MODELS prefix get it:
# OpenRouter routes with require_parameters, so a model that cannot reason
# would otherwise fail. Empty REASONING_EFFORT sends nothing.
REASONING_EFFORT = _env("REASONING_EFFORT", "low").strip().lower()
REASONING_MODELS = tuple(p.strip() for p in _env("REASONING_MODELS", "deepseek/").split(",") if p.strip())
PUBLIC_URL = _env("PUBLIC_URL", "").rstrip("/")
OXT_PATH = _env("OXT", "/app/vendor/WriterAgent.oxt")
# Full conversation log (prompt, document context, tool calls, reply) as JSON
# Lines in the data volume. TRANSCRIPTS=off keeps metadata only.
TRANSCRIPTS = _env("TRANSCRIPTS", "on").strip().lower() not in ("0", "off", "false", "no")
TRANSCRIPT_DIR = _env("TRANSCRIPT_DIR", "") or os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "transcripts")
TRANSCRIPT_DAYS = int(_env("TRANSCRIPT_DAYS", "0") or 0)  # 0 = keep forever
# Requests from the Thunderbird add-on carry whole emails. By default only their
# metadata (device, model, tokens, cost) is logged; MAIL_TRANSCRIPTS=on keeps the text too.
MAIL_TRANSCRIPTS = _env("MAIL_TRANSCRIPTS", "off").strip().lower() in ("1", "on", "true", "yes")

app = FastAPI(title="Libre Thinker Agent Gateway", version="0.1.0")
# Thunderbird checks CORS even for its own add-ons, so the mail add-on
# (origin moz-extension://<random id>) needs these headers. Web pages get none:
# their origins never match, and no cookies are used (tokens are bearer headers).
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"moz-extension://[0-9a-fA-F-]+",
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "X-LTA-Client"],
    max_age=86400,
)
client: httpx.AsyncClient | None = None

# --- Pricing -----------------------------------------------------------------
# USD per token: {"prompt", "completion", "cache_read", "cache_write"}.
# OpenRouter publishes prices for every model it serves; they are fetched at
# startup and refreshed daily. LIBRETHINKERAGENT_PRICES overrides or adds models
# (needed for Mistral direct), as USD per million tokens:
#   {"mistral-large-latest": {"in": 2, "out": 6, "cache_read": 0.2}}
PRICES: dict[str, dict[str, float]] = {}


def _load_price_overrides() -> dict[str, dict[str, float]]:
    raw = _env("PRICES", "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print("librethinkeragent: LIBRETHINKERAGENT_PRICES is not valid JSON; ignoring it", flush=True)
        return {}
    table: dict[str, dict[str, float]] = {}
    for name, entry in (data.items() if isinstance(data, dict) else []):
        if not isinstance(entry, dict):
            continue
        table[str(name)] = {
            "prompt": float(entry.get("in", 0)) / 1e6,
            "completion": float(entry.get("out", 0)) / 1e6,
            "cache_read": float(entry["cache_read"]) / 1e6 if "cache_read" in entry else 0.0,
            "cache_write": float(entry["cache_write"]) / 1e6 if "cache_write" in entry else 0.0,
        }
    return table


def _per_token(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


async def refresh_prices() -> None:
    """Best-effort fetch of OpenRouter's public price list (no key needed)."""
    if "openrouter" not in PROVIDERS or client is None:
        return
    try:
        res = await client.get(f"{PROVIDERS['openrouter']['url']}/models", timeout=20)
        res.raise_for_status()
        for item in res.json().get("data", []):
            pricing = item.get("pricing") or {}
            PRICES[str(item.get("id"))] = {
                "prompt": _per_token(pricing.get("prompt")),
                "completion": _per_token(pricing.get("completion")),
                "cache_read": _per_token(pricing.get("input_cache_read")),
                "cache_write": _per_token(pricing.get("input_cache_write")),
            }
    except Exception as exc:  # pricing is optional; never block the gateway on it
        print(f"librethinkeragent: could not fetch OpenRouter prices ({exc})", flush=True)
    PRICES.update(_load_price_overrides())


async def _price_refresher() -> None:
    while True:
        await refresh_prices()
        await asyncio.sleep(24 * 3600)


def usage_fields(model: str, usage: dict[str, Any] | None) -> dict[str, Any]:
    """Token, cache and cost fields for one request, from the provider's usage block.

    Cost is the provider's own figure when it reports one (OpenRouter does, with
    cache discounts applied); otherwise it is computed from the price table, and
    stays None when the model has no known price. ``saved`` is what the cache hits
    cost less than the same tokens at the full input price, so it needs prices too.
    """
    if not isinstance(usage, dict) or not usage:
        return {}
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    details = usage.get("prompt_tokens_details") or {}
    out_details = usage.get("completion_tokens_details") or {}
    cached = details.get("cached_tokens")
    if cached is None:  # DeepSeek's own API names it differently
        cached = usage.get("prompt_cache_hit_tokens")
    cache_write = details.get("cache_write_tokens")
    price = PRICES.get(model)

    cost = usage.get("cost")
    if cost is None and price and prompt is not None:
        hit = cached or 0
        wrote = cache_write or 0
        fresh = max(0, prompt - hit - wrote)
        cost = (
            fresh * price["prompt"]
            + hit * (price["cache_read"] or price["prompt"])
            + wrote * (price["cache_write"] or price["prompt"])
            + (completion or 0) * price["completion"]
        )
    saved = None
    if price and cached and price["cache_read"]:
        saved = cached * max(0.0, price["prompt"] - price["cache_read"])
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "cached_tokens": cached,
        "cache_write_tokens": cache_write,
        "reasoning_tokens": out_details.get("reasoning_tokens"),
        "cost": float(cost) if cost is not None else None,
        "saved": saved,
    }


@app.on_event("startup")
async def startup() -> None:
    global client
    if not PROVIDERS:
        raise RuntimeError("Set OPENROUTER_API_KEY and/or MISTRAL_API_KEY")
    if not ALLOWED_MODELS:
        raise RuntimeError(
            "None of LIBRETHINKERAGENT_ALLOWED_MODELS can be served with the configured keys "
            "(ids with a '/' need OPENROUTER_API_KEY; bare ids need MISTRAL_API_KEY)"
        )
    if DROPPED_MODELS:
        print(f"librethinkeragent: no provider key for {', '.join(DROPPED_MODELS)}; not offering them", flush=True)
    if not ADMIN_TOKEN:
        raise RuntimeError("LIBRETHINKERAGENT_ADMIN_TOKEN is required")
    if ADMIN_TOKEN == "replace-with-a-random-admin-token" or len(ADMIN_TOKEN) < 16:
        raise RuntimeError("LIBRETHINKERAGENT_ADMIN_TOKEN must be a random string of at least 16 characters")
    store.configure(DB_PATH)
    transcripts.configure(TRANSCRIPT_DIR, TRANSCRIPTS)
    asyncio.create_task(_transcript_maintenance())
    client = httpx.AsyncClient(timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=10.0))
    PRICES.update(_load_price_overrides())
    asyncio.create_task(_price_refresher())


async def _transcript_maintenance() -> None:
    """Gzip finished days and apply TRANSCRIPT_DAYS, hourly."""
    while True:
        try:
            await asyncio.to_thread(transcripts.maintain, TRANSCRIPT_DAYS)
        except Exception as exc:
            print(f"librethinkeragent: transcript maintenance failed: {exc}", flush=True)
        await asyncio.sleep(3600)


@app.on_event("shutdown")
async def shutdown() -> None:
    if client is not None:
        await client.aclose()


# Requests larger than this are refused before they are read (chat requests are far smaller).
MAX_BODY_BYTES = int(float(_env("MAX_BODY_MB", "20")) * 1024 * 1024)


class _Guard:
    """Refuse oversized bodies and add basic security headers to every response."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            response = JSONResponse(
                {"error": {"message": "Request too large", "type": "gateway_error"}}, status_code=413
            )
            await response(scope, receive, send)
            return
        path = scope["path"]
        no_store = path == "/" or path.startswith(("/admin", "/requests", "/revoked"))

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                if no_store:  # dashboard and admin responses must never be cached, whatever the file server said
                    headers = [h for h in headers if h[0].lower() != b"cache-control"]
                present = {k.lower() for k, _ in headers}
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                ]
                if no_store:
                    extra.append((b"cache-control", b"no-store"))
                message["headers"] = headers + [h for h in extra if h[0] not in present]
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(_Guard)


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    """Return errors in the OpenAI shape so clients surface a readable message."""
    return JSONResponse(
        {"error": {"message": str(exc.detail), "type": "gateway_error"}},
        status_code=exc.status_code,
    )


# Failed admin logins per client address: a few typos are fine, a guessing run is not.
_ADMIN_FAILS: dict[str, list[float]] = {}
_ADMIN_FAIL_LIMIT = 10
_ADMIN_FAIL_WINDOW = 300.0


def _require_admin(request: Request, x_admin_token: str = Header(default="")) -> None:
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    fails = [t for t in _ADMIN_FAILS.get(ip, []) if now - t < _ADMIN_FAIL_WINDOW]
    if len(fails) >= _ADMIN_FAIL_LIMIT:
        _ADMIN_FAILS[ip] = fails
        raise HTTPException(status_code=429, detail="Too many failed admin logins; try again in a few minutes")
    if not ADMIN_TOKEN or not hmac.compare_digest(x_admin_token.encode(), ADMIN_TOKEN.encode()):
        fails.append(now)
        _ADMIN_FAILS[ip] = fails
        raise HTTPException(status_code=401, detail="Invalid admin token")
    _ADMIN_FAILS.pop(ip, None)


def _require_device(authorization: str = Header(default="")) -> dict[str, Any]:
    """Validate the per-device bearer token."""
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    device = store.find_device_by_token(token)
    if device is None:
        raise HTTPException(status_code=401, detail="Unknown or revoked device token")
    return device


def _models_for_device(device: dict[str, Any]) -> list[str]:
    """A device's own allow-list (if any), limited to what the gateway can serve."""
    allowed = [m for m in store.device_models(device) if m in ALLOWED_MODELS]
    return allowed or ALLOWED_MODELS


# Transient upstream failures worth one more try: OpenRouter occasionally drops
# a connection mid-response, and hosts briefly return 502/503/504 or 429.
RETRY_STATUSES = {429, 502, 503, 504}
RETRY_ATTEMPTS = int(_env("RETRIES", "2"))


async def _send_with_retry(build: Any, *, stream: bool) -> httpx.Response:
    """Send a request, retrying transient failures before any byte reaches the client."""
    last_exc: Exception | None = None
    for attempt in range(RETRY_ATTEMPTS + 1):
        try:
            if stream:
                response = await client.send(build(), stream=True)
            else:
                response = await client.send(build())
                await response.aread()  # a dropped body raises here, inside the retry
            if response.status_code in RETRY_STATUSES and attempt < RETRY_ATTEMPTS:
                await response.aclose()
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            return response
        except (httpx.TransportError, httpx.RemoteProtocolError) as exc:
            last_exc = exc
            if attempt < RETRY_ATTEMPTS:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
    assert last_exc is not None
    raise last_exc


def _upstream_error(status: int, raw: bytes) -> tuple[dict[str, Any], str]:
    """Readable OpenAI-shaped error from an upstream failure, plus a short log line.

    Provider error bodies describe the request (bad model, context too long,
    no credit); they never contain our key, so pass the message through.
    """
    message = ""
    try:
        data = json.loads(raw.decode("utf-8", "ignore") or "{}")
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            message = str(err.get("message") or "")
            meta = err.get("metadata")
            if isinstance(meta, dict) and meta.get("raw"):
                message = f"{message}: {meta['raw']}" if message else str(meta["raw"])
        elif isinstance(err, str):
            message = err
        elif isinstance(data, dict):
            message = str(data.get("message") or data.get("detail") or "")
    except (ValueError, AttributeError):
        message = raw.decode("utf-8", "ignore").strip()
    message = (message or f"HTTP {status}")[:500]
    return (
        {"error": {"message": f"Upstream error ({status}): {message}", "type": "upstream_error"}},
        f"upstream_{status}: {message}"[:200],
    )


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"ok": True}


@app.get("/")
async def dashboard() -> Any:
    """Serve the small admin dashboard (data calls still need the admin token)."""
    return _page("admin.html")


@app.get("/requests")
async def requests_page() -> Any:
    """Full request log with filters and paging."""
    return _page("requests.html")


@app.get("/conversation")
async def conversation_page() -> Any:
    """One request's full exchange, readable in the browser."""
    return _page("conversation.html")


@app.get("/logs")
async def logs_page() -> Any:
    """Daily conversation-log files and the fine-tuning export."""
    return _page("logs.html")


@app.get("/revoked")
async def revoked_page() -> Any:
    """Archive of revoked devices, kept off the main dashboard."""
    return _page("revoked.html")


@app.get("/assets/{name}")
async def dashboard_asset(name: str) -> Any:
    """Shared dashboard stylesheet and script (public files, no data)."""
    if name not in ("admin.css", "admin.js", "logo.svg", "logo_64.png"):
        raise HTTPException(status_code=404, detail="Not found")
    return _page(name)


def _page(name: str) -> Any:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Dashboard not installed")
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


# The PC installer lives in setup-pc.sh (also usable standalone); /setup.sh
# serves it with this device's gateway URL, token and model filled in.
SETUP_SCRIPT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "setup-pc.sh")


def _public_base(request: Request) -> str:
    base = PUBLIC_URL or str(request.base_url).rstrip("/")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-:\[\]]+", base):
        raise HTTPException(status_code=400, detail="Cannot determine a safe gateway URL; set LIBRETHINKERAGENT_PUBLIC_URL")
    return base


def _setup_params(request: Request, device: dict[str, Any]) -> tuple[str, str, str]:
    """Gateway URL, device token and model to embed in a setup script."""
    base = _public_base(request)
    token = request.headers["authorization"].split(" ", 1)[1].strip()
    allowed = _models_for_device(device)
    # Prefer the gateway default when the device may use it: it is the model
    # that reliably calls apply_document_content in Writer. Otherwise use the
    # device's first allowed model.
    default = DEFAULT_MODEL if DEFAULT_MODEL in allowed else allowed[0]
    model = request.query_params.get("model") or default
    if model not in allowed:
        raise HTTPException(status_code=403, detail=f"Model '{model}' is not permitted for this device")
    return base, token, model


@app.get("/setup/LibreThinkerAgent.oxt")
async def setup_oxt(request: Request) -> Response:
    """The single extension (WriterAgent + token entry); identical for every PC."""
    if not os.path.exists(OXT_PATH):
        raise HTTPException(status_code=404, detail="Extension package not installed on the gateway")
    data = packager.build_oxt(OXT_PATH, _public_base(request), DEFAULT_MODEL)
    return Response(
        data,
        media_type="application/vnd.openofficeorg.extension",
        headers={"Content-Disposition": 'attachment; filename="LibreThinkerAgent.oxt"'},
    )


@app.get("/setup/LibreThinkerMail.xpi")
async def setup_xpi(request: Request, device: dict[str, Any] = Depends(_require_device)) -> Response:
    """The Thunderbird add-on with this device's token and model built in."""
    base, token, model = _setup_params(request, device)
    return Response(
        mailpack.build_xpi(base, token, model),
        media_type="application/x-xpinstall",
        headers={"Content-Disposition": 'attachment; filename="LibreThinkerMail.xpi"', "Cache-Control": "no-store"},
    )


@app.get("/setup.sh")
async def setup_script(request: Request, device: dict[str, Any] = Depends(_require_device)) -> PlainTextResponse:
    """Self-contained installer for one device: curl -H 'Authorization: Bearer TOKEN' URL | bash."""
    base, token, model = _setup_params(request, device)
    with open(SETUP_SCRIPT_PATH, encoding="utf-8") as handle:
        template = handle.read()
    script = (
        template.replace("__GATEWAY__", shlex.quote(base))
        .replace("__TOKEN__", shlex.quote(token))
        .replace("__MODEL__", shlex.quote(model))
    )
    return PlainTextResponse(script)


@app.get("/v1/models")
async def list_models(device: dict[str, Any] = Depends(_require_device)) -> dict[str, Any]:
    """OpenAI-compatible model list, filtered to what this device may use."""
    models = _models_for_device(device)
    return {
        "object": "list",
        "data": [
            {"id": name, "object": "model", "created": 0, "owned_by": "librethinkeragent"}
            for name in models
        ],
    }


@app.post("/v1/chat/completions")
async def chat_completions(
    request: Request, device: dict[str, Any] = Depends(_require_device)
) -> Any:
    """Proxy a chat completion upstream; log metadata and (if enabled) the full exchange."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body")

    model = str(body.get("model") or DEFAULT_MODEL)
    allowed = _models_for_device(device)
    if model not in allowed:
        raise HTTPException(
            status_code=403,
            detail=f"Model '{model}' is not permitted for this device",
        )

    payload = dict(body)
    payload["model"] = model
    stream = bool(payload.get("stream"))
    started = time.monotonic()
    store.touch_device(int(device["id"]))

    provider_name = provider_for(model)
    provider = PROVIDERS[provider_name]
    if provider_name == "openrouter":
        # Route only to hosts that support every parameter we send (tools in
        # particular); otherwise OpenRouter may pick a host that ignores them.
        prefs = payload.get("provider") if isinstance(payload.get("provider"), dict) else {}
        payload["provider"] = {"require_parameters": True, **prefs}
        if (
            REASONING_EFFORT
            and model.startswith(REASONING_MODELS)
            and "reasoning" not in payload
            and "reasoning_effort" not in payload
        ):
            payload["reasoning"] = {"effort": REASONING_EFFORT}
        # Ask for the real cost (cache discounts included) in the usage block.
        payload.setdefault("usage", {"include": True})
        if stream:
            payload.setdefault("stream_options", {"include_usage": True})

    headers = {
        "Authorization": f"Bearer {provider['key']}",
        "Content-Type": "application/json",
        **provider["headers"],
    }
    url = f"{provider['url']}/chat/completions"
    client_name = request.headers.get("x-lta-client", "").strip().lower()[:32]
    keep_text = client_name != "thunderbird" or MAIL_TRANSCRIPTS

    def record(status: int, *, response: dict[str, Any] | None = None, error: str | None = None,
               usage: dict[str, Any] | None = None, upstream_error: Any = None) -> None:
        """One request: the transcript line first, then the metadata row pointing at it."""
        latency = int((time.monotonic() - started) * 1000)
        ref = None
        if transcripts.enabled() and keep_text:
            ref = transcripts.write({
                "device": {"id": int(device["id"]), "name": device["name"]},
                "model": model, "provider": provider_name, "stream": stream,
                "status": status, "latency_ms": latency, "usage": usage or None,
                "request": {k: v for k, v in payload.items() if k not in ("provider", "stream_options", "usage")},
                "response": response, "error": error, "upstream_error": upstream_error,
            })
        fields = usage_fields(model, usage) if usage is not None else {}
        store.log_request(
            device_id=int(device["id"]), device_name=device["name"], model=model, status=status,
            latency_ms=latency, stream=stream, error=error, transcript_ref=ref, **fields,
        )

    try:
        if stream:
            upstream = await _send_with_retry(
                lambda: client.build_request("POST", url, json=payload, headers=headers),
                stream=True,
            )
            if upstream.status_code >= 400:
                raw = await upstream.aread()
                await upstream.aclose()
                content, log_error = _upstream_error(upstream.status_code, raw)
                record(upstream.status_code, error=log_error, upstream_error=content)
                return JSONResponse(content, status_code=upstream.status_code)

            async def relay() -> Any:
                usage: dict[str, Any] = {}
                collected = transcripts.StreamCollector()
                pending = ""
                try:
                    async for chunk in upstream.aiter_bytes():
                        # Best-effort usage capture from SSE data lines.
                        pending += chunk.decode("utf-8", "ignore")
                        lines = pending.split("\n")
                        pending = lines.pop()
                        for line in lines:
                            line = line.strip()
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if not data or data == "[DONE]":
                                continue
                            try:
                                obj = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(obj, dict):
                                continue
                            found = obj.get("usage")
                            if isinstance(found, dict):
                                usage = found
                            collected.feed(obj)
                        yield chunk
                finally:
                    await upstream.aclose()
                    try:
                        record(upstream.status_code, response=collected.result(), usage=usage)
                    except Exception as exc:  # logging must never break the reply
                        print(f"librethinkeragent: logging failed: {exc}", flush=True)

            return StreamingResponse(
                relay(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        response = await _send_with_retry(
            lambda: client.build_request("POST", url, json=payload, headers=headers),
            stream=False,
        )
        if response.status_code >= 400:
            content, log_error = _upstream_error(response.status_code, response.content)
            record(response.status_code, error=log_error, upstream_error=content)
            return JSONResponse(content, status_code=response.status_code)
        usage, reply = {}, None
        if response.headers.get("content-type", "").startswith("application/json"):
            try:
                data = response.json()
                usage = data.get("usage") or {}
                choice = (data.get("choices") or [{}])[0]
                reply = {"message": choice.get("message"), "finish_reason": choice.get("finish_reason")}
            except Exception:
                usage = {}
        record(response.status_code, response=reply, usage=usage)
        return JSONResponse(
            content=response.json() if response.headers.get("content-type", "").startswith("application/json") else {"error": {"message": "Upstream returned a non-JSON response"}},
            status_code=response.status_code,
        )
    except httpx.HTTPError as exc:
        record(502, error=str(exc)[:200])
        raise HTTPException(status_code=502, detail="Upstream request failed")


@app.get("/admin/devices")
async def admin_devices(
    status: str = "all", _: None = Depends(_require_admin)
) -> list[dict[str, Any]]:
    """Devices with their request count and spend. status: active | revoked | all."""
    active = {"active": True, "revoked": False}.get(status)
    return store.list_devices(active=active)


@app.post("/admin/devices")
async def admin_create_device(request: Request, _: None = Depends(_require_admin)) -> dict[str, Any]:
    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name is required")
    models = [m for m in (body.get("models") or []) if m in ALLOWED_MODELS]
    device_id, token = store.create_device(name, models)
    return {"id": device_id, "name": name, "models": models, "token": token}


@app.post("/admin/devices/{device_id}/models")
async def admin_set_models(device_id: int, request: Request, _: None = Depends(_require_admin)) -> dict[str, Any]:
    """Replace a device's model allow-list; an empty list means every gateway model."""
    body = await request.json()
    models = [m for m in (body.get("models") or []) if m in ALLOWED_MODELS]
    if not store.set_device_models(device_id, models):
        raise HTTPException(status_code=404, detail="Device not found")
    return {"id": device_id, "models": models}


@app.post("/admin/devices/{device_id}/revoke")
async def admin_revoke(device_id: int, _: None = Depends(_require_admin)) -> dict[str, Any]:
    if not store.revoke_device(device_id):
        raise HTTPException(status_code=404, detail="Device not found")
    return {"revoked": device_id}


@app.get("/admin/logs")
async def admin_logs(
    limit: int = 100,
    device_id: int | None = None,
    after_id: int | None = None,
    before_id: int | None = None,
    model: str | None = None,
    result: str = "all",
    order: str = "desc",
    _: None = Depends(_require_admin),
) -> list[dict[str, Any]]:
    """Request metadata, newest first. result: all | ok | failed."""
    failed = {"failed": True, "ok": False}.get(result)
    return store.recent_requests(
        limit=limit,
        device_id=device_id,
        after_id=after_id,
        before_id=before_id,
        model=model or None,
        failed=failed,
        oldest_first=order == "asc",
    )


@app.get("/admin/requests/{request_id}/transcript")
async def admin_transcript(request_id: int, _: None = Depends(_require_admin)) -> dict[str, Any]:
    """The full logged exchange for one request (see transcripts.py for the format)."""
    row = store.get_request(request_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Request not found")
    if not row.get("transcript_ref"):
        raise HTTPException(status_code=404, detail="No conversation was saved for this request")
    rec = await asyncio.to_thread(transcripts.read, row["transcript_ref"])
    if rec is None:
        raise HTTPException(status_code=404, detail="The saved conversation file is missing (deleted by TRANSCRIPT_DAYS?)")
    return {"request": row, "transcript": rec}


@app.get("/admin/transcripts")
async def admin_transcript_files(_: None = Depends(_require_admin)) -> dict[str, Any]:
    """Daily conversation-log files, newest first."""
    return {"enabled": transcripts.enabled(), "keep_days": TRANSCRIPT_DAYS, "schema": transcripts.SCHEMA,
            "files": transcripts.files()}


@app.get("/admin/transcripts/file/{name}")
async def admin_transcript_file(name: str, _: None = Depends(_require_admin)) -> Any:
    path = transcripts.file_path(name)
    if path is None:
        raise HTTPException(status_code=404, detail="No such log file")
    media = "application/gzip" if name.endswith(".gz") else "application/x-ndjson"
    return FileResponse(path, media_type=media, filename=name)


@app.get("/admin/transcripts/finetune.jsonl")
async def admin_finetune_export(
    start: str, end: str = "", reasoning: bool = False, _: None = Depends(_require_admin)
) -> StreamingResponse:
    """Successful exchanges from start..end (YYYY-MM-DD) as {"messages", "tools"} lines."""
    end = end or start
    days = [f["day"] for f in transcripts.files() if start <= f["day"] <= end]

    def lines() -> Any:
        for rec in transcripts.iter_records(days):
            ex = transcripts.finetune_example(rec, with_reasoning=reasoning)
            if ex is not None:
                yield (json.dumps(ex, ensure_ascii=False) + "\n").encode("utf-8")

    name = f"lta-finetune-{start}_{end}.jsonl"
    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


RANGES = {"today": None, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": 0}


@app.get("/admin/stats")
async def admin_stats(
    range: str = "7d", tz: int = 0, _: None = Depends(_require_admin)
) -> dict[str, Any]:
    """Usage, cache and cost totals. range: today | 24h | 7d | 30d | all.

    ``tz`` is the viewer's offset from UTC in minutes, so "today" and the daily
    buckets follow their clock.
    """
    if range not in RANGES:
        raise HTTPException(status_code=400, detail="range must be one of " + ", ".join(RANGES))
    now = time.time()
    if range == "today":
        local = now + tz * 60
        since = local - (local % 86400) - tz * 60
    else:
        since = now - RANGES[range] if RANGES[range] else 0
    data = store.stats(since, tz_offset_min=tz)
    data["range"] = range
    data["priced_models"] = sum(1 for m in ALLOWED_MODELS if m in PRICES)
    return data


@app.get("/admin/models")
async def admin_models(_: None = Depends(_require_admin)) -> list[str]:
    return ALLOWED_MODELS
