"""Run the browser agent on the eval tasks and report how it did.

    python -m evals.run_evals                     # every task, with the planner
    python -m evals.run_evals --no-plan           # the same tasks without the planner, for comparison
    python -m evals.run_evals --only books-total,dropdown

Needs model credentials (GEMINI_API_KEY, OPENAI_API_KEY or LLM_BASE_URL) and Node for Playwright MCP.
Writes evals/results/<date>-<model>-<plan|no-plan>.json and .md.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import time
from pathlib import Path

import yaml

# The live demo's hourly limit would stop a full run.
os.environ.setdefault("TASKS_PER_HOUR", "10000")

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from browser_agent.runner import AgentRunner  # noqa: E402
from evals.scoring import score, summarize  # noqa: E402


def load_tasks(only: str | None) -> list[dict]:
    tasks = yaml.safe_load((ROOT / "tasks.yaml").read_text())
    if only:
        wanted = {name.strip() for name in only.split(",") if name.strip()}
        unknown = wanted - {t["id"] for t in tasks}
        if unknown:
            raise SystemExit(f"Unknown task ids: {', '.join(sorted(unknown))}")
        tasks = [t for t in tasks if t["id"] in wanted]
    return tasks


def run_task(runner: AgentRunner, task: dict, use_plan: bool) -> dict:
    job = runner.run(task["task"], use_plan=use_plan, screenshots=False)
    if isinstance(job, str):
        return {"id": task["id"], "category": task["category"], "passed": False, "problems": [job],
                "tool_calls": 0, "llm_calls": 0, "seconds": 0.0, "tokens": 0, "attempts": 0, "tools": [],
                "answer": "", "error": job}
    problems = score(task, job)
    return {
        "id": task["id"], "category": task["category"], "passed": not problems, "problems": problems,
        "tool_calls": len(job.steps), "llm_calls": job.llm_calls, "seconds": round(job.seconds, 1),
        "tokens": job.prompt_tokens + job.completion_tokens, "attempts": job.attempts,
        "tools": job.tools_used(), "answer": job.answer[:1500], "error": job.error,
        "table_rows": len((job.table or {}).get("rows") or []),
    }


def markdown(meta: dict, summary: dict, results: list[dict]) -> str:
    rate = f"{summary['success_rate']:.0%}"
    lines = [
        f"# Eval run: {meta['date']}",
        "",
        f"Model `{meta['model']}` · planner {'on' if meta['plan'] else 'off'} · {summary['total']} tasks",
        "",
        f"**Passed {summary['passed']}/{summary['total']} ({rate})** · median {summary['median_tool_calls']} tool "
        f"calls, {summary['median_llm_calls']} model calls and {summary['median_seconds']} s per task · "
        f"{summary['total_tokens']:,} tokens in total · {summary['retried_tasks']} task(s) needed a retry",
        "",
        "| Category | Passed |",
        "| --- | --- |",
    ]
    lines += [f"| {name} | {c['passed']}/{c['total']} |" for name, c in summary["by_category"].items()]
    lines += ["", "| Task | Result | Tool calls | Model calls | Time | Notes |", "| --- | --- | --- | --- | --- | --- |"]
    for r in results:
        notes = "; ".join(r["problems"]).replace("|", "/")
        lines.append(f"| {r['id']} | {'pass' if r['passed'] else 'fail'} | {r['tool_calls']} | {r['llm_calls']} | "
                     f"{r['seconds']:.0f}s | {notes} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-plan", action="store_true", help="run without the planner")
    parser.add_argument("--only", help="comma-separated task ids")
    parser.add_argument("--delay", type=float, default=12.0, help="seconds to wait between tasks (rate limits)")
    parser.add_argument("--out", default=str(ROOT / "results"), help="directory for the results files")
    args = parser.parse_args()

    tasks = load_tasks(args.only)
    runner = AgentRunner()
    results = []
    for i, task in enumerate(tasks, 1):
        result = run_task(runner, task, use_plan=not args.no_plan)
        results.append(result)
        verdict = "PASS" if result["passed"] else "FAIL"
        print(f"[{i}/{len(tasks)}] {verdict} {task['id']} ({result['seconds']:.0f}s, {result['tool_calls']} tool "
              f"calls) {'; '.join(result['problems'])}", flush=True)
        if i < len(tasks):
            time.sleep(args.delay)

    summary = summarize(results)
    meta = {"date": datetime.date.today().isoformat(), "model": runner.model, "plan": not args.no_plan}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = f"{meta['date']}-{re.sub(r'[^A-Za-z0-9.-]+', '-', meta['model'])}-{'plan' if meta['plan'] else 'no-plan'}"
    (out / f"{name}.json").write_text(json.dumps({**meta, "summary": summary, "results": results}, indent=2))
    report = markdown(meta, summary, results)
    (out / f"{name}.md").write_text(report)
    print("\n" + report)
    sys.stdout.flush()
    os._exit(0)  # MCP server subprocesses and the agent's event-loop thread would otherwise keep Python alive


if __name__ == "__main__":
    main()
