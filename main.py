"""Streamlit UI for the browser agent: type a task, watch each step live, then read the answer and download data."""

from __future__ import annotations

import json
import re
import time

import pandas as pd
import streamlit as st

from browser_agent.config import (
    MAX_PROMPT_CHARS,
    MAX_STEPS,
    TASK_TIMEOUT,
    TASKS_PER_SESSION,
    has_credentials,
    provider,
)
from browser_agent.runner import AgentRunner
from browser_agent.trace import Job, Step, describe_step

REPO_URL = "https://github.com/Dhruv-ux-dev/web-browser-automation-agent"

EXAMPLES = {
    "Read a page": [
        "Open example.com and tell me the page heading",
    ],
    "Extract data": [
        "Give me a table of the first 10 books on books.toscrape.com with title, price and rating",
        "From the Wikipedia article 'List of largest cities', make a table of the 10 largest cities by urban "
        "population",
    ],
    "Click and type": [
        "On https://www.scrapethissite.com/pages/forms/ search for Boston Bruins and tell me how many games they won "
        "in 1990",
        "Open https://the-internet.herokuapp.com/dynamic_loading/2, click Start and tell me the text that appears",
    ],
    "Calculate": [
        "What is the total price of the first 3 books on books.toscrape.com?",
    ],
}

STATUS_LABELS = {
    "queued": "Waiting to start…",
    "starting": "Starting the browser and MCP servers…",
    "planning": "Planning the task…",
    "running": "Working in the browser…",
    "retrying": "First attempt failed, retrying with a different approach…",
}

st.set_page_config(page_title="Browser Automation Agent", page_icon="🌐", layout="wide")


@st.cache_resource
def get_runner() -> AgentRunner:
    return AgentRunner()


def set_task(text: str) -> None:
    st.session_state.task = text


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "results"


