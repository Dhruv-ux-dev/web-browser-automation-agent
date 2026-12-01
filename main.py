import asyncio
import importlib
import json
import os
import re
import shlex
import threading
import time
from collections import deque

import httpx
import streamlit as st
from mcp.types import CallToolResult, TextContent

from mcp_agent.app import MCPApp
from mcp_agent.agents.agent import Agent
from mcp_agent.config import get_settings
from mcp_agent.workflows.llm.augmented_llm import RequestParams
from mcp_agent.workflows.llm.augmented_llm_openai import OpenAIAugmentedLLM

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

# Limits for the public live demo. Running locally, they are generous enough not to get in the way.
TASK_TIMEOUT = int(os.getenv("TASK_TIMEOUT_SECONDS", "150"))
MAX_STEPS = int(os.getenv("MAX_AGENT_STEPS", "10"))
TASKS_PER_HOUR = int(os.getenv("TASKS_PER_HOUR", "30"))
TASKS_PER_SESSION = int(os.getenv("TASKS_PER_SESSION_PER_HOUR", "6"))
MAX_PROMPT_CHARS = 600

AGENT_INSTRUCTION = """You are a web automation assistant capable of controlling a browser via Playwright.
    - Access websites and perform actions like click, scroll, fill, and type.
    - Gather and parse data from web pages.
    - Take screenshots of targeted elements when relevant.
    - Present concise markdown summaries of content.
    - Chain actions sequentially to complete tasks.
    - Never enter passwords, payment details or personal data, and never submit forms that buy, post or send anything.

Provide a summary report once the instructions have been carried out."""

# Browser tools the agent may use. Playwright MCP also offers tools that run arbitrary code in the server process
# (browser_run_code_unsafe), upload local files (browser_file_upload) or write files, so those stay off.
BROWSER_TOOLS = {
    "browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_click", "browser_type",
    "browser_press_key", "browser_select_option", "browser_hover", "browser_wait_for", "browser_find",
    "browser_fill_form", "browser_handle_dialog", "browser_tabs",
}


class SafeOpenAIAugmentedLLM(OpenAIAugmentedLLM):
    """mcp-agent's allowed_tools only hides tools from the model; a namespaced call such as
    'playwright_browser_run_code_unsafe' would still reach the server. Enforce the allowlist on every call."""

    async def call_tool(self, request, tool_call_id=None):
        name = request.params.name
        local = name[len("playwright_"):] if name.startswith("playwright_") else name
        if local not in BROWSER_TOOLS:
            return CallToolResult(isError=True, content=[TextContent(type="text", text=f"Tool '{name}' is not available.")])
        if request.params.arguments:
            request.params.arguments.pop("filename", None)
        return await super().call_tool(request, tool_call_id)


def pick_gemini_model(api_key: str) -> str:
    """Use GEMINI_MODEL if set, else the newest stable Gemini Flash-Lite model the key can use."""
    if os.getenv("GEMINI_MODEL"):
        return os.environ["GEMINI_MODEL"]
    try:
        res = httpx.get(GEMINI_BASE_URL + "models", headers={"Authorization": f"Bearer {api_key}"}, timeout=15)
        ids = [m["id"].split("/")[-1] for m in res.json().get("data", [])]
    except Exception:
        ids = []
    ranked = []
    for i in ids:
        m = re.fullmatch(r"gemini-(\d+(?:\.\d+)?)-flash(-lite)?", i)
        if m:
            ranked.append((m.group(2) is not None, tuple(int(x) for x in m.group(1).split(".")), i))
    ranked.sort(reverse=True)
    return ranked[0][2] if ranked else "gemini-flash-lite-latest"


def preserve_gemini_thought_signatures():
    """Gemini 3 models return a thought signature with each tool call and reject the next request (HTTP 400)
    unless it is sent back. mcp-agent's OpenAI client drops it, so keep it at the HTTP layer and re-attach it.
    Newer openai releases send through httpx2 instead of httpx, so patch every HTTP client library present."""
    signatures = {}
    for module_name in ("httpx", "httpx2"):
        try:
            module = importlib.import_module(module_name)
        except ImportError:
            continue
        _patch_client_send(module, signatures)


