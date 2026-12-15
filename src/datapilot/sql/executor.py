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


MONEY_WORDS = ("revenue", "amount", "margin", "aov", "cost", "sales", "price", "discount", "value", "inr")


def format_inr(value: float) -> str:
    """Rupees in the units the business uses. Done in CODE: LLMs make unit-conversion mistakes
    (we saw "₹2.06 crore" for a value of about ₹2 lakh)."""
    sign, v = ("-" if value < 0 else ""), abs(value)
    if v >= 1e7:
        return f"{sign}₹{v / 1e7:.2f} crore"
    if v >= 1e5:
        return f"{sign}₹{v / 1e5:.2f} lakh"
    return f"{sign}₹{v:,.0f}"


def is_money_column(name: str) -> bool:
    return any(word in name.lower() for word in MONEY_WORDS)


def to_markdown(result: QueryResult, limit: int = 50) -> str:
    """Render rows as a markdown table for prompts and the console.
    Money columns get a ready-made rupee value in brackets, e.g. 206,350.00 (₹2.06 lakh)."""
    if not result.columns:
        return "(no columns)"
    if not result.rows:
        return "(0 rows)"
    money = [is_money_column(c) for c in result.columns]

    def fmt(v, is_money):
        if v is None:
            return "NULL"
        if isinstance(v, (int, float)) and not isinstance(v, bool) and is_money:
            return f"{v:,.2f} ({format_inr(float(v))})"
        if isinstance(v, float):
            return f"{v:,.2f}"
        return str(v)

    lines = ["| " + " | ".join(result.columns) + " |", "|" + "---|" * len(result.columns)]
    lines += ["| " + " | ".join(fmt(v, m) for v, m in zip(row, money)) + " |" for row in result.rows[:limit]]
    if len(result.rows) > limit or result.truncated:
        lines.append(f"... ({len(result.rows)}{'+' if result.truncated else ''} rows total, first {limit} shown)")
    return "\n".join(lines)
