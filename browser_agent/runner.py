"""Runs browser-agent jobs: plan the task, execute it with a traced tool loop, retry once if it fails."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import threading
import time
import uuid
from collections import OrderedDict, deque

from mcp.types import CallToolResult, TextContent
from mcp_agent.agents.agent import Agent
from mcp_agent.app import MCPApp
from mcp_agent.workflows.llm.augmented_llm import RequestParams
from mcp_agent.workflows.llm.augmented_llm_openai import OpenAIAugmentedLLM

from browser_agent import llm_http
from browser_agent.config import (
    ALLOWED_TOOLS,
    MAX_STEPS,
    PAGE_CHANGING_TOOLS,
    TASK_TIMEOUT,
    TASKS_PER_HOUR,
    build_settings,
)
from browser_agent.planning import PLANNER_INSTRUCTION, Plan, executor_prompt, parse_plan, wants_table
from browser_agent.trace import (
    Job,
    Step,
    parse_playwright_result,
    result_text,
    split_tool_name,
    summarize_webdata_result,
)

AGENT_INSTRUCTION = """You are a web automation agent. You control a real headless browser through the Playwright
MCP tools (names start with playwright_) and you have a fast webdata MCP server (names start with webdata_).

How to work:
- Follow the plan when one is given, and adapt when a step fails.
- For static pages (articles, docs, listings, tables) prefer webdata_fetch_page, webdata_extract_tables and
  webdata_extract_links: they are much faster than the browser.
- Use the browser for pages that need JavaScript, clicks, typing, selecting options or several pages. Read the page
  with playwright_browser_snapshot before you click. To click, type or select, pass `target` = the element's ref
  from the latest snapshot (for example "e12", the value inside [ref=...]) and `element` = a short description.
- Use webdata_calculate for every total, average, difference or percentage instead of doing the maths yourself.
- When the user asks for a list, table, comparison or data, call webdata_save_table once with the final rows.
- If a tool fails, try a different approach (another element, the webdata tools, another page) instead of
  repeating the same call.
- Never enter passwords, payment details or personal data, and never submit forms that buy, post, send or sign in.
  If the task asks for that, explain that you cannot do it.

Finish with a concise Markdown answer to the user's request, quoting exact values from the page."""

STARTUP_TIMEOUT = 300
TRANSIENT_ERRORS = ("timeout", "timed out", "target closed", "net::err_", "econnreset", "connection reset")
KEEP_JOBS = 20
KEEP_SCREENSHOTS_FOR = 5

# Typing guard: the agent never enters passwords, one-time codes or card details, even if the model ignores its
# instructions. Fields are checked by their description and by the page's own markup.
TYPING_TOOLS = {"browser_type", "browser_fill_form"}
SENSITIVE_WORDS = re.compile(
    r"password|passcode|passphrase|\bpin\b|one[- ]time (?:code|password)|\botp\b|card number|credit card|debit card|\bcvv\b|\bcvc\b|security code",
    re.I,
)
SENSITIVE_FIELD_CHECK = "(el) => el.type === 'password' || /password|one-time-code|cc-/.test(el.autocomplete || '')"
REFUSAL = ("Refused: this field asks for a password, a one-time code or payment details. The agent never enters "
           "these. Do not try another way of entering it; tell the user you cannot sign in or pay for them.")


def error_result(text: str) -> CallToolResult:
    return CallToolResult(isError=True, content=[TextContent(type="text", text=text)])


def typed_fields(tool: str, args: dict) -> list[dict]:
    """The fields a typing call would fill: browser_type has one, browser_fill_form a list (text boxes only)."""
    if tool == "browser_type":
        return [args]
    if tool == "browser_fill_form":
        return [f for f in args.get("fields") or [] if isinstance(f, dict) and f.get("type", "textbox") == "textbox"]
    return []