def _patch_client_send(http, signatures):
    original_send = http.AsyncClient.send

    async def send(self, request, **kwargs):
        if request.url.host != "generativelanguage.googleapis.com" or not request.url.path.endswith("/chat/completions"):
            return await original_send(self, request, **kwargs)
        body = json.loads(request.content or b"{}")
        changed = False
        for message in body.get("messages", []):
            # Gemini rejects null where it expects an object ("Value is not a struct: null").
            for key in [k for k, v in message.items() if v is None and k != "content"]:
                del message[key]
                changed = True
            for call in message.get("tool_calls") or []:
                if not call.get("extra_content"):
                    sig = signatures.get(call.get("id"), "skip_thought_signature_validator")
                    call["extra_content"] = {"google": {"thought_signature": sig}}
                    changed = True
        if changed:
            headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
            request = http.Request(request.method, request.url, headers=headers, content=json.dumps(body).encode(),
                                    extensions=request.extensions)
        response = await original_send(self, request, **kwargs)
        await response.aread()
        if response.status_code >= 400:
            print(f"Gemini API error {response.status_code}: {response.text[:500]}", flush=True)
            null_paths = [f"messages[{i}].{k}" for i, m in enumerate(body.get("messages", []))
                          for k, v in m.items() if v is None]
            null_paths += [k for k, v in body.items() if v is None]
            print(f"Request keys: {sorted(body)}; null fields: {null_paths}", flush=True)
            return response
        try:
            for choice in response.json().get("choices", []):
                for call in (choice.get("message") or {}).get("tool_calls") or []:
                    sig = ((call.get("extra_content") or {}).get("google") or {}).get("thought_signature")
                    if sig and call.get("id"):
                        signatures[call["id"]] = sig
        except ValueError:
            pass
        return response

    http.AsyncClient.send = send


def build_settings():
    """Local runs use mcp_agent.config.yaml + secrets as before; the hosted demo is configured from env vars."""
    settings = get_settings()
    gemini_key = os.getenv("GEMINI_API_KEY")
    if gemini_key:
        settings.openai.api_key = gemini_key
        settings.openai.base_url = GEMINI_BASE_URL
        settings.openai.default_model = pick_gemini_model(gemini_key)
        preserve_gemini_thought_signatures()
    settings.mcp.servers["playwright"].allowed_tools = set(BROWSER_TOOLS)
    browser_cmd = os.getenv("PLAYWRIGHT_MCP_COMMAND")
    if browser_cmd:
        parts = shlex.split(browser_cmd)
        server = settings.mcp.servers["playwright"]
        server.command, server.args = parts[0], parts[1:]
        # The MCP stdio client only passes a few safe variables to the server, so hand over where Chromium lives.
        server.env = {**(server.env or {}),
                      **{k: v for k, v in os.environ.items() if k.startswith("PLAYWRIGHT_") and k != "PLAYWRIGHT_MCP_COMMAND"}}
    return settings


