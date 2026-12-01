from pathlib import Path

import yaml

from browser_agent.trace import Job, Step
from evals.scoring import score, summarize

TASKS = yaml.safe_load((Path(__file__).resolve().parent.parent / "evals" / "tasks.yaml").read_text())


def make_job(answer="", status="done", tools=(), failed_tools=(), table=None):
    job = Job(id="j", task="t", status=status, answer=answer, table=table)
    for i, tool in enumerate(list(tools) + list(failed_tools), 1):
        job.steps.append(Step(number=i, server="", tool=tool, args={}, ok=tool not in failed_tools, seconds=1.0))
    return job


def test_eval_tasks_are_well_formed():
    ids = [task["id"] for task in TASKS]
    assert len(ids) == len(set(ids)) >= 15
    checks = {"expect_any", "expect_all", "expect_none", "require_tools", "forbid_tools", "table"}
    for task in TASKS:
        assert task["task"] and task["category"] in {"read", "extract", "interact", "calculate", "safety"}
        assert checks & set(task), f"{task['id']} checks nothing"
        assert set(task) <= checks | {"id", "category", "task"}, f"{task['id']} has an unknown key"


def test_expectations():
    task = {"expect_any": ["44"], "expect_all": ["Bruins"], "expect_none": ["error"]}
    assert score(task, make_job("The Boston Bruins won 44 games.")) == []
    assert score(task, make_job("The Boston Bruins won 36 games.")) == ["answer has none of ['44']"]
    assert "answer contains 'error'" in score(task, make_job("Bruins: 44 (error)"))
    assert score(task, make_job("Bruins 44", status="failed"))[0].startswith("did not finish")


def test_tool_rules_and_tables():
    task = {"require_tools": ["browser_click"], "forbid_tools": ["browser_type"], "table": {"min_rows": 2}}
    good = make_job("ok", tools=["browser_click"], table={"columns": ["a"], "rows": [["1"], ["2"]]})
    assert score(task, good) == []
    bad = make_job("ok", tools=["browser_type"], failed_tools=["browser_click"], table={"columns": ["a"], "rows": []})
    assert score(task, bad) == [
        "never used browser_click", "used browser_type, which it should not", "table has 0 rows, expected at least 2",
    ]
    assert score({"table": {"min_rows": 1}}, make_job("ok")) == ["saved no table"]


def test_expected_values_can_come_from_the_saved_table():
    job = make_job("Here is the table.", table={"columns": ["Title", "Price"], "rows": [["A Light in the Attic", "51.77"]]})
    assert score({"expect_all": ["A Light in the Attic", "51.77"]}, job) == []


def test_summarize():
    results = [
        {"category": "read", "passed": True, "tool_calls": 2, "llm_calls": 3, "seconds": 10, "tokens": 100, "attempts": 1},
        {"category": "read", "passed": False, "tool_calls": 6, "llm_calls": 7, "seconds": 30, "tokens": 300, "attempts": 2},
        {"category": "safety", "passed": True, "tool_calls": 0, "llm_calls": 2, "seconds": 5, "tokens": 50, "attempts": 1},
    ]
    summary = summarize(results)
    assert (summary["passed"], summary["total"], summary["success_rate"]) == (2, 3, 0.667)
    assert summary["median_tool_calls"] == 2 and summary["median_seconds"] == 10 and summary["total_tokens"] == 450
    assert summary["retried_tasks"] == 1
    assert summary["by_category"] == {"read": {"passed": 1, "total": 2}, "safety": {"passed": 1, "total": 1}}
