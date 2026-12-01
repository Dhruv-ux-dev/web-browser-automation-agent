"""End to end: the real agent loop, Playwright MCP with headless Chromium and the webdata MCP server, with a
scripted model in place of the LLM. Needs Node, Playwright MCP and Chromium, so it runs only with RUN_E2E=1
(the CI e2e job and the Docker image provide them)."""

import os

import pytest

from tests.fake_llm import FakeModel

pytestmark = pytest.mark.skipif(os.getenv("RUN_E2E") != "1", reason="set RUN_E2E=1 to run browser end-to-end tests")


@pytest.fixture
def fake_model(monkeypatch):
    model = FakeModel()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", model.base + "/v1")
    monkeypatch.setenv("LLM_API_KEY", "test")
    monkeypatch.setenv("LLM_MODEL", "fake-model")
    yield model
    model.close()


def test_agent_runs_a_task_end_to_end(fake_model):
    from browser_agent.runner import AgentRunner

    runner = AgentRunner()
    job = runner.run("Show the test shop prices and add them up")

    assert job.status == "done", job.error
    assert job.plan == ["Open the test shop", "Click Show prices", "Add up the prices", "Save the prices"]
    assert job.wants_table
    assert job.tools_used() == [
        "browser_run_code_unsafe", "fetch_page", "browser_navigate", "browser_snapshot", "browser_click",
        "browser_type", "calculate", "save_table",
    ]
    blocked_tool, blocked_fetch, navigate, snapshot, click, blocked_type, calculate, save = job.steps

    # Unsafe Playwright tools are refused before they reach the server.
    assert not blocked_tool.ok and "not available" in blocked_tool.detail
    # The webdata server refuses private addresses, even though the browser may open them in this test.
    assert not blocked_fetch.ok and "Blocked" in blocked_fetch.detail

    assert navigate.ok and navigate.page_title == "Test shop" and "goto" in navigate.code
    assert navigate.screenshot and navigate.screenshot[:2] == b"\xff\xd8"  # JPEG
    assert snapshot.ok and snapshot.screenshot is None
    # The click used the ref from the snapshot, which Playwright turns into a role locator.
    assert click.ok and "Show prices" in click.code and click.screenshot

    # The password field is refused from the page's markup alone (its description says "Login box"),
    # and the typed value is hidden in the trace.
    assert not blocked_type.ok and "passwords" in blocked_type.detail
    assert blocked_type.args["text"] == "••••••"
    refusals = [m for m in fake_model.requests[-1]["messages"] if m.get("role") == "tool"]
    assert "Refused" in str(refusals[5].get("content"))

    assert calculate.ok and calculate.detail == "19.75" and calculate.screenshot is None
    assert save.ok and job.table["columns"] == ["Item", "Price"]
    assert job.table["rows"] == [["Pen", "12.50"], ["Book", "7.25"]]

    assert "19.75" in job.answer
    assert job.llm_calls == 10 and job.prompt_tokens == 1000 and job.attempts == 1
