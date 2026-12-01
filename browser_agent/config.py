"""Settings, limits and the tools the agent is allowed to use."""

from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

import httpx
from mcp_agent.config import MCPServerSettings, get_settings

REPO_ROOT = Path(__file__).resolve().parent.parent
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

# Limits for the public live demo. Running locally, they are generous enough not to get in the way.
TASK_TIMEOUT = int(os.getenv("TASK_TIMEOUT_SECONDS", "180"))
MAX_STEPS = int(os.getenv("MAX_AGENT_STEPS", "12"))
TASKS_PER_HOUR = int(os.getenv("TASKS_PER_HOUR", "30"))
TASKS_PER_SESSION = int(os.getenv("TASKS_PER_SESSION_PER_HOUR", "6"))
MAX_PROMPT_CHARS = 600

# Browser tools the agent may use. Playwright MCP also offers tools that run arbitrary code in the server process
# (browser_run_code_unsafe), upload local files (browser_file_upload) or write files, so those stay off.
BROWSER_TOOLS = {
    "browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_click", "browser_type",
    "browser_press_key", "browser_select_option", "browser_hover", "browser_wait_for", "browser_find",
    "browser_fill_form", "browser_handle_dialog", "browser_tabs",
}
# Browser tools that can change what the page shows; the agent takes a screenshot after each of them.
PAGE_CHANGING_TOOLS = {
    "browser_navigate", "browser_navigate_back", "browser_click", "browser_type", "browser_press_key",
    "browser_select_option", "browser_fill_form", "browser_handle_dialog", "browser_tabs", "browser_wait_for",
}
WEBDATA_TOOLS = {"fetch_page", "extract_tables", "extract_links", "calculate", "save_table"}
ALLOWED_TOOLS = {"playwright": BROWSER_TOOLS, "webdata": WEBDATA_TOOLS}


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
    for model_id in ids:
        match = re.fullmatch(r"gemini-(\d+(?:\.\d+)?)-flash(-lite)?", model_id)
        if match:
            ranked.append((match.group(2) is not None, tuple(int(x) for x in match.group(1).split(".")), model_id))
    ranked.sort(reverse=True)
    return ranked[0][2] if ranked else "gemini-flash-lite-latest"


def provider() -> str:
    if os.getenv("GEMINI_API_KEY"):
        return "gemini"
    if os.getenv("LLM_BASE_URL"):
        return "openai-compatible"
    return "openai"


def has_credentials() -> bool:
    return bool(
        os.getenv("GEMINI_API_KEY") or os.getenv("LLM_BASE_URL") or os.getenv("OPENAI_API_KEY")
        or (REPO_ROOT / "mcp_agent.secrets.yaml").exists()
    )


def build_settings():
    """Local runs use mcp_agent.config.yaml + secrets as before; the hosted demo is configured from env vars:
    GEMINI_API_KEY (and optional GEMINI_MODEL), or LLM_BASE_URL/LLM_API_KEY/LLM_MODEL for any OpenAI-compatible
    endpoint, plus PLAYWRIGHT_MCP_COMMAND to choose how the Playwright MCP server starts."""
    settings = get_settings(config_path=str(REPO_ROOT / "mcp_agent.config.yaml"))
    if os.getenv("GEMINI_API_KEY"):
        settings.openai.api_key = os.environ["GEMINI_API_KEY"]
        settings.openai.base_url = GEMINI_BASE_URL
        settings.openai.default_model = pick_gemini_model(os.environ["GEMINI_API_KEY"])
    elif os.getenv("LLM_BASE_URL"):
        settings.openai.api_key = os.getenv("LLM_API_KEY", "not-needed")
        settings.openai.base_url = os.environ["LLM_BASE_URL"]
        settings.openai.default_model = os.getenv("LLM_MODEL", settings.openai.default_model)

    servers = settings.mcp.servers
    playwright = servers["playwright"]
    playwright.allowed_tools = set(BROWSER_TOOLS)
    if os.getenv("PLAYWRIGHT_MCP_COMMAND"):
        parts = shlex.split(os.environ["PLAYWRIGHT_MCP_COMMAND"])
        playwright.command, playwright.args = parts[0], parts[1:]
    # The MCP stdio client only passes a few safe variables to the server, so hand over where Chromium lives.
    playwright.env = {
        **(playwright.env or {}),
        **{k: v for k, v in os.environ.items() if k.startswith("PLAYWRIGHT_") and k != "PLAYWRIGHT_MCP_COMMAND"},
    }

    # Our own MCP server runs with this interpreter, so it always has the same packages as the app.
    webdata = servers.get("webdata") or MCPServerSettings(name="webdata", transport="stdio")
    webdata.command, webdata.args, webdata.cwd = sys.executable, ["-m", "webdata.server"], str(REPO_ROOT)
    webdata.allowed_tools = set(WEBDATA_TOOLS)
    servers["webdata"] = webdata
    return settings
