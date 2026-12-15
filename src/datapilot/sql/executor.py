"""Run approved SQL as the read-only agent_reader role, with a timeout and a row cap."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

import psycopg

from datapilot.config import settings

MAX_ROWS = 500
TIMEOUT_MS = 15_000


@dataclass
class QueryResult:
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    truncated: bool = False
    elapsed_s: float = 0.0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


def _clean(value):
    """Make values JSON/prompt friendly."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    return value


def run_readonly(sql: str, max_rows: int = MAX_ROWS, timeout_ms: int = TIMEOUT_MS) -> QueryResult:
    if not settings.agent_reader_url:
        raise RuntimeError("AGENT_READER_URL is not set - check your .env file")
    started = time.perf_counter()
    options = f"-c statement_timeout={timeout_ms} -c default_transaction_read_only=on"
    try:
        with psycopg.connect(settings.agent_reader_url, options=options) as conn:
            cur = conn.execute(sql)
            columns = [d.name for d in cur.description or []]
            fetched = cur.fetchmany(max_rows + 1)
            conn.rollback()  # nothing to commit; read-only anyway
    except psycopg.Error as err:
        diag = getattr(err, "diag", None)
        message = (diag.message_primary if diag and diag.message_primary else str(err)).strip()
        hint = f" HINT: {diag.message_hint}" if diag and diag.message_hint else ""
        return QueryResult(error=f"{message}{hint}", elapsed_s=time.perf_counter() - started)
    rows = [tuple(_clean(v) for v in row) for row in fetched[:max_rows]]
    return QueryResult(columns, rows, len(fetched) > max_rows, time.perf_counter() - started)


def to_markdown(result: QueryResult, limit: int = 50) -> str:
    """Render rows as a markdown table for prompts and the console."""
    if not result.columns:
        return "(no columns)"
    if not result.rows:
        return "(0 rows)"

    def fmt(v):
        if v is None:
            return "NULL"
        if isinstance(v, float):
            return f"{v:,.2f}"
        return str(v)

    lines = ["| " + " | ".join(result.columns) + " |", "|" + "---|" * len(result.columns)]
    lines += ["| " + " | ".join(fmt(v) for v in row) + " |" for row in result.rows[:limit]]
    if len(result.rows) > limit or result.truncated:
        lines.append(f"... ({len(result.rows)}{'+' if result.truncated else ''} rows total, first {limit} shown)")
    return "\n".join(lines)
