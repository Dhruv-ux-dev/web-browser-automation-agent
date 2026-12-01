import pytest

from browser_agent.trace import (
    Job,
    Step,
    describe_step,
    markdown_safe,
    parse_playwright_result,
    short_args,
    split_tool_name,
    summarize_webdata_result,
)

PLAYWRIGHT_RESULT = """### Ran Playwright code
```js
await page.getByRole('button', { name: 'Show prices' }).click();
```
### Page
- Page URL: https://shop.example/
- Page Title: Test shop
### Snapshot
```yaml
- button "Show prices" [ref=e5]
```"""

PLAYWRIGHT_ERROR = """### Error
Error: Ref e99 not found in the current page snapshot. Try capturing new snapshot.
### Page
- Page URL: https://shop.example/"""


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("playwright_browser_click", ("playwright", "browser_click")),
        ("webdata_fetch_page", ("webdata", "fetch_page")),
        ("browser_navigate", ("playwright", "browser_navigate")),
        ("save_table", ("webdata", "save_table")),
        ("mystery", ("", "mystery")),
    ],
)
def test_split_tool_name(name, expected):
    assert split_tool_name(name) == expected


def test_parse_playwright_result():
    info = parse_playwright_result(PLAYWRIGHT_RESULT)
    assert info == {
        "code": "await page.getByRole('button', { name: 'Show prices' }).click();",
        "page_url": "https://shop.example/",
        "page_title": "Test shop",
        "detail": "",
    }
    error = parse_playwright_result(PLAYWRIGHT_ERROR)
    assert error["detail"].startswith("Error: Ref e99 not found") and error["code"] == ""


def step(tool, **args):
    return Step(number=1, server="", tool=tool, args=args, ok=True, seconds=0.1)


@pytest.mark.parametrize(
    ("tool", "args", "label"),
    [
        ("browser_navigate", {"url": "https://example.com"}, "Open https://example.com"),
        ("browser_click", {"element": "Search button", "target": "e4"}, "Click “Search button”"),
        ("browser_type", {"element": "Search box", "text": "Bruins", "submit": True},
         "Type “Bruins” into “Search box” and submit"),
        ("browser_select_option", {"element": "Dropdown", "values": ["Option 2"]}, "Select Option 2 in “Dropdown”"),
        ("browser_wait_for", {"text": "Hello"}, "Wait for “Hello”"),
        ("browser_snapshot", {}, "Read the page"),
        ("extract_links", {"url": "https://x.org", "contains": "next"},
         "Extract links from https://x.org containing “next”"),
        ("calculate", {"expression": "1 + 2"}, "Calculate 1 + 2"),
        ("save_table", {"title": "Books", "rows": [["a"], ["b"]]}, "Save table “Books” (2 rows)"),
        ("other_tool", {"a": 1}, "other_tool(a=1)"),
    ],
)
def test_describe_step(tool, args, label):
    assert describe_step(step(tool, **args)) == label


def test_summarize_webdata_result():
    assert summarize_webdata_result("extract_tables", '{"table_count": 2, "url": "https://x.org"}') == (
        "2 table(s) from https://x.org"
    )
    assert summarize_webdata_result("save_table", '{"message": "Saved 3 rows."}') == "Saved 3 rows."
    assert summarize_webdata_result("calculate", "155.61") == "155.61"
    page = "URL: http://books.toscrape.com/\nHTTP status: 200\nTitle: All products\n\n### A Light in the ...\n£51.77"
    assert summarize_webdata_result("fetch_page", page) == "HTTP 200 · “All products” · 29 characters of text"


def test_markdown_safe_escapes_text_but_not_urls():
    assert markdown_safe("### A Light in the ... costs $5 *now*") == (
        r"\#\#\# A Light in the \.\.\. costs \$5 \*now\*"
    )
    assert markdown_safe("Open http://books.toscrape.com/a_b.html now.") == (
        r"Open http://books.toscrape.com/a_b.html now\."
    )


def test_short_args_truncates():
    assert short_args({"url": "https://example.com", "n": [1, 2]}) == 'url=https://example.com, n=[1, 2]'
    assert short_args({"text": "x" * 300}, limit=20).endswith("…")


def test_job_usage_and_status():
    job = Job(id="j", task="t")
    job.add_usage(100, 20)
    job.add_usage(50, 5)
    assert (job.llm_calls, job.prompt_tokens, job.completion_tokens) == (2, 150, 25)
    assert not job.done
    job.status = "failed"
    assert job.done
