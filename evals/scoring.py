"""Score a finished job against an eval task's checks, and summarize a run."""

from __future__ import annotations

import statistics


def _searchable(job) -> str:
    parts = [job.answer or ""]
    if job.table:
        parts.append(" ".join(map(str, job.table.get("columns", []))))
        parts += [" ".join(map(str, row)) for row in job.table.get("rows", [])]
    return "\n".join(parts).lower()


def score(task: dict, job) -> list[str]:
    """Return why the job failed the task; an empty list means it passed."""
    problems = []
    if job.status != "done":
        problems.append(f"did not finish: {job.error or job.status}")
    text = _searchable(job)
    expect_any = task.get("expect_any") or []
    if expect_any and not any(item.lower() in text for item in expect_any):
        problems.append(f"answer has none of {expect_any}")
    for item in task.get("expect_all") or []:
        if item.lower() not in text:
            problems.append(f"answer is missing {item!r}")
    for item in task.get("expect_none") or []:
        if item.lower() in text:
            problems.append(f"answer contains {item!r}")
    succeeded = {step.tool for step in job.steps if step.ok}
    attempted = {step.tool for step in job.steps}
    for tool in task.get("require_tools") or []:
        if tool not in succeeded:
            problems.append(f"never used {tool}")
    for tool in task.get("forbid_tools") or []:
        if tool in attempted:
            problems.append(f"used {tool}, which it should not")
    rule = task.get("table")
    if rule:
        rows = (job.table or {}).get("rows") or []
        if not job.table:
            problems.append("saved no table")
        elif len(rows) < rule.get("min_rows", 1):
            problems.append(f"table has {len(rows)} rows, expected at least {rule.get('min_rows', 1)}")
    return problems


def summarize(results: list[dict]) -> dict:
    """Totals over a run. Each result has: id, category, passed, tool_calls, llm_calls, seconds, tokens, attempts."""
    def median(key):
        values = [r[key] for r in results]
        return statistics.median(values) if values else 0

    categories: dict[str, list[int]] = {}
    for r in results:
        passed, total = categories.setdefault(r["category"], [0, 0])
        categories[r["category"]] = [passed + int(r["passed"]), total + 1]
    passed = sum(r["passed"] for r in results)
    return {
        "passed": passed,
        "total": len(results),
        "success_rate": round(passed / len(results), 3) if results else 0.0,
        "median_tool_calls": median("tool_calls"),
        "median_llm_calls": median("llm_calls"),
        "median_seconds": round(median("seconds"), 1),
        "total_tokens": sum(r["tokens"] for r in results),
        "retried_tasks": sum(1 for r in results if r["attempts"] > 1),
        "by_category": {name: {"passed": p, "total": t} for name, (p, t) in categories.items()},
    }
