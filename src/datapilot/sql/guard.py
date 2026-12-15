"""SQL guardrail: decide whether LLM-written SQL may run, BEFORE it reaches the database.

This is layer 1 of 4 (defence in depth):
  1. this parser check          - one read-only SELECT, gold schema only, no dangerous functions
  2. read-only transaction      - default_transaction_read_only=on   (executor.py)
  3. statement timeout          - stops runaway queries              (executor.py)
  4. agent_reader DB role       - can only SELECT from gold          (init.sql)
Any single layer can have a gap; together they make a destructive query practically impossible.

Two kinds of failure, handled differently by the agent:
  * fixable  (e.g. table not schema-qualified, syntax error) -> error is sent back to the LLM to retry
  * unsafe   (e.g. DELETE, other schemas, pg_sleep)          -> stop immediately, never retry
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

ALLOWED_SCHEMAS = {"gold"}
WRITE_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop,
               exp.Alter, exp.TruncateTable, exp.Command, exp.Grant)
BLOCKED_FUNCTIONS = {
    "pg_sleep", "pg_sleep_for", "pg_sleep_until", "pg_read_file", "pg_read_binary_file",
    "pg_ls_dir", "pg_stat_file", "lo_import", "lo_export", "dblink", "dblink_exec",
    "set_config", "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf",
}


@dataclass
class GuardResult:
    ok: bool
    reason: str = ""
    fixable: bool = True  # False = unsafe; the agent must not retry


def _blocked(reason: str) -> GuardResult:
    return GuardResult(False, reason, fixable=False)


def check_sql(sql: str) -> GuardResult:
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except sqlglot.errors.ParseError as err:
        return GuardResult(False, f"SQL syntax error: {str(err).splitlines()[0]}")

    if len(statements) != 1:
        return _blocked(f"Exactly one statement is allowed, got {len(statements)}.")
    stmt = statements[0]

    if not isinstance(stmt, exp.Query):
        return _blocked(f"Only read-only SELECT queries are allowed, got {type(stmt).__name__.upper()}.")
    write = next(stmt.find_all(*WRITE_NODES), None)
    if write is not None:
        return _blocked(f"Data-changing operation ({type(write).__name__.upper()}) is not allowed.")

    cte_names = {cte.alias_or_name.lower() for cte in stmt.find_all(exp.CTE)}
    for table in stmt.find_all(exp.Table):
        if isinstance(table.this, exp.Func):          # table functions, e.g. generate_series(...)
            continue
        schema, name = table.db.lower(), table.name.lower()
        if not schema:
            if name in cte_names:
                continue
            return GuardResult(False, f"Table '{table.name}' must be schema-qualified, e.g. gold.{table.name}.")
        if schema not in ALLOWED_SCHEMAS:
            return _blocked(f"Access to schema '{schema}' is not allowed; only the gold schema can be queried.")

    for func in stmt.find_all(exp.Func):
        fname = (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).lower()
        if fname in BLOCKED_FUNCTIONS:
            return _blocked(f"Function {fname}() is not allowed.")

    return GuardResult(True)
