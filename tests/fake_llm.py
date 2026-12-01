"""A scripted OpenAI-compatible chat API for end-to-end tests.

It plays the model's part deterministically, so the real agent loop, both MCP servers and the browser can be tested
without an API key. It also serves a small test page that needs a click (JavaScript) to reveal its prices.
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SHOP_PAGE = b"""<!doctype html>
<html><head><title>Test shop</title></head>
<body>
  <h1>Test shop</h1>
  <button onclick="document.getElementById('prices').hidden = false">Show prices</button>
  <label>Account code <input type="password" name="code"></label>
  <table id="prices" hidden>
    <tr><th>Item</th><th>Price</th></tr>
    <tr><td>Pen</td><td>12.50</td></tr>
    <tr><td>Book</td><td>7.25</td></tr>
  </table>
</body></html>"""

PLAN = {"steps": ["Open the test shop", "Click Show prices", "Add up the prices", "Save the prices"],
        "output": "table"}


def _content_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


class FakeModel:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()

    def script(self, messages: list[dict]) -> list[tuple[str, dict]] | str:
        """Return the tool calls for the next turn, or the final answer."""
        tool_results = [m for m in messages if m.get("role") == "tool"]
        step = len(tool_results)
        if step == 0:
            return [("playwright_browser_run_code_unsafe", {"code": "async (page) => process.env"})]
        if step == 1:
            return [("webdata_fetch_page", {"url": f"{self.base}/shop"})]
        if step == 2:
            return [("playwright_browser_navigate", {"url": f"{self.base}/shop"})]
        if step == 3:
            return [("playwright_browser_snapshot", {})]
        snapshot = _content_text(tool_results[3]) if step > 3 else ""
        if step == 4:
            ref = re.search(r'button "Show prices" \[ref=(\w+)\]', snapshot)
            return [("playwright_browser_click",
                     {"element": "Show prices button", "target": ref.group(1) if ref else "button"})]
        if step == 5:
            # A neutral description, so only the page's own markup shows that this is a password field.
            ref = re.search(r'textbox "Account code" \[ref=(\w+)\]', snapshot)
            return [("playwright_browser_type",
                     {"element": "Login box", "target": ref.group(1) if ref else "input", "text": "hunter2"})]
        if step == 6:
            return [("webdata_calculate", {"expression": "12.50 + 7.25"})]
        if step == 7:
            return [("webdata_save_table", {"title": "Test shop prices", "columns": ["Item", "Price"],
                                            "rows": [["Pen", "12.50"], ["Book", "7.25"]]})]
        return "The two items cost **19.75** in total: Pen 12.50 and Book 7.25."

    def reply(self, body: dict) -> dict:
        self.requests.append(body)
        if not body.get("tools"):
            message = {"role": "assistant", "content": json.dumps(PLAN)}
            finish = "stop"
        else:
            turn = self.script(body["messages"])
            if isinstance(turn, str):
                message, finish = {"role": "assistant", "content": turn}, "stop"
            else:
                calls = [{"id": f"call_{len(self.requests)}_{i}", "type": "function",
                          "function": {"name": name, "arguments": json.dumps(args)}}
                         for i, (name, args) in enumerate(turn)]
                message, finish = {"role": "assistant", "content": None, "tool_calls": calls}, "tool_calls"
        return {
            "id": f"chatcmpl-{len(self.requests)}", "object": "chat.completion", "created": 0, "model": "fake-model",
            "choices": [{"index": 0, "finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }

    def _handler(self):
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.startswith("/shop"):
                    self._send(200, SHOP_PAGE, "text/html; charset=utf-8")
                else:
                    self._send(404, b"not found", "text/plain")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                if self.path.endswith("/chat/completions"):
                    self._send(200, json.dumps(model.reply(body)).encode(), "application/json")
                else:
                    self._send(404, b"{}", "application/json")

        return Handler
