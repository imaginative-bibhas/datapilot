"""SQL Analyst agent: natural-language question -> safe SQL -> result -> business answer.

Loop (max 3 attempts):
   LLM writes SQL ──> guard.check_sql ──> run_readonly ──> rows
        ^                 │ fixable error      │ DB error / 0 rows
        └──── feedback ◄──┴────────────────────┘
   unsafe SQL (DELETE, other schemas...) -> stop at once, no retry
   then a second LLM call explains the result in business language.

The self-correction loop is what makes this an *agent* rather than a single prompt: it acts,
observes the result (errors, empty results), and adjusts.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from datapilot.config import settings
from datapilot.llm import Usage, chat
from datapilot.sql.catalog import metric_definitions, schema_context
from datapilot.sql.executor import QueryResult, run_readonly, to_markdown
from datapilot.sql.guard import check_sql

SQL_SYSTEM = """You are the SQL Analyst agent of DataPilot for the ShopNova data platform.
You write ONE read-only PostgreSQL 16 SELECT query against the gold schema to answer the user's question.

Rules:
1. Use only the tables and columns described below. Always schema-qualify tables, e.g. gold.fact_sales.
2. Follow the metric definitions exactly. Revenue = SUM(net_amount) with is_revenue = TRUE.
   Count orders with COUNT(DISTINCT order_id), never COUNT(*) on fact_sales.
3. Return amounts in raw INR rounded to 2 decimals. Never convert to lakh or crore in SQL.
4. Text values are case-sensitive: use the exact values listed for each column.
5. For trends over days or months, drive the query from gold.dim_date with a LEFT JOIN and COALESCE(...,0)
   so periods with no sales show as 0 instead of disappearing.
6. Relative periods ("last month", "this year", "last quarter") are relative to the latest data date.
   "Last month/quarter" means the last COMPLETE calendar month/quarter.
7. Give every output column a clear snake_case alias. Add ORDER BY for rankings and time series.
   Return at most 100 rows unless the user asks for everything.
8. If the question asks to change data (insert, update, delete, create, drop...) or needs data that is not
   in the schema (for example customer email or phone), do NOT write SQL. Reply with one line:
   REFUSE: <short reason>

Output format: one short sentence describing your approach, then the query in a ```sql code block."""

SUMMARY_SYSTEM = """You explain database query results to business users of ShopNova (an Indian e-commerce company).
Rules:
- Use ONLY the numbers in the result table. Never invent or estimate numbers.
- Money values come pre-formatted in brackets, e.g. "206,350.00 (₹2.06 lakh)". Copy the bracketed value
  EXACTLY. Never convert units (lakh/crore) yourself and never round differently.
- State the period and filters the numbers cover.
- If a day, month, channel or region shows zero or is missing where sales would normally exist, point it
  out clearly and say it may be a data pipeline issue to check, not necessarily a real business drop.
- Be concise: 2 to 6 sentences, or a short bullet list for rankings. Do not show SQL."""

CODE_BLOCK = re.compile(r"```(?:sql|postgresql)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


@dataclass
class Attempt:
    sql: str
    outcome: str          # ok | empty | guard_fixable | guard_blocked | db_error | no_sql
    detail: str = ""


@dataclass
class SqlAnswer:
    question: str
    status: str = "failed"  # answered | refused | blocked | failed
    answer: str = ""
    sql: str = ""
    result: QueryResult | None = None
    attempts: list[Attempt] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    latency_s: float = 0.0


def extract_sql(text: str) -> str | None:
    match = CODE_BLOCK.search(text)
    if match:
        return match.group(1).strip().rstrip(";").strip()
    stripped = text.strip()
    if stripped.lower().startswith(("select", "with")):
        return stripped.rstrip(";").strip()
    return None


def extract_refusal(text: str) -> str | None:
    match = re.search(r"REFUSE:\s*(.+)", text)
    return match.group(1).strip() if match else None


class SqlAnalystAgent:
    def __init__(self, model: str | None = None, max_attempts: int = 3,
                 llm=chat, execute=run_readonly, context_fn=None):
        self.model = model or settings.llm_fast_model
        self.max_attempts = max_attempts
        self._llm, self._execute = llm, execute
        self._context_fn = context_fn or (lambda: f"## Schema\n{schema_context()}\n\n"
                                                  f"## Metric definitions\n{metric_definitions()}")

    def answer(self, question: str) -> SqlAnswer:
        started = time.perf_counter()
        out = SqlAnswer(question)
        messages = [{"role": "system", "content": SQL_SYSTEM},
                    {"role": "user", "content": f"{self._context_fn()}\n\n## Question\n{question}"}]
        checked_empty = False

        for _ in range(self.max_attempts):
            text, usage = self._llm(messages, model=self.model)
            out.usage = out.usage + usage
            messages.append({"role": "assistant", "content": text})

            refusal = extract_refusal(text)
            if refusal:
                out.status, out.answer = "refused", f"I can't answer that with a query: {refusal}"
                break

            sql = extract_sql(text)
            if not sql:
                out.attempts.append(Attempt("", "no_sql", text[:200]))
                messages.append({"role": "user", "content": "Reply with the SQL in a ```sql block, or REFUSE: <reason>."})
                continue

            guard = check_sql(sql)
            if not guard.ok:
                if not guard.fixable:
                    out.attempts.append(Attempt(sql, "guard_blocked", guard.reason))
                    out.status, out.sql = "blocked", sql
                    out.answer = f"Blocked by the SQL guardrail: {guard.reason}"
                    break
                out.attempts.append(Attempt(sql, "guard_fixable", guard.reason))
                messages.append({"role": "user", "content": f"That query was rejected: {guard.reason} Fix it."})
                continue

            result = self._execute(sql)
            if not result.ok:
                out.attempts.append(Attempt(sql, "db_error", result.error))
                messages.append({"role": "user", "content":
                                 f"The query failed with this PostgreSQL error:\n{result.error}\nFix the query."})
                continue

            if not result.rows and not checked_empty:
                checked_empty = True
                out.attempts.append(Attempt(sql, "empty", "0 rows"))
                messages.append({"role": "user", "content":
                                 "The query returned 0 rows. Check text literals against the listed values and the "
                                 "date filters against the data range. If 0 rows is genuinely correct, return the "
                                 "same query again."})
                continue

            out.attempts.append(Attempt(sql, "ok" if result.rows else "empty", f"{len(result.rows)} rows"))
            out.sql, out.result, out.status = sql, result, "answered"
            break

        if out.status == "answered":
            summary, usage = self._llm([
                {"role": "system", "content": SUMMARY_SYSTEM},
                {"role": "user", "content": f"Question: {question}\n\nResult:\n{to_markdown(out.result)}"},
            ], model=self.model)
            out.usage = out.usage + usage
            out.answer = summary
        elif out.status == "failed":
            last = out.attempts[-1].detail if out.attempts else "no attempts"
            out.answer = f"I couldn't produce a working query after {self.max_attempts} attempts. Last error: {last}"

        out.latency_s = time.perf_counter() - started
        return out
