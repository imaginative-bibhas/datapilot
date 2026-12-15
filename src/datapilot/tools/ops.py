"""Ops tools: pipeline run history and job logs.

These are FIXED-FUNCTION tools: the LLM only chooses the arguments (dates, job name), never the SQL
or the file path. Compare with the SQL Analyst, where the LLM writes the query and needs a heavy
guardrail. Prefer fixed-function tools whenever the question shape is known in advance.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from datapilot.config import ROOT, settings

LOG_DIR = (ROOT / "data" / "logs").resolve()
MAX_LOG_CHARS = 12_000

RUNS_SQL = """
SELECT run_date, job_name, layer, attempt, status, started_at, ended_at, worker_type, num_workers,
       records_read, records_written, error_class, error_message, log_file
FROM ops.pipeline_runs
WHERE run_date BETWEEN %(date_from)s AND %(date_to)s
  AND (%(job_name)s::text IS NULL OR job_name = %(job_name)s)
  AND (NOT %(only_failed)s OR status = 'FAILED')
ORDER BY run_date, started_at
LIMIT 200
"""


def _as_date(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def latest_run_date() -> date:
    with psycopg.connect(settings.agent_reader_url) as conn:
        return conn.execute("SELECT max(run_date) FROM ops.pipeline_runs").fetchone()[0]


def get_pipeline_runs(date_from: str | date | None = None, date_to: str | date | None = None,
                      job_name: str | None = None, only_failed: bool = False) -> list[dict]:
    """Glue job runs between two business dates (inclusive). Defaults to the last 7 days of runs."""
    end = _as_date(date_to) or latest_run_date()
    start = _as_date(date_from) or end - timedelta(days=6)
    if start > end:
        start, end = end, start
    params = {"date_from": start, "date_to": end, "job_name": job_name or None, "only_failed": bool(only_failed)}
    with psycopg.connect(settings.agent_reader_url, row_factory=dict_row) as conn:
        rows = conn.execute(RUNS_SQL, params).fetchall()
    for row in rows:
        for key in ("run_date", "started_at", "ended_at"):
            row[key] = row[key].isoformat() if row[key] else None
    return rows


def format_runs(rows: list[dict]) -> str:
    """Compact text table for prompts and the console."""
    if not rows:
        return "No pipeline runs found for that filter."
    failed = [r for r in rows if r["status"] == "FAILED"]
    lines = [f"{len(rows)} run(s), {len(failed)} failed.",
             "| run_date | job | attempt | status | workers | error_class | error | log_file |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["status"] == "FAILED" or len(rows) <= 30:
            lines.append(f"| {r['run_date']} | {r['job_name']} | {r['attempt']} | {r['status']} | "
                         f"{r['num_workers']} x {r['worker_type']} | {r['error_class'] or ''} | "
                         f"{(r['error_message'] or '')[:120]} | {r['log_file'] or ''} |")
    if len(rows) > 30:
        lines.append(f"(showing failed runs only; {len(rows) - len(failed)} successful runs hidden)")
    return "\n".join(lines)


def read_job_log(log_file: str, max_chars: int = MAX_LOG_CHARS) -> str:
    """Return a job log from data/logs. Only bare file names inside that folder are allowed."""
    name = Path(str(log_file).replace("\\", "/")).name
    path = (LOG_DIR / name).resolve()
    if path.parent != LOG_DIR or path.suffix != ".log":
        raise ValueError("Only .log files inside data/logs can be read.")
    if not path.exists():
        raise FileNotFoundError(f"No log file named {name}.")
    text = path.read_text(encoding="utf-8")
    return text if len(text) <= max_chars else text[:max_chars // 2] + "\n...[truncated]...\n" + text[-max_chars // 2:]


def list_job_logs() -> list[str]:
    return sorted(p.name for p in LOG_DIR.glob("*.log"))
