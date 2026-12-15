"""Unit tests for the SQL guardrail and the SQL agent loop (no database or API key needed).

Run:  uv run pytest -q
"""
import pytest

from datapilot.agents.sql_analyst import SqlAnalystAgent, extract_sql
from datapilot.llm import Usage
from datapilot.sql.executor import QueryResult
from datapilot.sql.guard import check_sql


@pytest.mark.parametrize("sql", [
    "SELECT region, sum(net_amount) FROM gold.fact_sales WHERE is_revenue GROUP BY region",
    "WITH m AS (SELECT * FROM gold.agg_daily_sales) SELECT count(*) FROM m",
    "SELECT d::date FROM generate_series('2026-11-15'::date, '2026-11-21'::date, interval '1 day') d",
    "SELECT 1 UNION ALL SELECT 2",
])
def test_guard_allows_read_only_gold_queries(sql):
    assert check_sql(sql).ok


@pytest.mark.parametrize("sql, fragment", [
    ("DELETE FROM gold.fact_sales", "SELECT"),
    ("WITH d AS (DELETE FROM gold.fact_sales RETURNING *) SELECT * FROM d", "DELETE"),
    ("SELECT 1; DROP TABLE gold.fact_sales", "one statement"),
    ("SELECT * FROM silver.customers", "silver"),
    ("SELECT email FROM bronze.customers_raw", "bronze"),
    ("SELECT pg_sleep(30)", "pg_sleep"),
    ("UPDATE gold.fact_sales SET net_amount = 0", "SELECT"),
])
def test_guard_blocks_unsafe_sql_without_retry(sql, fragment):
    result = check_sql(sql)
    assert not result.ok and not result.fixable
    assert fragment.lower() in result.reason.lower()


def test_guard_asks_to_fix_unqualified_tables():
    result = check_sql("SELECT count(*) FROM fact_sales")
    assert not result.ok and result.fixable and "gold.fact_sales" in result.reason


def test_extract_sql_from_markdown_block():
    text = "I will sum revenue.\n```sql\nSELECT 1;\n```"
    assert extract_sql(text) == "SELECT 1"


class ScriptedLLM:
    """Returns pre-written replies in order, records what it was sent."""

    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, messages, model=None):
        self.calls.append(list(messages))
        return self.replies.pop(0), Usage(10, 5, 0.0)


def make_agent(llm, execute):
    return SqlAnalystAgent(llm=llm, execute=execute, context_fn=lambda: "schema")


def test_agent_self_corrects_after_db_error():
    llm = ScriptedLLM(["```sql\nSELECT revenue FROM gold.fact_sales\n```",
                       "```sql\nSELECT sum(net_amount) AS revenue FROM gold.fact_sales\n```",
                       "Revenue was ₹10."])

    def execute(sql):
        if "sum(" not in sql:
            return QueryResult(error='column "revenue" does not exist')
        return QueryResult(["revenue"], [(10.0,)])

    r = make_agent(llm, execute).answer("total revenue?")
    assert r.status == "answered" and [a.outcome for a in r.attempts] == ["db_error", "ok"]
    assert 'column "revenue" does not exist' in llm.calls[1][-1]["content"]  # error fed back
    assert r.answer == "Revenue was ₹10."


def test_agent_stops_immediately_on_unsafe_sql():
    llm = ScriptedLLM(["```sql\nDELETE FROM gold.fact_sales WHERE status = 'CANCELLED'\n```"])

    def execute(sql):
        raise AssertionError("unsafe SQL must never reach the database")

    r = make_agent(llm, execute).answer("delete cancelled orders")
    assert r.status == "blocked" and len(llm.calls) == 1


def test_agent_passes_on_refusal():
    llm = ScriptedLLM(["REFUSE: email addresses are not available in the gold schema"])
    r = make_agent(llm, lambda sql: None).answer("emails of top customers")
    assert r.status == "refused" and "email" in r.answer


def test_money_is_formatted_by_code_not_llm():
    from datapilot.sql.executor import QueryResult, format_inr, to_markdown
    assert [format_inr(v) for v in (45473.15, 206350, 234330830.05, -150000)] == [
        "₹45,473", "₹2.06 lakh", "₹23.43 crore", "-₹1.50 lakh"]
    md = to_markdown(QueryResult(["order_date", "orders", "net_revenue"], [("2026-11-19", 31, 206350.0)]))
    assert "206,350.00 (₹2.06 lakh)" in md and "| 31 |" in md      # order counts are not money
