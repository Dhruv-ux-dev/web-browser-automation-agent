import asyncio
import importlib
import json

import pytest

from browser_agent import llm_http

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
OTHER_URL = "https://llm.example/v1/chat/completions"


def test_fix_gemini_body_reattaches_signatures_and_drops_nulls():
    llm_http._signatures["call_1"] = "SIG"
    body = {"model": "m", "tools": None, "messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": None, "audio": None, "function_call": None,
         "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{}"},
                         "extra_content": None},
                        {"id": "call_2", "type": "function", "function": {"name": "g", "arguments": "{}"}}]},
    ]}
    assert llm_http.fix_gemini_body(body)
    assert set(body) == {"model", "messages"}
    assistant = body["messages"][1]
    assert set(assistant) == {"role", "content", "tool_calls"}
    assert assistant["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "SIG"}}
    assert assistant["tool_calls"][1]["extra_content"] == {"google": {"thought_signature": llm_http.SKIP_SIGNATURE}}
    assert not llm_http.fix_gemini_body(body)


def completion(tool_call_id=None):
    message = {"role": "assistant", "content": "ok"}
    if tool_call_id:
        message["tool_calls"] = [{"id": tool_call_id, "type": "function",
                                  "function": {"name": "f", "arguments": "{}"},
                                  "extra_content": {"google": {"thought_signature": "FROM-GEMINI"}}}]
    return {"choices": [{"index": 0, "message": message}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}


@pytest.mark.parametrize("module_name", ["httpx", "httpx2"])
def test_patched_client_reports_usage_errors_and_fixes_gemini_requests(module_name):
    http = pytest.importorskip(module_name) if module_name == "httpx2" else importlib.import_module(module_name)
    llm_http.install()
    sent, usage, errors = [], [], []
    llm_http.set_observers(usage=lambda p, c: usage.append((p, c)), error=lambda s, t: errors.append(s))

    def handler(request):
        body = json.loads(request.content)
        sent.append((str(request.url), body))
        if body.get("fail"):
            return http.Response(400, json={"error": {"message": "bad"}})
        return http.Response(200, json=completion("call_9" if request.url.host == llm_http.GEMINI_HOST else None))

    async def calls():
        async with http.AsyncClient(transport=http.MockTransport(handler)) as client:
            tool_turn = {"role": "assistant", "content": None,
                         "tool_calls": [{"id": "call_9", "type": "function", "function": {"name": "f"}}]}
            await client.post(GEMINI_URL, json={"messages": [{"role": "user", "content": "hi"}]})
            await client.post(GEMINI_URL, json={"messages": [tool_turn]})
            await client.post(OTHER_URL, json={"messages": [tool_turn]})
            await client.post(OTHER_URL, json={"fail": True, "messages": []})

    try:
        asyncio.run(calls())
    finally:
        llm_http.set_observers()

    # The signature Gemini returned on the first call goes back with the tool call on the second.
    assert sent[1][1]["messages"][0]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "FROM-GEMINI"
    # Other providers' requests are left alone.
    assert "extra_content" not in sent[2][1]["messages"][0]["tool_calls"][0]
    assert usage == [(7, 3), (7, 3), (7, 3)]
    assert errors == [400]


GEMINI_429 = (
    '[{"error": {"code": 429, "message": "You exceeded your current quota. Please retry in 7.5s.", '
    '"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}]}}]'
)


@pytest.mark.parametrize(
    ("status", "body", "headers", "expected"),
    [
        (429, GEMINI_429, {}, 7.0),
        (429, "Please retry in 12.5s.", {}, 12.5),
        (429, "slow down", {"retry-after": "3"}, 3.0),
        (429, "slow down", {}, llm_http.DEFAULT_WAIT),
        (429, '"retryDelay": "900s"', {}, llm_http.MAX_WAIT),
        (429, '"retryDelay": "0s"', {}, llm_http.MIN_WAIT),
        (429, '"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"', {}, None),
        (500, GEMINI_429, {}, None),
    ],
)
def test_retry_delay(status, body, headers, expected):
    assert llm_http.retry_delay(status, body, headers) == expected


def test_rate_limited_requests_are_retried_after_the_delay(monkeypatch):
    import httpx

    llm_http.install()
    waits, slept, calls = [], [], []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(llm_http.asyncio, "sleep", fake_sleep)
    llm_http.set_observers(wait=waits.append)

    def handler(request):
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(429, text=GEMINI_429)
        return httpx.Response(200, json=completion())

    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await client.post(OTHER_URL, json={"messages": []})

    try:
        response = asyncio.run(call())
    finally:
        llm_http.set_observers()
    assert response.status_code == 200 and len(calls) == 3
    assert waits == [7.0, 7.0] and slept == [7.0, 7.0]


def test_daily_quota_errors_are_not_retried(monkeypatch):
    import httpx

    llm_http.install()
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429, text='{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}')

    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await client.post(OTHER_URL, json={"messages": []})

    assert asyncio.run(call()).status_code == 429 and len(calls) == 1