def redacted(tool: str, args: dict) -> dict:
    """A copy of the arguments with typed values hidden, for steps the guard refused."""
    if tool == "browser_type":
        return {**args, "text": "••••••"}
    if tool == "browser_fill_form":
        return {**args, "fields": [{**f, "value": "••••••"} if isinstance(f, dict) else f
                                   for f in args.get("fields") or []]}
    return args


def table_from_result(result) -> dict | None:
    data = getattr(result, "structuredContent", None)
    if not isinstance(data, dict) or "rows" not in data:
        try:
            data = json.loads(result_text(result))
        except ValueError:
            return None
    if isinstance(data, dict) and isinstance(data.get("columns"), list) and isinstance(data.get("rows"), list):
        return data
    return None


class TracingLLM(OpenAIAugmentedLLM):
    """Enforces the tool allowlist, runs browser calls one at a time, retries transient failures once, and records
    every call on the current job, with a screenshot after each page-changing browser action.

    mcp-agent's allowed_tools only hides tools from the model; a namespaced call such as
    'playwright_browser_run_code_unsafe' would still reach the server, so the allowlist is enforced here."""

    job: Job | None = None
    attempt: int = 1
    _browser_lock: asyncio.Lock | None = None

    async def call_tool(self, request, tool_call_id=None):
        server, tool = split_tool_name(request.params.name)
        args = dict(request.params.arguments or {})
        if tool not in ALLOWED_TOOLS.get(server, set()):
            self._record(server or "unknown", tool, args, ok=False, seconds=0.0,
                         detail="Blocked: this tool is not available to the agent.")
            return error_result(f"Tool '{request.params.name}' is not available.")
        args.pop("filename", None)  # Playwright tools can write files; keep them from doing so.
        request.params.arguments = args

        if self._browser_lock is None:
            self._browser_lock = asyncio.Lock()
        lock = self._browser_lock if server == "playwright" else contextlib.nullcontext()
        async with lock:
            if server == "playwright" and tool in TYPING_TOOLS and await self._sensitive(tool, args):
                self._record(server, tool, redacted(tool, args), ok=False, seconds=0.0,
                             detail="Blocked: the agent does not enter passwords, one-time codes or payment details.")
                return error_result(REFUSAL)
            started = time.monotonic()
            result = await super().call_tool(request, tool_call_id)
            retried = False
            if result.isError and any(word in result_text(result).lower() for word in TRANSIENT_ERRORS):
                await asyncio.sleep(1)
                result = await super().call_tool(request, tool_call_id)
                retried = True
            step = self._record(server, tool, args, ok=not result.isError, seconds=time.monotonic() - started,
                                retried=retried, result=result)
            if (step and step.ok and server == "playwright" and tool in PAGE_CHANGING_TOOLS
                    and self.job is not None and self.job.screenshots):
                step.screenshot = await self._screenshot()
        return result

    async def _sensitive(self, tool: str, args: dict) -> bool:
        """True if any field this call would type into is a password, one-time-code or card field."""
        for field in typed_fields(tool, args):
            described = " ".join(str(field.get(key, "")) for key in ("element", "name"))
            if SENSITIVE_WORDS.search(described):
                return True
            target = field.get("target")
            if not target:
                continue
            try:
                check = await self.agent.call_tool(
                    "playwright_browser_evaluate",
                    {"element": "form field", "target": str(target), "function": SENSITIVE_FIELD_CHECK},
                )
            except Exception:
                continue
            if not check.isError and re.search(r"### Result\s*\n\s*true\b", result_text(check)):
                return True
        return False

    def _record(self, server, tool, args, ok, seconds, detail="", retried=False, result=None) -> Step | None:
        job = self.job
        if job is None:
            return None
        step = Step(number=len(job.steps) + 1, server=server, tool=tool, args=args, ok=ok, seconds=seconds,
                    attempt=self.attempt, retried=retried, detail=detail)
        if result is not None:
            text = result_text(result)
            if server == "playwright":
                info = parse_playwright_result(text)
                step.code, step.page_url, step.page_title = info["code"], info["page_url"], info["page_title"]
                step.detail = info["detail"] or ("" if ok else text[:400])
            else:
                step.detail = summarize_webdata_result(tool, text) if ok else text[:400]
                if ok and tool == "save_table":
                    job.table = table_from_result(result) or job.table
        job.steps.append(step)
        return step

    async def _screenshot(self) -> bytes | None:
        try:
            result = await self.agent.call_tool("playwright_browser_take_screenshot", {"type": "jpeg"})
        except Exception:
            return None
        for item in result.content or []:
            if getattr(item, "type", "") == "image" and getattr(item, "data", None):
                return base64.b64decode(item.data)
        return None


