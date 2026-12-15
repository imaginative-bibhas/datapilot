"""Phase 4: a minimal MCP client. Starts the DataPilot MCP server, lists its tools and calls a few.

This is exactly what Claude Code / Claude Desktop do behind the scenes when they use your server.

Run:  uv run python scripts/mcp_client_demo.py           # no LLM calls, free
      uv run python scripts/mcp_client_demo.py --agents  # also calls ask_runbooks (small cost)
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from datapilot.config import ROOT


def text_of(result) -> str:
    return "\n".join(getattr(c, "text", str(c)) for c in result.content)


async def run(call_agents: bool) -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "datapilot.mcp_server.server"], cwd=str(ROOT))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        print(f"Server exposes {len(tools)} tools:")
        for t in tools:
            print(f"  - {t.name}: {(t.description or '').splitlines()[0][:90]}")

        calls = [
            ("get_pipeline_runs", {"date_from": "2026-11-17", "date_to": "2026-11-19", "only_failed": True}),
            ("run_gold_sql", {"sql": "SELECT channel, round(sum(net_amount)) AS revenue FROM gold.fact_sales "
                                     "WHERE is_revenue AND order_date = '2026-11-18' GROUP BY channel"}),
            ("run_gold_sql", {"sql": "DELETE FROM gold.fact_sales"}),
            ("read_job_log", {"log_file": "../../.env"}),
        ]
        if call_agents:
            calls.append(("ask_runbooks", {"question": "What must happen after fixing schema drift?"}))
        for name, arguments in calls:
            print(f"\n>>> {name}({arguments})")
            print(text_of(await session.call_tool(name, arguments))[:1200])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agents", action="store_true", help="also call an LLM-backed tool")
    asyncio.run(run(parser.parse_args().agents))


if __name__ == "__main__":
    main()
