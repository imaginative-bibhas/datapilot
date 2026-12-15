"""DataPilot MCP server: exposes the platform's tools to any MCP client
(Claude Code in VS Code, Claude Desktop, your own agents).

MCP (Model Context Protocol) is a standard way for an AI app to discover and call tools.
Write the tools once here; every MCP-capable client can use them, with no client-specific code.

Transport: stdio. The client starts this process and talks JSON-RPC over stdin/stdout,
so NOTHING in this process may print to stdout - logs go to stderr.

Run by hand (it will wait for a client):   uv run python -m datapilot.mcp_server.server
Try it with the demo client:              uv run python scripts/mcp_client_demo.py
"""
from __future__ import annotations

import json
import logging
import sys

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from datapilot.sql.catalog import schema_context
from datapilot.sql.executor import run_readonly, to_markdown
from datapilot.sql.guard import check_sql
from datapilot.tools import ops

logging.basicConfig(stream=sys.stderr, level=logging.WARNING)

server = MCPServer(
    name="datapilot",
    instructions=(
        "Tools for the ShopNova data platform (fictional Indian e-commerce company). "
        "Use describe_gold_schema before writing SQL for run_gold_sql. Amounts are INR. "
        "Use get_pipeline_runs and read_job_log for pipeline failures, and search_runbooks "
        "for how the team handles them. All tools are read-only."
    ),
)
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

_knowledge = _sql = _pilot = None


def _knowledge_agent():
    global _knowledge
    if _knowledge is None:
        from datapilot.agents.knowledge import KnowledgeAgent
        _knowledge = KnowledgeAgent()
    return _knowledge


def _sql_agent():
    global _sql
    if _sql is None:
        from datapilot.agents.sql_analyst import SqlAnalystAgent
        _sql = SqlAnalystAgent()
    return _sql


# ---------------------------------------------------------------- data tools (no LLM inside)
@server.tool(annotations=READ_ONLY)
def describe_gold_schema() -> str:
    """Describe the gold warehouse: tables, columns, business meaning, allowed text values and the
    data date range. Call this before writing SQL for run_gold_sql."""
    return schema_context()


@server.tool(annotations=READ_ONLY)
def run_gold_sql(sql: str) -> str:
    """Run ONE read-only PostgreSQL SELECT against the gold schema (tables must be written as
    gold.<table>). Revenue = SUM(net_amount) WHERE is_revenue. Returns up to 100 rows as a table."""
    guard = check_sql(sql)
    if not guard.ok:
        return f"Rejected by guardrail: {guard.reason}"
    result = run_readonly(sql, max_rows=100)
    if not result.ok:
        return f"Query failed: {result.error}"
    return to_markdown(result, limit=100)


@server.tool(annotations=READ_ONLY)
def get_pipeline_runs(date_from: str | None = None, date_to: str | None = None,
                      job_name: str | None = None, only_failed: bool = False) -> str:
    """Glue pipeline run history between two business dates (YYYY-MM-DD, inclusive; defaults to the
    last 7 days). Shows status, attempts, worker size, error class/message and log file name."""
    return ops.format_runs(ops.get_pipeline_runs(date_from, date_to, job_name, only_failed))


@server.tool(annotations=READ_ONLY)
def read_job_log(log_file: str) -> str:
    """Read a Glue job log by file name (e.g. gold_fact_sales_2026-11-25_attempt1.log),
    as listed in the log_file column of get_pipeline_runs."""
    try:
        return ops.read_job_log(log_file)
    except (ValueError, FileNotFoundError) as err:
        return f"{err} Available logs: {', '.join(ops.list_job_logs())}"


@server.tool(annotations=READ_ONLY)
def search_runbooks(query: str, k: int = 5) -> str:
    """Search the team runbooks (hybrid vector + keyword search). Returns the best matching
    sections with file names, for you to read and cite."""
    from datapilot.rag.retriever import hybrid_search
    chunks, _usage = hybrid_search(query, k=max(1, min(k, 10)))
    return json.dumps([{"file": c.doc_id, "section": c.section, "content": c.content} for c in chunks], indent=1)


# ---------------------------------------------------------------- agent tools (LLM inside)
@server.tool(annotations=READ_ONLY)
def ask_runbooks(question: str) -> str:
    """Ask the DataPilot Knowledge agent; returns a grounded answer with runbook citations."""
    from datapilot.agents.knowledge import file_citations
    r = _knowledge_agent().answer(question)
    return file_citations(r.answer, r.retrieved) + ("\n\nSources: " + ", ".join(sorted({c.doc_id for c in r.cited})) if r.cited else "")


@server.tool(annotations=READ_ONLY)
def ask_data(question: str) -> str:
    """Ask the DataPilot SQL Analyst agent a business question; it writes and runs safe SQL itself."""
    r = _sql_agent().answer(question)
    table = to_markdown(r.result, limit=30) if r.result is not None else ""
    return f"{r.answer}\n\n{table}\n\nSQL used:\n{r.sql}".strip()


@server.tool(annotations=READ_ONLY)
def draft_incident_ticket(job_name: str, run_date: str) -> str:
    """Investigate one failed Glue job run (log, root cause, recurrence, runbook) and DRAFT an incident
    ticket. Nothing is filed: a human must approve it with scripts/triage.py --resume <thread>.
    Filing is deliberately not available over MCP."""
    from datapilot.agents.ops_triage import OpsTriage, format_ticket
    from datapilot.memory import postgres_checkpointer
    with postgres_checkpointer() as saver:
        triage = OpsTriage(saver)
        thread, state = triage.start(job_name, run_date)
        payload = triage.pending(thread)
    if payload is None:
        return state.get("outcome", {}).get("message", "Nothing to triage.")
    return (f"{format_ticket(payload['ticket'])}\n\nDRAFT ONLY - not filed. Approve with:\n"
            f"uv run python scripts/triage.py --resume {thread}")


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
