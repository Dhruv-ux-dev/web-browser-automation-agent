"""webdata MCP server: fast, safe web-data tools that complement the Playwright browser.

Run it over stdio with `python -m webdata.server` and connect any MCP client (the browser agent, Claude Desktop,
the MCP Inspector, ...). Every page fetch goes through webdata.fetch, which refuses private and internal addresses.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from webdata import calc, extract, fetch, tables

mcp = FastMCP("webdata")


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


@mcp.tool()
async def fetch_page(url: str, max_chars: int = 6000) -> str:
    """Fetch a static web page (no JavaScript) and return its title and readable text, with headings marked by '#'.
    Much faster than the browser: use it for articles, documentation, listings and other pages that work without
    JavaScript. Use the browser instead for pages that need JavaScript, clicks, typing or forms."""
    page = await fetch.fetch(url)
    title, text, truncated = extract.readable_text(page.text, _clamp(max_chars, 500, 20000))
    lines = [f"URL: {page.url}", f"HTTP status: {page.status}", f"Title: {title}", "", text or "(no readable text)"]
    if truncated or page.truncated:
        lines.append("\n[Text truncated. Ask for a larger max_chars or use extract_tables/extract_links.]")
    return "\n".join(lines)


@mcp.tool()
async def extract_tables(url: str, max_tables: int = 3, max_rows: int = 50) -> dict:
    """Fetch a static web page and return its HTML data tables as JSON (caption, columns, rows). Use it for
    statistics, rankings, prices and other tabular data. Pages that build tables with JavaScript need the browser."""
    page = await fetch.fetch(url)
    found = extract.tables(page.text, _clamp(max_tables, 1, 10), _clamp(max_rows, 1, 200))
    return {"url": page.url, "http_status": page.status, "table_count": len(found), "tables": found}


@mcp.tool()
async def extract_links(url: str, contains: str = "", limit: int = 30) -> dict:
    """Fetch a static web page and list its links as {text, url}. Pass `contains` to keep only links whose text or
    URL contains that word, for example to find a 'next page' or a product link without opening the browser."""
    page = await fetch.fetch(url)
    found = extract.links(page.text, page.url, contains, _clamp(limit, 1, 100))
    return {"url": page.url, "http_status": page.status, "link_count": len(found), "links": found}


@mcp.tool()
def calculate(expression: str) -> str:
    """Evaluate arithmetic exactly, for example '51.77 + 53.74', 'avg([4.5, 3.9, 4.8])' or 'round(129 * 0.85, 2)'.
    Supports + - * / // % **, parentheses, lists and round/min/max/sum/abs/sqrt/avg. Use it for every total,
    difference, average or percentage instead of doing the maths yourself."""
    return calc.format_number(calc.calculate(expression))


@mcp.tool()
def save_table(title: str, columns: list[str], rows: list[list[str]]) -> dict:
    """Save the final results as a table the user can view and download as CSV or JSON. Call it once, at the end,
    whenever the user asks for a list, table, comparison or data export. Give clear column names and one row per
    item, with every value as a string."""
    table = tables.normalize_table(title, columns, rows)
    table["message"] = f"Saved {table['row_count']} rows. The user can download them as CSV or JSON."
    return table


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
