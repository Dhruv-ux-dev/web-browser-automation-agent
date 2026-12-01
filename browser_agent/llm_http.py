"""Hooks on the HTTP layer under the OpenAI client.

1. Usage: every chat-completion response reports its token usage to an observer, so each job can show how many
   model calls and tokens it took, whichever provider is behind the OpenAI-compatible API.
2. Rate limits: a 429 response is retried after the delay the provider asks for (Gemini's free tier allows only a
   few requests per minute), unless the daily quota is used up.
3. Gemini compatibility. Gemini 3 models return a thought signature with each tool call and reject the next request
   (HTTP 400) unless it is sent back, and they reject null where they expect an object. mcp-agent's OpenAI client
   drops the signature and sends some null fields, so the request body is fixed here before it leaves.

Newer openai releases send requests through httpx2 instead of httpx, so both are patched when installed.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from collections.abc import Callable

GEMINI_HOST = "generativelanguage.googleapis.com"
SKIP_SIGNATURE = "skip_thought_signature_validator"

RATE_LIMIT_RETRIES = 3
MIN_WAIT, MAX_WAIT, DEFAULT_WAIT = 1.0, 60.0, 20.0

UsageObserver = Callable[[int, int], None]
ErrorObserver = Callable[[int, str], None]
WaitObserver = Callable[[float], None]

_observers: dict[str, Callable | None] = {"usage": None, "error": None, "wait": None}
_signatures: dict[str, str] = {}


def set_observers(usage: UsageObserver | None = None, error: ErrorObserver | None = None,
                  wait: WaitObserver | None = None) -> None:
    _observers["usage"], _observers["error"], _observers["wait"] = usage, error, wait


def fix_gemini_body(body: dict) -> bool:
    """Re-attach thought signatures and drop null fields (for example "tools": null when an agent has no tools).
    Returns True if the body changed."""
    changed = False
    for key in [k for k, v in body.items() if v is None]:
        del body[key]
        changed = True
    for message in body.get("messages", []):
        for key in [k for k, v in message.items() if v is None and k != "content"]:
            del message[key]
            changed = True
        for call in message.get("tool_calls") or []:
            if not call.get("extra_content"):
                signature = _signatures.get(call.get("id"), SKIP_SIGNATURE)
                call["extra_content"] = {"google": {"thought_signature": signature}}
                changed = True
    return changed


def remember_signatures(payload: dict) -> None:
    for choice in payload.get("choices", []):
        for call in (choice.get("message") or {}).get("tool_calls") or []:
            signature = ((call.get("extra_content") or {}).get("google") or {}).get("thought_signature")
            if signature and call.get("id"):
                _signatures[call["id"]] = signature


def retry_delay(status: int, body: str, headers) -> float | None:
    """Seconds to wait before retrying a rate-limited request, or None when waiting will not help
    (not a 429, or the daily quota is used up)."""
    if status != 429 or "PerDay" in body:
        return None
    match = (re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', body)
             or re.search(r"retry in (\d+(?:\.\d+)?)\s*s", body, re.I))
    if match:
        seconds = float(match.group(1))
    else:
        try:
            seconds = float(headers.get("retry-after", DEFAULT_WAIT))
        except (TypeError, ValueError):
            seconds = DEFAULT_WAIT
    return min(max(seconds, MIN_WAIT), MAX_WAIT)


def _report(response_status: int, payload: dict | None, text: str) -> None:
    if response_status >= 400:
        if _observers["error"]:
            _observers["error"](response_status, text[:500])
        return
    usage = (payload or {}).get("usage") or {}
    if _observers["usage"]:
        _observers["usage"](int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))


def _patch(http) -> None:
    client_class = http.AsyncClient
    if getattr(client_class, "_browser_agent_patched", False):
        return
    original_send = client_class.send

    async def send(self, request, **kwargs):
        if not request.url.path.endswith("/chat/completions"):
            return await original_send(self, request, **kwargs)
        if request.url.host == GEMINI_HOST:
            body = json.loads(request.content or b"{}")
            if fix_gemini_body(body):
                headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
                request = http.Request(request.method, request.url, headers=headers,
                                       content=json.dumps(body).encode(), extensions=request.extensions)
        for attempt in range(RATE_LIMIT_RETRIES + 1):
            response = await original_send(self, request, **kwargs)
            await response.aread()
            delay = retry_delay(response.status_code, response.text, response.headers)
            if delay is None or attempt == RATE_LIMIT_RETRIES:
                break
            print(f"Model API rate limit; retrying in {delay:.0f}s", flush=True)
            if _observers["wait"]:
                _observers["wait"](delay)
            await asyncio.sleep(delay)
        payload = None
        try:
            payload = response.json()
        except ValueError:
            pass
        if response.status_code >= 400:
            print(f"Model API error {response.status_code}: {response.text[:500]}", flush=True)
        elif request.url.host == GEMINI_HOST and isinstance(payload, dict):
            remember_signatures(payload)
        _report(response.status_code, payload if isinstance(payload, dict) else None, response.text)
        return response

    client_class.send = send
    client_class._browser_agent_patched = True


def install() -> None:
    for name in ("httpx", "httpx2"):
        try:
            _patch(importlib.import_module(name))
        except ImportError:
            continue