def plain(text: str) -> str:
    """Escape Markdown (and $, which Streamlit renders as maths) so page text shows exactly as it is."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|<>~$])", r"\\\1", text)


def render_step(step: Step, screenshot_width: int = 420) -> None:
    text_col, image_col = st.columns([3, 2]) if step.screenshot else (st.container(), None)
    with text_col:
        flags = [f"`{step.server}`", f"{step.seconds:.1f}s"]
        if step.retried:
            flags.append("retried")
        if step.attempt > 1:
            flags.append(f"attempt {step.attempt}")
        mark = "✓" if step.ok else "✗"
        st.markdown(f"**{step.number}. {mark} {plain(describe_step(step))}**  \n" + " · ".join(flags))
        if step.code:
            st.code(step.code, language="javascript")
        if step.page_url:
            st.caption(f"{plain(step.page_title or 'Page')} — {step.page_url}")
        if step.detail:
            (st.caption if step.ok else st.warning)(plain(step.detail))
    if image_col is not None:
        with image_col:
            st.image(step.screenshot, width=screenshot_width)


def render_table(job: Job) -> None:
    table = job.table
    # Values stay exactly as the agent copied them from the page (for example "12.50", "£51.77").
    frame = pd.DataFrame(table["rows"], columns=table["columns"])
    st.markdown(f"**{table.get('title', 'Results')}** · {len(frame)} rows")
    st.dataframe(frame, hide_index=True, width="stretch")
    records = [dict(zip(table["columns"], row, strict=False)) for row in table["rows"]]
    name = slug(table.get("title", "results"))
    left, right, _ = st.columns([1, 1, 2])
    left.download_button("CSV", frame.to_csv(index=False).encode(), f"{name}.csv", "text/csv",
                         icon=":material/download:", width="stretch")
    right.download_button("JSON", json.dumps(records, indent=2, ensure_ascii=False).encode(),
                          f"{name}.json", "application/json", icon=":material/download:", width="stretch")


def render_result(job: Job) -> None:
    if job.status == "failed":
        st.error(job.error or "The task failed.")
    tokens = job.prompt_tokens + job.completion_tokens
    cols = st.columns(5)
    cols[0].metric("Tool calls", len(job.steps))
    cols[1].metric("Model calls", job.llm_calls)
    cols[2].metric("Tokens", f"{tokens:,}" if tokens else "–")
    cols[3].metric("Time", f"{job.seconds:.0f}s")
    cols[4].metric("Attempts", job.attempts or 1)

    names = ["Answer", f"Steps ({len(job.steps)})"]
    if job.table:
        names.append(f"Data ({job.table.get('row_count', len(job.table['rows']))} rows)")
    if job.plan:
        names.append("Plan")
    tabs = dict(zip(names, st.tabs(names), strict=True))
    with tabs["Answer"]:
        # Keep the model's Markdown (tables, bold) but stop "$5 ... $10" from rendering as maths.
        st.markdown(job.answer.replace("$", "\\$") if job.answer else "_No answer._")
    with tabs[names[1]]:
        if not job.steps:
            st.caption("The agent did not call any tools.")
        for step in job.steps:
            render_step(step)
            st.divider()
    if job.table:
        with tabs[names[2]]:
            render_table(job)
    if job.plan:
        with tabs["Plan"]:
            st.markdown("\n".join(f"{i}. {s}" for i, s in enumerate(job.plan, 1)))


def follow_live(job: Job) -> None:
    """Show the plan and each step as it happens, then rerun to show the finished result."""
    with st.status(STATUS_LABELS.get(job.status, "Working…"), expanded=True) as status:
        plan_slot = st.empty()
        steps_box = st.container()
        shown, plan_shown = 0, False
        while True:
            finished = job.done
            if job.plan and not plan_shown:
                plan_slot.markdown("**Plan**\n\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(job.plan, 1)))
                plan_shown = True
            steps = list(job.steps)
            for step in steps[shown:]:
                with steps_box:
                    render_step(step, screenshot_width=320)
            shown = len(steps)
            if finished:
                break
            # Pass expanded each time: an update without it collapses the box in recent Streamlit versions.
            status.update(label=f"{STATUS_LABELS.get(job.status, 'Working…')} ({job.seconds:.0f}s)", expanded=True)
            time.sleep(0.7)
        status.update(label="Done" if job.status == "done" else "Stopped", state="complete", expanded=False)
    st.rerun()


# Sidebar
with st.sidebar:
    st.markdown("### Try an example")
    for group, examples in EXAMPLES.items():
        st.caption(group)
        for i, example in enumerate(examples):
            st.button(example, key=f"ex-{group}-{i}", on_click=set_task, args=(example,), width="stretch")
    st.markdown("### Options")
    use_plan = st.toggle("Plan before acting", value=True, help="One model call writes a short plan first.")
    screenshots = st.toggle("Screenshot after each browser action", value=True)

    runner = get_runner() if has_credentials() else None
    with st.expander("Under the hood"):
        if runner:
            names = {"gemini": "Google Gemini", "openai": "OpenAI", "openai-compatible": "OpenAI-compatible API"}
            st.markdown(f"**Model:** `{runner.model}` ({names.get(provider(), provider())})")
        st.markdown(
            "**MCP servers**\n"
            "- `playwright`: Microsoft's Playwright MCP, a real headless Chromium\n"
            "- `webdata`: this project's own MCP server: fetch_page, extract_tables, extract_links, calculate, "
            "save_table"
        )
        if runner and runner.tools:
            st.caption(f"Tools the agent can call: {sum(len(t) for t in runner.tools.values())}")
        st.caption(
            f"Limits: one task at a time, up to {MAX_STEPS} model turns and {TASK_TIMEOUT}s per task. "
            "Unsafe browser tools (running code, uploading files) are switched off, and the webdata server "
            "refuses private and internal addresses."
        )
    st.markdown(f"Maintained by **Dhruv Mittal** · [Source on GitHub]({REPO_URL})")

# Main column
st.title("🌐 Web Browser Agent")
st.markdown(
    "Describe a task in plain English. The agent plans it, drives a real browser through the **Model Context "
    "Protocol**, and shows every step it takes, with screenshots."
)

if "task_times" not in st.session_state:
    st.session_state.task_times = []

task = st.text_area("Task", key="task", max_chars=MAX_PROMPT_CHARS, height=90,
                    placeholder="For example: Give me a table of the first 10 books on books.toscrape.com")
job = runner.get(st.session_state.get("job_id")) if runner else None
running = job is not None and not job.done

if st.button("Run task", type="primary", disabled=running or not task.strip()):
    now = time.time()
    st.session_state.task_times = [t for t in st.session_state.task_times if t > now - 3600]
    if runner is None:
        st.error("No model credentials: set GEMINI_API_KEY or OPENAI_API_KEY, or create mcp_agent.secrets.yaml.")
    elif len(st.session_state.task_times) >= TASKS_PER_SESSION:
        st.warning("You have reached the task limit for this hour. Please try again later.")
    else:
        started = runner.start(task.strip(), use_plan=use_plan, screenshots=screenshots)
        if isinstance(started, str):
            st.warning(started)
        else:
            st.session_state.task_times.append(now)
            st.session_state.job_id = started.id
            st.rerun()  # redraw with the Run button disabled while the job runs

if job is not None:
    st.markdown(f"**Task:** {job.task}")
    if running:
        follow_live(job)
    else:
        render_result(job)
else:
    with st.container(border=True):
        st.markdown(
            "**How it works**\n"
            "1. A planner turns your task into a few concrete steps.\n"
            "2. The agent carries them out with two MCP servers: Playwright for the browser (open, click, type, "
            "read) and this project's `webdata` server for fast page fetching, table extraction, exact maths and "
            "saving results.\n"
            "3. You see every step as it happens, then the answer, and a table you can download when you asked "
            "for data."
        )
