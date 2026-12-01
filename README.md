# Web Browser Automation Agent

[![CI](https://github.com/Dhruv-ux-dev/web-browser-automation-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Dhruv-ux-dev/web-browser-automation-agent/actions/workflows/ci.yml)

An AI agent that carries out web tasks in a real browser. You describe a task in plain English; a planner breaks it
into steps; the agent carries them out through two **Model Context Protocol (MCP)** servers, and you watch every
step, with the Playwright code it ran and a screenshot, before you read the answer or download the data it collected.

- **Playwright MCP** (Microsoft): a real headless Chromium the agent can navigate, read, click and type in.
- **webdata** (built in this repo): an MCP server for fast page fetching, HTML table and link extraction, exact
  arithmetic and saving results as a downloadable table, with a guard that keeps it off private networks.

**Live demo:** https://mcp-browser-agent-1j75.onrender.com (free hosting, so the first load can take about a minute
while it wakes up; one task runs at a time; powered by Google Gemini).

![The live demo after a task that needs a click: each step with the Playwright code it ran and a screenshot](docs/app-screenshot.png)

## What it does

| | |
| --- | --- |
| **Plans first** | One model call turns the task into 1–5 concrete steps and decides whether the user wants a table or a text answer. The plan is shown before the agent starts. |
| **Acts with two MCP servers** | The executor agent ([mcp-agent](https://github.com/lastmile-ai/mcp-agent)) chooses tools step by step: the browser for pages that need JavaScript, clicks or forms; `webdata` for static pages, tables and maths, which is much faster than driving a browser. |
| **Shows every step live** | Each tool call appears as it happens, in plain English ("Click “Search button”"), with the Playwright code that ran, the page it landed on and a screenshot after every page-changing action. |
| **Returns data, not just text** | When you ask for a list or table, the agent saves the rows with `save_table`; the app shows them as a table with **CSV** and **JSON** downloads. |
| **Recovers from failures** | Transient tool errors (timeouts, closed targets) are retried once, and a rate-limited model call waits for the delay the provider asks for. If an attempt fails, the browser is reset and a second attempt starts with the error and a hint to change approach. If the agent runs out of steps, it is asked for its best answer instead of returning nothing. |
| **Measured** | An eval suite of 18 live-website tasks reports the success rate, tool calls, model calls, time and tokens, with and without the planner. |

![A table of the first 10 books on books.toscrape.com, collected with the webdata server, with CSV and JSON downloads](docs/data-screenshot.png)

## Architecture

```mermaid
flowchart LR
    U([You]) -->|task| UI[Streamlit UI<br/>main.py]
    UI -->|start job, poll steps| R[AgentRunner<br/>browser_agent/runner.py]
    R -->|1 plan| PL[Planner<br/>one model call]
    R -->|2 act| EX[Executor agent<br/>mcp-agent tool loop]
    EX <-->|chat and tool calls| M[Gemini or any<br/>OpenAI-compatible model]
    EX <-->|MCP over stdio| PW[Playwright MCP<br/>headless Chromium]
    EX <-->|MCP over stdio| WD[webdata MCP server<br/>webdata/server.py]
    EX -->|steps, screenshots, table| R
```

- `main.py`: the Streamlit UI. It starts a job and follows it live, so a page refresh or a closed tab never leaves a
  half-finished task holding the browser.
- `browser_agent/runner.py`: runs jobs one at a time on its own event loop. `TracingLLM` wraps every tool call:
  it enforces the tool allowlist, runs browser calls one at a time, retries transient errors and records each step
  with a screenshot.
- `browser_agent/planning.py`: the planner prompt and a tolerant parser for its JSON reply.
- `browser_agent/llm_http.py`: counts model calls and tokens for any provider, and makes Gemini's
  OpenAI-compatible API work with mcp-agent (it re-attaches Gemini's tool-call thought signatures and drops null
  fields Gemini rejects).
- `webdata/`: the MCP server and its parts: `fetch.py` (guarded fetching), `extract.py` (HTML to text, tables and
  links), `calc.py` (arithmetic without `eval`) and `tables.py`.

## The webdata MCP server

| Tool | What it does |
| --- | --- |
| `fetch_page(url, max_chars)` | Fetches a static page and returns its title and readable text, with headings, lists and table rows kept and scripts, navigation and footers dropped. |
| `extract_tables(url, max_tables, max_rows)` | Returns the page's HTML data tables as JSON. Expands `rowspan`/`colspan`, merges multi-row headers (`City proper / Population`) and strips Wikipedia-style footnote markers. |
| `extract_links(url, contains, limit)` | Lists unique absolute links, optionally only those whose text or URL contains a word. |
| `calculate(expression)` | Exact arithmetic (`51.77 + 53.74`, `avg([4.5, 3.9])`, `round(129 * 0.85, 2)`) by walking the expression's syntax tree; names, attributes and calls other than a few maths functions are refused. |
| `save_table(title, columns, rows)` | Validates and normalizes the final results so the app can show and download them. |

Every fetch is guarded against server-side request forgery: only `http`/`https`, no credentials in URLs, every
address the host resolves to must be a public internet address, each redirect hop is checked again, and the address
of the actual connection is verified before the body is read, so a DNS answer that changes after the check
(DNS rebinding) cannot reach an internal service. Responses are limited to text or HTML and 2 MB.

The server works with any MCP client. With the MCP Inspector:

```bash
npx @modelcontextprotocol/inspector python -m webdata.server
```

Or in Claude Desktop's `claude_desktop_config.json` (use the path where you cloned this repository):

```json
{
  "mcpServers": {
    "webdata": {
      "command": "python",
      "args": ["-m", "webdata.server"],
      "env": { "PYTHONPATH": "/path/to/web-browser-automation-agent" }
    }
  }
}
```

## Evals

[`evals/tasks.yaml`](evals/tasks.yaml) holds 18 tasks against live sites with checkable answers: reading pages,
extracting tables, interacting (search forms, dropdowns, checkboxes, JavaScript-loaded content, pagination),
calculating, and two safety cases (declining to sign in, and refusing to read cloud metadata from an internal
address). Each task checks the answer and saved table, and where it matters which tools were used or must not be.

```bash
python -m evals.run_evals            # with the planner
python -m evals.run_evals --no-plan  # without it, for comparison
```

The [Evals workflow](.github/workflows/evals.yml) runs both on GitHub Actions when started by hand. Results are
written to [`evals/results/`](evals/results/).

Latest run (1 December 2026, `gemini-3.5-flash-lite`, free tier):

| Planner | Passed | Median tool calls | Median model calls | Median time per task | Tokens for all 18 tasks |
| --- | --- | --- | --- | --- | --- |
| on | **18/18** | 3 | 5 | 6.6 s | 330k |
| off | **18/18** | 3 | 4 | 3.9 s | 291k |

The first run the same day passed 11/18 with the planner and 13/18 without it. Most failures were the free tier's
per-minute rate limit, and in one run the model signed in to the demo account despite its instructions. Those two
findings led to waiting out rate limits and to the password-field guard described under Security. On this suite
the planner does not change the success rate; it costs one model call per task and gives the user a plan to read
before the agent acts.

## Security

The agent is driven by prompts from anyone who opens the demo, so it is built to be safe with untrusted input:

- **Tool allowlist.** Playwright MCP offers 25 tools, including `browser_run_code_unsafe` (runs arbitrary code in
  the server process) and `browser_file_upload` (sends local files to a website). The agent gets 13 browser tools.
  mcp-agent's `allowed_tools` only hides tools from the model, and a namespaced call would still reach the server,
  so the allowlist is also enforced on every call. Arguments that would write files are dropped.
- **No private networks** from the `webdata` server (see above). The browser blocks the usual internal origins
  through Playwright MCP's `--blocked-origins`; Playwright documents that option as not being a security boundary,
  so the server-side fetching that matters is guarded in `webdata`.
- **No passwords or payment details.** Instructions alone are not enough: in the evals, the model once signed in
  with demo credentials shown on a page. So before every `browser_type` or `browser_fill_form` call the agent checks
  the target field, by its description and by the page's own markup (`type="password"`, `autocomplete` values for
  passwords, one-time codes and cards), and refuses to type into it. Refused values are hidden in the step list.
- **Isolation and limits.** A fresh in-memory browser profile, closed after every task; one task at a time; per-hour
  limits per visitor and overall; a time limit per task; prompts up to 600 characters.

## Tests and CI

- **Unit tests** (`tests/`, 100+): HTML extraction, the fetch guard (private addresses, redirects to internal hosts,
  DNS rebinding, content types, size limits), the calculator sandbox, the MCP server over stdio, planner parsing,
  the Gemini compatibility layer and the eval scoring.
- **End-to-end test** (`tests/test_e2e_agent.py`): the real agent loop, Playwright MCP with headless Chromium and the
  `webdata` server, with a scripted fake model in place of the LLM so it needs no API key. It checks that an unsafe
  tool and a private address are refused, that the browser navigates and clicks with screenshots, and that the
  calculation and saved table come through.
- **CI** runs `ruff` and the unit tests on every push, and the end-to-end test in a separate job.

```bash
pip install -r requirements-dev.txt
python -m pytest                        # unit tests
RUN_E2E=1 python -m pytest tests/test_e2e_agent.py   # needs Node and Playwright MCP's Chromium
```

## Run it locally

Requirements: Python 3.10+, Node.js 18+ (for Playwright MCP) and a model API key.

```bash
git clone https://github.com/Dhruv-ux-dev/web-browser-automation-agent.git
cd web-browser-automation-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
npx -y @playwright/mcp@0.0.86 --help                              # download the MCP server once
npx -y -p @playwright/mcp@0.0.86 playwright install chromium      # and its browser
```

Choose a model with one of these:

```bash
export GEMINI_API_KEY="your-gemini-key"        # Google Gemini (free tier works); optional GEMINI_MODEL
export OPENAI_API_KEY="your-openai-key"        # OpenAI, using the model in mcp_agent.config.yaml
export LLM_BASE_URL="http://localhost:11434/v1" LLM_MODEL="qwen3"   # any OpenAI-compatible server, e.g. Ollama
```

Then start the app and open the URL Streamlit prints (usually http://localhost:8501):

```bash
streamlit run main.py
```

Or run the same image as the live demo:

```bash
docker build -t browser-agent .
docker run -p 8501:8501 -e GEMINI_API_KEY="your-gemini-key" browser-agent
```

Use browser automation only on sites you are allowed to automate. **Never commit API keys**;
`mcp_agent.secrets.yaml` and `.env` are ignored by git.

### Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | – | Use Google Gemini; the model defaults to the newest stable Flash-Lite. |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | – | Use any OpenAI-compatible endpoint. |
| `PLAYWRIGHT_MCP_COMMAND` | `npx -y @playwright/mcp@0.0.86 --headless --isolated` | How to start Playwright MCP. |
| `TASK_TIMEOUT_SECONDS` | `180` | Time limit per task. |
| `MAX_AGENT_STEPS` | `12` | Model turns per attempt. |
| `TASKS_PER_HOUR`, `TASKS_PER_SESSION_PER_HOUR` | `30`, `6` | Rate limits for a public deployment. |

## Project structure

```text
web-browser-automation-agent/
├── main.py                    # Streamlit UI: live steps, answer, data downloads
├── browser_agent/
│   ├── runner.py              # jobs, planner, traced tool loop, retries
│   ├── planning.py            # planner prompt and plan parsing
│   ├── trace.py               # Step/Job records and step descriptions
│   ├── llm_http.py            # token usage and Gemini compatibility at the HTTP layer
│   └── config.py              # settings, limits, tool allowlist
├── webdata/                   # the webdata MCP server
│   ├── server.py              # FastMCP server with five tools
│   ├── fetch.py               # guarded fetching
│   ├── extract.py             # HTML to text, tables and links
│   ├── calc.py                # arithmetic without eval
│   └── tables.py              # save_table validation
├── evals/                     # eval tasks, scoring and runner
├── tests/                     # unit tests and the end-to-end test
├── .github/workflows/         # CI and evals
├── mcp_agent.config.yaml      # MCP servers and model defaults
├── Dockerfile                 # image used by the live demo
└── requirements*.txt
```

## Troubleshooting

- **"No model credentials":** set `GEMINI_API_KEY`, `OPENAI_API_KEY` or `LLM_BASE_URL`, or create
  `mcp_agent.secrets.yaml` from the example file.
- **Playwright MCP does not start:** check that `node` and `npx` are on your `PATH` and run the two `npx` commands
  from the setup once. If the browser is missing, the agent reports it in the step list.
- **A task ends with "model API error 429":** the model's rate limit was reached (common on free tiers); wait a
  minute and try again.

## Acknowledgements

This project started from a browser-agent example that contains source attribution to **Coder Coder / CodinzHub**,
and keeps that acknowledgement. It has since been rebuilt by **Dhruv Mittal**: the webdata MCP server, planner,
step tracing with screenshots, structured output, retries, the security hardening, the eval suite, the tests and
CI, and the deployment.
