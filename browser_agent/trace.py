"""What the agent did: one Step per tool call, collected in a Job the UI and the evals read."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from browser_agent.config import BROWSER_TOOLS, WEBDATA_TOOLS


@dataclass
class Step:
    number: int
    server: str
    tool: str
    args: dict
    ok: bool
    seconds: float
    attempt: int = 1
    code: str = ""  # Playwright code the browser ran, as reported by Playwright MCP
    page_url: str = ""
    page_title: str = ""
    detail: str = ""  # short result text, or the error
    screenshot: bytes | None = None
    retried: bool = False


@dataclass
class Job:
    id: str
    task: str
    use_plan: bool = True
    screenshots: bool = True
    status: str = "queued"  # queued, starting, planning, running, retrying, done, failed
    note: str = ""  # a temporary status message, for example while waiting out a rate limit
    plan: list[str] = field(default_factory=list)
    wants_table: bool = False
    steps: list[Step] = field(default_factory=list)
    answer: str = ""
    table: dict | None = None
    error: str = ""
    attempts: int = 0
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    model: str = ""
    started: float = field(default_factory=time.time)
    finished: float | None = None

    @property
    def done(self) -> bool:
        return self.status in ("done", "failed")

    @property
    def seconds(self) -> float:
        return (self.finished or time.time()) - self.started

    def add_usage(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.note = ""
        self.llm_calls += 1
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens

    def tools_used(self) -> list[str]:
        return [step.tool for step in self.steps]


def split_tool_name(name: str) -> tuple[str, str]:
    """'playwright_browser_click' -> ('playwright', 'browser_click'). Bare names are matched to their server."""
    for server in ("playwright", "webdata"):
        if name.startswith(server + "_"):
            return server, name[len(server) + 1:]
    if name in BROWSER_TOOLS:
        return "playwright", name
    if name in WEBDATA_TOOLS:
        return "webdata", name
    return "", name


def result_text(result) -> str:
    return "\n".join(getattr(item, "text", "") or "" for item in (result.content or []) if getattr(item, "text", None))


def parse_playwright_result(text: str) -> dict:
    """Pull the useful parts out of a Playwright MCP result: the code it ran, page URL/title and any error."""
    code = re.search(r"### Ran Playwright code\s*```\w*\n(.*?)```", text, re.S)
    url = re.search(r"^- Page URL: (.+)$", text, re.M)
    title = re.search(r"^- Page Title: (.*)$", text, re.M)
    error = re.search(r"### (?:Error|Result)\s*\n(.+?)(?:\n###|\Z)", text, re.S)
    return {
        "code": code.group(1).strip() if code else "",
        "page_url": url.group(1).strip() if url else "",
        "page_title": title.group(1).strip() if title else "",
        "detail": error.group(1).strip()[:400] if error else "",
    }


def summarize_webdata_result(tool: str, text: str) -> str:
    if tool == "fetch_page":
        status = re.search(r"^HTTP status: (\d+)$", text, re.M)
        title = re.search(r"^Title: (.*)$", text, re.M)
        body = text.split("\n\n", 1)[1] if "\n\n" in text else ""
        parts = [f"HTTP {status.group(1)}" if status else "", f"“{title.group(1).strip()}”" if title else "",
                 f"{len(body):,} characters of text"]
        return " · ".join(p for p in parts if p)
    try:
        data = json.loads(text)
    except ValueError:
        return text[:400]
    if tool == "extract_tables":
        return f"{data.get('table_count', 0)} table(s) from {data.get('url', '')}"
    if tool == "extract_links":
        return f"{data.get('link_count', 0)} link(s) from {data.get('url', '')}"
    if tool == "save_table":
        return data.get("message", "")
    return text[:400]


MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$])")
URL = re.compile(r"https?://[^\s<>()\"'`]+")


def markdown_safe(text: str) -> str:
    """Escape Markdown (and $, which Streamlit renders as maths) so page text shows exactly as it is.
    URLs are left alone so they stay clickable and show without backslashes."""
    parts, last = [], 0
    for match in URL.finditer(text):
        parts.append(MARKDOWN_SPECIAL.sub(r"\\\1", text[last:match.start()]))
        parts.append(match.group(0))
        last = match.end()
    parts.append(MARKDOWN_SPECIAL.sub(r"\\\1", text[last:]))
    return "".join(parts)


def _quote(value, limit: int = 80) -> str:
    text = " ".join(str(value).split())
    return f"“{text if len(text) <= limit else text[: limit - 1] + '…'}”"


def describe_step(step: Step) -> str:
    """A plain-English label for a tool call, for example 'Click “Search button”'."""
    a = step.args or {}
    element = a.get("element") or a.get("target") or "an element"
    labels = {
        "browser_navigate": lambda: f"Open {a.get('url', '')}",
        "browser_navigate_back": lambda: "Go back",
        "browser_snapshot": lambda: "Read the page",
        "browser_click": lambda: f"Click {_quote(element)}",
        "browser_type": lambda: f"Type {_quote(a.get('text', ''))} into {_quote(element)}"
                                + (" and submit" if a.get("submit") else ""),
        "browser_press_key": lambda: f"Press {a.get('key', '')}",
        "browser_select_option": lambda: f"Select {', '.join(map(str, a.get('values', [])))} in {_quote(element)}",
        "browser_hover": lambda: f"Hover over {_quote(element)}",
        "browser_wait_for": lambda: f"Wait for {_quote(a['text'])}" if a.get("text")
                                    else f"Wait {a.get('time', '')} s",
        "browser_find": lambda: f"Find {_quote(a.get('text') or a.get('regex', ''))} on the page",
        "browser_fill_form": lambda: f"Fill {len(a.get('fields', []))} form field(s)",
        "browser_handle_dialog": lambda: "Accept the dialog" if a.get("accept") else "Dismiss the dialog",
        "browser_tabs": lambda: f"Tabs: {a.get('action', '')}",
        "fetch_page": lambda: f"Fetch {a.get('url', '')}",
        "extract_tables": lambda: f"Extract tables from {a.get('url', '')}",
        "extract_links": lambda: f"Extract links from {a.get('url', '')}"
                                 + (f" containing {_quote(a['contains'])}" if a.get("contains") else ""),
        "calculate": lambda: f"Calculate {a.get('expression', '')}",
        "save_table": lambda: f"Save table {_quote(a.get('title', ''))} ({len(a.get('rows') or [])} rows)",
    }
    label = labels.get(step.tool)
    return label() if label else f"{step.tool}({short_args(a)})"


def short_args(args: dict, limit: int = 160) -> str:
    parts = []
    for key, value in (args or {}).items():
        shown = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        parts.append(f"{key}={shown}")
    text = ", ".join(parts)
    return text if len(text) <= limit else text[: limit - 1] + "…"
