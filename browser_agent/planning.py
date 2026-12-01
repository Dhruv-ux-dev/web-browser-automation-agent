"""Planner prompt and parsing. A short plan first makes the executor's steps more focused and shows the user
what the agent intends to do before it starts clicking."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

PLANNER_INSTRUCTION = """You plan web tasks for a browser agent. You do not browse yourself.

The agent has two MCP servers:
- playwright: a real headless browser (navigate, read the page, click, type, select options, press keys).
- webdata: fast tools without a browser: fetch_page (readable text of a static page), extract_tables (HTML tables
  as rows), extract_links, calculate (exact arithmetic) and save_table (results the user can download).

Reply with JSON only, no other text:
{"steps": ["step 1", "step 2"], "output": "text"}

Rules:
- 1 to 5 short, concrete steps. Name the website or URL to start from when you know it.
- Prefer webdata tools for static pages and tables; plan browser steps when the page needs clicks, typing,
  forms or JavaScript.
- Plan a calculate step for any total, average, difference or percentage.
- "output" is "table" when the user wants a list of items, rows, a comparison or data to download; otherwise "text".
  For "table", the last step saves the rows with save_table.
- Never plan to enter passwords, payment details or personal data, or to submit purchases, posts or messages."""

TABLE_WORDS = re.compile(r"\b(table|csv|spreadsheet|export|download|list (?:of|all|the)|top \d+|compare)\b", re.I)


@dataclass
class Plan:
    steps: list[str]
    output: str = "text"


def _first_json_object(text: str) -> str | None:
    start = text.find("{")
    while start != -1:
        depth, in_string, escaped = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
            elif ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start: i + 1]
        start = text.find("{", start + 1)
    return None


def parse_plan(text: str) -> Plan | None:
    """Parse the planner's reply. Accepts JSON (optionally in a code fence) or, failing that, a numbered list."""
    if not text or not text.strip():
        return None
    raw = _first_json_object(text)
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("steps"), list):
            steps = [" ".join(str(s).split()) for s in data["steps"] if str(s).strip()][:6]
            if steps:
                output = "table" if str(data.get("output", "text")).lower() == "table" else "text"
                return Plan(steps, output)
    numbered = re.findall(r"^\s*(?:\d+[.)]|[-*])\s+(.+)$", text, re.M)
    steps = [" ".join(s.split()) for s in numbered if s.strip()][:6]
    return Plan(steps) if steps else None


def wants_table(task: str) -> bool:
    return bool(TABLE_WORDS.search(task))


def executor_prompt(task: str, plan: Plan | None, table: bool, previous_error: str = "") -> str:
    lines = [f"Task: {task}"]
    if plan and plan.steps:
        lines += ["", "Plan (adapt it if a step fails):"] + [f"{i}. {step}" for i, step in enumerate(plan.steps, 1)]
    if table:
        lines += ["", "The user wants data: call webdata_save_table once with the final rows before you answer."]
    if previous_error:
        lines += [
            "", f"A previous attempt failed: {previous_error}",
            "The browser was reset. Try a different approach; the webdata tools are faster for static pages.",
        ]
    return "\n".join(lines)
