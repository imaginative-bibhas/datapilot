"""Incident tools for the Ops Triage agent.

Read side (agent_reader): find a failed run, its attempts, recurrence, whether gold was built,
open failures, existing tickets.
Write side (agent_writer, INSERT-only): file a ticket and write the audit log. These are only ever
called AFTER a human approved, from the file_ticket node of the triage graph.
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from functools import lru_cache

import psycopg
from psycopg.rows import dict_row

from datapilot.config import settings


def _read(sql: str, params: dict) -> list[dict]:
    with psycopg.connect(settings.agent_reader_url, row_factory=dict_row) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in r.items()} for r in rows]


def run_attempts(job_name: str, run_date: str) -> list[dict]:
    """Every attempt of one job for one business date, oldest first."""
    return _read("""SELECT run_id, job_name, layer, run_date, attempt, status, started_at, ended_at,
                           worker_type, num_workers, records_read, records_written, error_class,
                           error_message, log_file
                    FROM ops.pipeline_runs WHERE job_name = %(job)s AND run_date = %(d)s
                    ORDER BY attempt""", {"job": job_name, "d": run_date})


def recurrence(job_name: str, error_class: str, run_date: str, days: int = 30) -> list[dict]:
    """Earlier failures of the same job with the same error class in the last N days (incl. this one)."""
    end = date.fromisoformat(run_date)
    return _read("""SELECT run_date, attempt, error_message,
                           EXISTS (SELECT 1 FROM ops.pipeline_runs s WHERE s.job_name = f.job_name
                                   AND s.run_date = f.run_date AND s.status = 'SUCCEEDED') AS rerun_succeeded
                    FROM ops.pipeline_runs f
                    WHERE job_name = %(job)s AND error_class = %(err)s AND status = 'FAILED'
                      AND run_date BETWEEN %(start)s AND %(end)s
                    ORDER BY run_date""",
                 {"job": job_name, "err": error_class, "start": end - timedelta(days=days), "end": end})


def gold_built(run_date: str) -> bool:
    """Did gold_fact_sales succeed for this business date?"""
    rows = _read("SELECT 1 FROM ops.pipeline_runs WHERE job_name = 'gold_fact_sales' AND run_date = %(d)s "
                 "AND status = 'SUCCEEDED'", {"d": run_date})
    return bool(rows)


def open_failures() -> list[dict]:
    """(job, date) pairs whose failure has no successful attempt yet - candidates for triage."""
    return _read("""SELECT job_name, run_date, max(error_class) AS error_class
                    FROM ops.pipeline_runs f
                    WHERE status = 'FAILED' AND NOT EXISTS (
                        SELECT 1 FROM ops.pipeline_runs s WHERE s.job_name = f.job_name
                        AND s.run_date = f.run_date AND s.status = 'SUCCEEDED')
                    GROUP BY job_name, run_date ORDER BY run_date""", {})


def all_failures() -> list[dict]:
    return _read("""SELECT job_name, run_date, max(error_class) AS error_class,
                           bool_or(status = 'SUCCEEDED') AS rerun_succeeded
                    FROM ops.pipeline_runs GROUP BY job_name, run_date
                    HAVING bool_or(status = 'FAILED') ORDER BY run_date""", {})


def existing_ticket(dedup_key: str) -> dict | None:
    rows = _read("SELECT ticket_key, severity, status, approved_by, created_at FROM ops.incident_tickets "
                 "WHERE dedup_key = %(k)s", {"k": dedup_key})
    return rows[0] if rows else None


def list_tickets(limit: int = 20) -> list[dict]:
    return _read("SELECT ticket_key, severity, title, owner_team, approved_by, created_at "
                 "FROM ops.incident_tickets ORDER BY id DESC LIMIT %(n)s", {"n": limit})


@lru_cache(maxsize=1)
def job_owners() -> dict[str, str]:
    """Job -> owner team, parsed from the 'Daily jobs' table in 00-platform-overview.md.
    The runbook stays the single source of truth; code just reads it deterministically."""
    text = (settings.runbooks_dir / "00-platform-overview.md").read_text(encoding="utf-8")
    owners = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 5 and re.fullmatch(r"[a-z_]+", cells[0]) and cells[0] != "job":
            owners[cells[0]] = cells[4]
    return owners


@lru_cache(maxsize=1)
def known_teams() -> list[str]:
    """Team names from the escalation table in 09-oncall-and-escalation.md (plus job owners)."""
    text = (settings.runbooks_dir / "09-oncall-and-escalation.md").read_text(encoding="utf-8")
    teams = set(job_owners().values())
    for line in runbook_section("09-oncall-and-escalation.md", "Escalation path").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[1] not in ("Team", "") and not set(cells[1]) <= {"-"}:
            teams.update(part.strip() for part in cells[1].split("→"))
    return sorted(t for t in teams if t) if text else []


def runbook_section(file_name: str, heading: str) -> str:
    """Return one '## heading' section of a runbook (used to give the drafter the exact ticket template)."""
    text = (settings.runbooks_dir / file_name).read_text(encoding="utf-8")
    match = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(1).strip() if match else text


# ------------------------------------------------------------------ write side (agent_writer)
def file_ticket(ticket: dict, dedup_key: str, approved_by: str, drafted_by: str, thread_id: str) -> dict:
    """Insert the approved ticket. Idempotent: a second call for the same incident returns the existing
    ticket instead of creating a duplicate (important because LangGraph nodes can re-run on resume)."""
    with psycopg.connect(settings.agent_writer_url, row_factory=dict_row) as conn:
        row = conn.execute(
            """INSERT INTO ops.incident_tickets (dedup_key, title, severity, job_name, run_id, run_date,
                                                 owner_team, body, drafted_by, approved_by)
               VALUES (%(k)s, %(title)s, %(sev)s, %(job)s, %(run_id)s, %(run_date)s, %(owner)s, %(body)s,
                       %(drafted_by)s, %(approved_by)s)
               ON CONFLICT (dedup_key) DO NOTHING
               RETURNING ticket_key""",
            {"k": dedup_key, "title": ticket["title"], "sev": ticket["severity"], "job": ticket["job_name"],
             "run_id": ticket["run_id"], "run_date": ticket["run_date"], "owner": ticket.get("owner_team"),
             "body": json.dumps(ticket), "drafted_by": drafted_by, "approved_by": approved_by}).fetchone()
        created = row is not None
        if not created:
            row = conn.execute("SELECT ticket_key FROM ops.incident_tickets WHERE dedup_key = %s",
                               (dedup_key,)).fetchone()
        _log(conn, thread_id, "ticket_created" if created else "ticket_duplicate", approved_by,
             {"ticket_key": row["ticket_key"], "dedup_key": dedup_key})
    return {"ticket_key": row["ticket_key"], "created": created}


def log_action(thread_id: str, action: str, actor: str, payload: dict) -> None:
    with psycopg.connect(settings.agent_writer_url) as conn:
        _log(conn, thread_id, action, actor, payload)


def _log(conn, thread_id: str, action: str, actor: str, payload: dict) -> None:
    conn.execute("INSERT INTO ops.agent_actions (thread_id, action, actor, payload) VALUES (%s, %s, %s, %s)",
                 (thread_id, action, actor, json.dumps(payload)))