class AgentRunner:
    """One browser agent shared by every visitor, running on its own event loop, one task at a time."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.busy = threading.Lock()
        self.recent = deque()
        self.settings = build_settings()
        self.app = MCPApp(name="browser_agent", settings=self.settings)
        self.agent = None
        self.llm = None

    @property
    def model(self):
        return self.settings.openai.default_model

    async def _prepare(self):
        if self.llm is None:
            await self.app.initialize()
            self.agent = Agent(name="browser_operator", instruction=AGENT_INSTRUCTION, server_names=["playwright"],
                               context=self.app.context)
            await self.agent.initialize()
            self.llm = await self.agent.attach_llm(SafeOpenAIAugmentedLLM)

    async def _run(self, message):
        await self._prepare()
        try:
            # No shared history: each task starts fresh, so visitors never see each other's requests.
            params = RequestParams(use_history=False, maxTokens=4000, max_iterations=MAX_STEPS)
            return await asyncio.wait_for(self.llm.generate_str(message=message, request_params=params), TASK_TIMEOUT)
        finally:
            try:
                await self.agent.call_tool("browser_close", {}, server_name="playwright")
            except Exception:
                pass

    def hourly_slots_left(self):
        cutoff = time.time() - 3600
        while self.recent and self.recent[0] < cutoff:
            self.recent.popleft()
        return TASKS_PER_HOUR - len(self.recent)

    def run(self, message):
        if not self.busy.acquire(blocking=False):
            return "Another visitor's task is running right now. Please try again in a minute."
        try:
            if self.hourly_slots_left() <= 0:
                return "The live demo has reached its hourly task limit. Please try again later."
            self.recent.append(time.time())
            future = asyncio.run_coroutine_threadsafe(self._run(message), self.loop)
            result = future.result(TASK_TIMEOUT + 30)
            return result or "The agent stopped without a summary (the model API returned an error). Please try again."
        except (asyncio.TimeoutError, TimeoutError):
            return f"The task took longer than {TASK_TIMEOUT} seconds and was stopped. Try a shorter task."
        except Exception as err:
            return f"Execution error: {err}"
        finally:
            self.busy.release()


@st.cache_resource
def get_runner():
    return AgentRunner()


def has_credentials():
    secrets_file = os.path.join(os.path.dirname(__file__), "mcp_agent.secrets.yaml")
    return bool(os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY") or os.path.exists(secrets_file))


# Setup the UI configuration and design
st.set_page_config(page_title="Browser Automation Agent", page_icon="🌐", layout="wide")

# Header section
st.markdown("<h1 class='main-header'>🌐 Web Browser Agent</h1>", unsafe_allow_html=True)
st.markdown("Automate web navigation, scraping, and interactive page workflows using the Model Context Protocol.")

# Sidebar helper instructions
with st.sidebar:
    st.markdown("### Suggested Operations")

    st.markdown("**Navigation**")
    st.markdown("- Open example.com and tell me the page heading")

    st.markdown("**Interactions**")
    st.markdown("- Open wikipedia.org, search for Model Context Protocol and summarize the first paragraph")

    st.markdown("**Tasks**")
    st.markdown("- Open news.ycombinator.com and list the top 5 story titles")
    st.markdown("- Open a public website, find a relevant article, and summarize its main points")

    st.markdown("---")
    st.markdown("Maintained by **Dhruv Mittal**")
    st.markdown("Source attribution is documented in the README.")
    st.caption("Under the hood: This system leverages Playwright to pilot a headless browser instance.")
    if os.getenv("GEMINI_API_KEY"):
        st.caption(
            f"Live demo: one task at a time, up to {MAX_STEPS} browser steps and {TASK_TIMEOUT}s per task. "
            "Model: Google Gemini through its OpenAI-compatible API."
        )

# Text area for user instructions
command_prompt = st.text_area(
    "Specify Actions",
    max_chars=MAX_PROMPT_CHARS,
    placeholder="Describe what you want the browser agent to do...",
)

if "is_processing" not in st.session_state:
    st.session_state.is_processing = False
if "last_result" not in st.session_state:
    st.session_state.last_result = None
if "task_times" not in st.session_state:
    st.session_state.task_times = []


def trigger_execution():
    st.session_state.is_processing = True


# Action button
st.button(
    "🚀 Execute Command",
    type="primary",
    use_container_width=True,
    disabled=st.session_state.is_processing or not command_prompt.strip(),
    on_click=trigger_execution,
)

# Handle running request
if st.session_state.is_processing:
    now = time.time()
    st.session_state.task_times = [t for t in st.session_state.task_times if t > now - 3600]
    if not has_credentials():
        result = (
            "Authentication required: Set the OPENAI_API_KEY environment variable "
            "or populate mcp_agent.secrets.yaml in the project directory."
        )
    elif len(st.session_state.task_times) >= TASKS_PER_SESSION:
        result = "You have reached the task limit for this hour. Please try again later."
    else:
        st.session_state.task_times.append(now)
        with st.spinner("Automating browser actions... this can take up to a couple of minutes."):
            result = get_runner().run(command_prompt.strip())
    st.session_state.last_result = result
    st.session_state.is_processing = False
    st.rerun()

# Output section
if st.session_state.last_result:
    st.markdown("### Execution Summary")
    st.markdown(st.session_state.last_result)
else:
    st.markdown(
        """<div style='padding: 20px; background-color: #f0f2f6; color: #1f2430; border-radius: 10px;'>
        <h4 style='color: #1f2430;'>Quick Start Guide:</h4>
        <ol>
            <li>Input your instructions for the browsing agent (or pick one from the sidebar)</li>
            <li>Click 'Execute Command' to begin the workflow</li>
            <li>Read the agent's Markdown summary under Execution Summary</li>
        </ol>
        <p><strong>System Features:</strong></p>
        <ul>
            <li>Active browser navigation via Playwright</li>
            <li>Interactive elements interaction (click, text inputs, scrolls)</li>
            <li>Specific area/element screenshot capabilities</li>
            <li>Web page parsing and text extraction</li>
            <li>Multi-step process orchestration</li>
        </ul>
        </div>""",
        unsafe_allow_html=True,
    )

# Page footer
st.markdown("---")
st.markdown("Maintained and customized by **Dhruv Mittal**")
st.write("Powered by Streamlit, and MCP Agent Orchestrator ❤️")
