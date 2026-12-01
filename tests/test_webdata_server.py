"""Talk to the webdata MCP server the way the agent does: start it over stdio and call its tools."""

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent


async def with_session(work):
    params = StdioServerParameters(command=sys.executable, args=["-m", "webdata.server"], cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await work(session)


def text_of(result) -> str:
    return "\n".join(item.text for item in result.content if getattr(item, "text", None))


def test_server_lists_its_tools_with_descriptions():
    async def work(session):
        return (await session.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(with_session(work))}
    assert set(tools) == {"fetch_page", "extract_tables", "extract_links", "calculate", "save_table"}
    assert all(tool.description for tool in tools.values())
    rows_schema = tools["save_table"].inputSchema["properties"]["rows"]
    assert rows_schema["items"]["items"]["type"] == "string"


def test_calculate_and_save_table_over_mcp():
    async def work(session):
        total = await session.call_tool("calculate", {"expression": "51.77 + 53.74 + 50.10"})
        saved = await session.call_tool(
            "save_table", {"title": "Books", "columns": ["Title", "Price"], "rows": [["A Light in the Attic", "51.77"]]}
        )
        bad = await session.call_tool("calculate", {"expression": "__import__('math')"})
        return total, saved, bad

    total, saved, bad = asyncio.run(with_session(work))
    assert text_of(total) == "155.61"
    table = saved.structuredContent or json.loads(text_of(saved))
    assert table["rows"] == [["A Light in the Attic", "51.77"]] and table["row_count"] == 1
    assert bad.isError and "Not allowed" in text_of(bad)


def test_fetch_tools_refuse_private_addresses():
    async def work(session):
        return [
            await session.call_tool(name, {"url": url})
            for name, url in [
                ("fetch_page", "http://127.0.0.1:8501/"),
                ("extract_tables", "http://169.254.169.254/latest/meta-data/"),
                ("extract_links", "file:///etc/hosts"),
            ]
        ]

    for result in asyncio.run(with_session(work)):
        assert result.isError
        assert "Blocked" in text_of(result) or "Only http and https" in text_of(result)
