"""Build the schema description the SQL agent sees, straight from the database catalog.

The column COMMENTs written in Phase 1 (04_gold_comments.sql) are the main input: the agent never
sees a hand-maintained copy of the schema. Change a comment, and the agent's knowledge changes.

For low-cardinality text columns we also list the actual values (e.g. channel = 'Mobile App'),
because a wrong literal ('mobile', 'App') silently returns 0 rows - the most common text-to-SQL bug.
"""
from __future__ import annotations

from functools import lru_cache

import psycopg
from psycopg import sql

from datapilot.config import settings

SCHEMA = "gold"
MAX_LISTED_VALUES = 12

COLUMNS_SQL = """
SELECT c.table_name,
       obj_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, 'pg_class') AS table_comment,
       c.column_name,
       c.data_type,
       col_description(format('%%I.%%I', c.table_schema, c.table_name)::regclass, c.ordinal_position) AS column_comment
FROM information_schema.columns c
WHERE c.table_schema = %s
ORDER BY c.table_name, c.ordinal_position
"""


@lru_cache(maxsize=1)
def schema_context() -> str:
    """Markdown description of every gold table, plus the data date range. Cached per process."""
    with psycopg.connect(settings.agent_reader_url) as conn:
        rows = conn.execute(COLUMNS_SQL, (SCHEMA,)).fetchall()
        tables: dict[str, dict] = {}
        for table, table_comment, column, dtype, comment in rows:
            t = tables.setdefault(table, {"comment": table_comment or "", "columns": []})
            values = None
            if dtype in ("text", "character varying"):
                values = _distinct_values(conn, table, column)
            t["columns"].append((column, dtype, comment or "", values))
        min_date, max_date = conn.execute(
            "SELECT min(order_date), max(order_date) FROM gold.fact_sales").fetchone()

    parts = [f"Data available: order dates {min_date} to {max_date} (latest data date = {max_date})."]
    for name, t in tables.items():
        parts.append(f"\n### {SCHEMA}.{name}\n{t['comment']}")
        for column, dtype, comment, values in t["columns"]:
            line = f"- {column} ({dtype})"
            if comment:
                line += f": {comment}"
            if values:
                line += f". Values: {', '.join(repr(v) for v in values)}"
            parts.append(line)
    return "\n".join(parts)


def _distinct_values(conn, table: str, column: str) -> list[str] | None:
    query = sql.SQL("SELECT DISTINCT {c} FROM {s}.{t} WHERE {c} IS NOT NULL LIMIT %s").format(
        c=sql.Identifier(column), s=sql.Identifier(SCHEMA), t=sql.Identifier(table))
    values = [r[0] for r in conn.execute(query, (MAX_LISTED_VALUES + 1,)).fetchall()]
    return sorted(values) if len(values) <= MAX_LISTED_VALUES else None


@lru_cache(maxsize=1)
def metric_definitions() -> str:
    """The agreed metric definitions - the same runbook the Knowledge agent uses."""
    return (settings.runbooks_dir / "08-metric-definitions.md").read_text(encoding="utf-8")