class AgentRunner:
    """One browser agent shared by every visitor. Jobs run one at a time on the runner's own event-loop thread, so
    a Streamlit rerun or a closed tab never leaves a half-finished job holding the browser."""

    def __init__(self):
        llm_http.install()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True, name="agent-loop").start()
        self.busy = threading.Lock()
        self.recent: deque[float] = deque()
        self.jobs: OrderedDict[str, Job] = OrderedDict()
        self.settings = build_settings()
        self.app = MCPApp(name="browser_agent", settings=self.settings)
        self.agent: Agent | None = None
        self.llm: TracingLLM | None = None
        self.planner: OpenAIAugmentedLLM | None = None
        self.tools: dict[str, list[str]] = {}
        self._prepare_lock: asyncio.Lock | None = None
        # Start the MCP servers in the background so the first visitor does not wait for them.
        self.warm_up = asyncio.run_coroutine_threadsafe(self._prepare(), self.loop)

    @property
    def model(self) -> str:
        return self.settings.openai.default_model or ""

    async def _prepare(self) -> None:
        if self._prepare_lock is None:
            self._prepare_lock = asyncio.Lock()
        async with self._prepare_lock:
            if self.llm is not None:
                return
            await self.app.initialize()
            context = self.app.context
            agent = Agent(name="browser_operator", instruction=AGENT_INSTRUCTION,
                          server_names=["playwright", "webdata"], context=context)
            await agent.initialize()
            planner = Agent(name="planner", instruction=PLANNER_INSTRUCTION, server_names=[], context=context)
            await planner.initialize()
            tools: dict[str, list[str]] = {}
            for listed in (await agent.list_tools()).tools:
                server, tool = split_tool_name(listed.name)
                tools.setdefault(server, []).append(tool)
            self.tools = tools
            self.agent, self.planner = agent, await planner.attach_llm(OpenAIAugmentedLLM)
            self.llm = await agent.attach_llm(TracingLLM)

    def hourly_slots_left(self) -> int:
        cutoff = time.time() - 3600
        while self.recent and self.recent[0] < cutoff:
            self.recent.popleft()
        return TASKS_PER_HOUR - len(self.recent)

    def start(self, task: str, use_plan: bool = True, screenshots: bool = True) -> Job | str:
        """Start a job and return it, or return a message saying why it cannot start now."""
        if not self.busy.acquire(blocking=False):
            return "Another visitor's task is running right now. Please try again in a minute."
        if self.hourly_slots_left() <= 0:
            self.busy.release()
            return "The live demo has reached its hourly task limit. Please try again later."
        self.recent.append(time.time())
        job = Job(id=uuid.uuid4().hex[:12], task=task, use_plan=use_plan, screenshots=screenshots, model=self.model)
        self._remember(job)
        asyncio.run_coroutine_threadsafe(self._run_job(job), self.loop)
        return job

    def run(self, task: str, use_plan: bool = True, screenshots: bool = True) -> Job | str:
        """Start a job and wait for it (used by the evals)."""
        job = self.start(task, use_plan, screenshots)
        if isinstance(job, str):
            return job
        while not job.done:
            time.sleep(0.5)
        return job

    def get(self, job_id: str | None) -> Job | None:
        return self.jobs.get(job_id) if job_id else None

    def _remember(self, job: Job) -> None:
        self.jobs[job.id] = job
        while len(self.jobs) > KEEP_JOBS:
            self.jobs.popitem(last=False)
        for old in list(self.jobs.values())[:-KEEP_SCREENSHOTS_FOR]:
            for step in old.steps:
                step.screenshot = None

    async def _run_job(self, job: Job) -> None:
        try:
            # Starting the MCP servers can be slow on a small instance; it does not count against the task's time.
            job.status = "starting"
            await asyncio.wait_for(self._prepare(), timeout=STARTUP_TIMEOUT)
            await asyncio.wait_for(self._execute(job, time.time() + TASK_TIMEOUT), timeout=TASK_TIMEOUT)
        except asyncio.TimeoutError:
            job.error = (
                "The MCP servers did not start in time. Please try again." if job.status == "starting"
                else f"The task took longer than {TASK_TIMEOUT} seconds and was stopped. Try a shorter task."
            )
        except Exception as err:
            job.error = f"{type(err).__name__}: {err}"
        finally:
            llm_http.set_observers()
            if self.llm is not None:
                self.llm.job = None
            await self._close_browser()
            if not job.answer and not job.error:
                job.error = "The agent stopped without an answer."
            job.finished = time.time()
            job.status = "done" if job.answer else "failed"
            self.busy.release()

    async def _close_browser(self) -> None:
        if self.agent is not None:
            with contextlib.suppress(Exception):
                await self.agent.call_tool("playwright_browser_close", {})

    async def _plan(self, job: Job) -> Plan | None:
        job.status = "planning"
        try:
            reply = await self.planner.generate_str(
                message=f"Task: {job.task}",
                request_params=RequestParams(use_history=False, maxTokens=1500, max_iterations=1),
            )
        except Exception:
            return None
        plan = parse_plan(reply)
        if plan:
            job.plan = plan.steps
        return plan

    async def _execute(self, job: Job, deadline: float) -> None:
        api_error = {"text": ""}

        def on_error(status: int, text: str) -> None:
            api_error["text"] = f"model API error {status}: {' '.join(text.split())[:200]}"

        def on_wait(seconds: float) -> None:
            job.note = f"The model's rate limit was reached; retrying in {seconds:.0f}s…"

        llm_http.set_observers(usage=job.add_usage, error=on_error, wait=on_wait)
        plan =await self._plan(job) if job.use_plan else None
        job.wants_table = bool(plan and plan.output == "table") or wants_table(job.task)

        llm = self.llm
        llm.job = job
        answer, previous_error = "", ""
        for attempt in (1, 2):
            job.attempts, llm.attempt = attempt, attempt
            job.status = "running" if attempt == 1 else "retrying"
            llm.history.clear()
            api_error["text"] = ""
            try:
                answer = await llm.generate_str(
                    message=executor_prompt(job.task, plan, job.wants_table, previous_error),
                    request_params=RequestParams(use_history=True, maxTokens=4000, max_iterations=MAX_STEPS),
                )
            except Exception as err:
                answer = ""
                api_error["text"] = api_error["text"] or f"{type(err).__name__}: {err}"
            if not answer.strip() and not api_error["text"] and job.steps:
                # It used every step without answering: ask for the best answer from what it has seen.
                with contextlib.suppress(Exception):
                    answer = await llm.generate_str(
                        message="You are out of steps. Do not call any more tools. Answer now with what you found.",
                        request_params=RequestParams(use_history=True, maxTokens=3000, max_iterations=2),
                    )
            if answer.strip():
                break
            previous_error = api_error["text"] or "the model stopped without an answer"
            job.error = previous_error
            if attempt == 2 or deadline - time.time() < 45:
                break
            await self._close_browser()

        if answer.strip() and job.wants_table and job.table is None and deadline - time.time() > 20:
            with contextlib.suppress(Exception):
                await llm.generate_str(
                    message="Call webdata_save_table now with the rows from your answer, using clear column names. "
                            "Then reply with one short sentence.",
                    request_params=RequestParams(use_history=True, maxTokens=3000, max_iterations=3),
                )
        job.answer = answer.strip()
        if job.answer:
            job.error = ""
