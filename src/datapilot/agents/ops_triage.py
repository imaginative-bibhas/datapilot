"""Ops Triage agent: investigates one failed pipeline run and drafts an incident ticket that a HUMAN
must approve before anything is written.

  gather ─► diagnose ─► lookup ─► draft ─► approval ⏸ ─► file_ticket ─► END
  (code)    (LLM)       (RAG)     (LLM)    interrupt()     (code, write)
     └─ no failure found ───────────────────────────────────────────► END

Design rules shown here:
  * Facts by code, judgement by LLM. Run ids, attempts, recurrence, "was it rerun?", backfill need and
    the owning team come from the database/runbook through code. The LLM only does what needs judgement:
    reading the log, explaining the cause, choosing severity from the runbook rules, writing the fixes.
  * Verify LLM claims. "Evidence" log lines the LLM quotes are checked against the real log; any line
    that is not literally in the log is dropped (and counted), so the ticket can't cite invented evidence.
  * Human in the loop. approval() calls interrupt(): the graph stops, its state is saved in Postgres, and
    it waits - minutes or days, across restarts - until a person resumes it with approve/reject/edits.
  * Side effects after the pause, and idempotent. LangGraph re-runs the interrupted node when resumed, so
    the approval node has no side effects; writing happens in file_ticket, which is safe to repeat
    (unique dedup_key -> a second run returns the existing ticket).
  * Least privilege. Filing uses agent_writer, which can only INSERT tickets and audit rows.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from datapilot.config import settings
from datapilot.llm import chat

CATEGORIES = ["schema_drift", "out_of_memory", "data_quality", "access_denied", "iceberg_commit_conflict",
              "missing_source_file", "other"]
SEVERITIES = ["P1", "P2", "P3", "P4"]
EDITABLE_FIELDS = {"title", "severity", "severity_reason", "escalate_to", "business_impact", "immediate_fix",
                   "permanent_fix", "suspected_root_cause", "symptom"}


class TriageState(TypedDict, total=False):
    thread_id: str
    job_name: str
    run_date: str
    facts: dict            # deterministic facts gathered by code
    log_text: str
    diagnosis: dict        # LLM: category, root cause, verified evidence
    guidance: dict         # Knowledge agent answer + runbook sources
    ticket: dict           # the draft shown to the human
    review: dict           # the human decision
    outcome: dict          # what happened at the end
    cost_usd: float


DIAGNOSE_SYSTEM = f"""You are the Ops Triage agent for the ShopNova data platform (AWS Glue, Spark, Iceberg).
You get facts about one failed job run and its driver log. Find the root cause.

Return ONLY JSON:
{{"category": one of {CATEGORIES},
  "root_cause": "1-2 sentences, specific (which column/role/table/stage), based on the log",
  "evidence": ["up to 4 log lines copied EXACTLY, character for character, from the log"],
  "confidence": "high" | "medium" | "low"}}
Never paraphrase evidence lines. If the log does not show the cause, say so and use confidence "low"."""

DRAFT_SYSTEM = """You draft incident tickets for the ShopNova data platform team.
Use ONLY the facts, diagnosis and runbook guidance provided. Follow the severity rules exactly.

Return ONLY JSON:
{"short_cause": "max 8 words for the title",
 "severity": "P1" | "P2" | "P3" | "P4",
 "severity_reason": "which severity rule applies and why, in one sentence",
 "symptom": "error class + the key error, one sentence",
 "suspected_root_cause": "1-2 sentences",
 "business_impact": "which tables/channels/dashboards are affected and whether gold is incomplete or late",
 "immediate_fix": "what to do now (from the runbook guidance)",
 "permanent_fix": "what prevents a repeat (from the runbook guidance); say if it is overdue",
 "escalate_to": "team that must act if not the owner, else null"}

Rules:
- facts.gold_impact and facts.gold_status are computed from the run timeline and are AUTHORITATIVE.
  Base business_impact and severity on them (gold missing, late after 06:00, incomplete revenue, stale
  dimension, or complete and only delayed).
- facts.rerun_kind says whether it was an automatic retry or a manual rerun. Only call it an automatic
  retry if it says so.
- Only call the failure recurring, or a fix overdue because of recurrence, if facts.recurring is true.
  Then follow any runbook rule about raising the priority of recurring failures.
- escalate_to must be one of these exact team names, or null: Data Ingestion, Data Platform, Analytics
  Engineering, Cloud Platform, Vendor Management. Vendor/partner file or schema issues -> Vendor Management;
  IAM/S3/KMS -> Cloud Platform.
- Do not invent teams, commands or thresholds that are not in the guidance or facts."""


def verify_evidence(lines: list[str], log_text: str) -> tuple[list[str], int]:
    """Keep only evidence lines that really appear in the log. Returns (verified, rejected_count)."""
    verified, rejected = [], 0
    for line in lines or []:
        needle = line.strip()
        # allow the LLM to drop the timestamp prefix, but the rest must match exactly
        if needle and (needle in log_text or re.sub(r"^\S+ \S+ ", "", needle) in log_text):
            verified.append(needle)
        else:
            rejected += 1
    return verified, rejected


def parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        return json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        return {}


def validate_team(name: str | None, teams: list[str]) -> tuple[str | None, str | None]:
    """Keep an LLM-suggested team only if it is a real team from the runbooks. Returns (team, note)."""
    if not name or str(name).strip().lower() in ("null", "none", "n/a", ""):
        return None, None
    for team in sorted(teams, key=len, reverse=True):   # longest first: "Data Platform Lead" before "Data Platform"
        if team.lower() in str(name).lower():
            return team, None
    return None, (f"LLM suggested escalating to '{name}', which is not a team in "
                  f"09-oncall-and-escalation.md; removed. Known teams: {', '.join(teams)}.")


def apply_review_edits(ticket: dict, edits: dict) -> tuple[dict, list[str]]:
    """Apply a reviewer's edits to editable fields only. Returns (new ticket, ignored field names)."""
    updated, ignored = dict(ticket), []
    for key, value in (edits or {}).items():
        if key not in EDITABLE_FIELDS or (key == "severity" and value not in SEVERITIES):
            ignored.append(key)
            continue
        updated[key] = value
    if "severity" in (edits or {}) and "severity" not in ignored:
        updated["title"] = re.sub(r"^\[P\d\]", f"[{updated['severity']}]", updated["title"])
    return updated, ignored


# ----------------------------------------------------------------------------- timeline facts (code, not LLM)
IST = timezone(timedelta(hours=5, minutes=30))
REVENUE_JOBS = {"ingest_orders_web", "ingest_orders_app", "ingest_orders_marketplace", "silver_orders"}
GOLD_JOB = "gold_fact_sales"


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def gold_sla(run_date: str) -> datetime:
    """Gold must be ready by 06:00 IST the morning after the business date (01-sla-and-severity.md)."""
    d = datetime.fromisoformat(run_date)
    return datetime(d.year, d.month, d.day, 6, 0, tzinfo=IST) + timedelta(days=1)


def retry_kind(attempts: list[dict]) -> str:
    """Automatic retry (< 30 min after the failure) vs manual rerun hours later vs no successful rerun."""
    failed = [a for a in attempts if a["status"] == "FAILED"]
    ok = [a for a in attempts if a["status"] == "SUCCEEDED"]
    if not failed or not ok:
        return "no successful rerun"
    gap = _ts(ok[0]["started_at"]) - _ts(failed[0]["ended_at"])
    minutes = int(gap.total_seconds() // 60)
    if minutes <= 30:
        return f"automatic retry {minutes} min after the failure"
    return f"manual rerun {minutes / 60:.1f} hours after the failure"


def assess_gold_impact(job: str, run_date: str, attempts: list[dict], gold_attempts: list[dict]) -> dict:
    """Did this failure leave gold missing, late or incomplete? Decided from the run timeline.
    status: not_built | late_after_sla | incomplete_revenue | stale_dimension | complete_delayed"""
    sla = gold_sla(run_date)
    gold_ok = [a for a in gold_attempts if a["status"] == "SUCCEEDED"]
    if job == GOLD_JOB:
        if not gold_ok:
            return {"status": "not_built", "detail": "gold_fact_sales has NOT succeeded for this date: gold is "
                    "missing/stale for this date and the 06:00 SLA was missed."}
        ready = _ts(gold_ok[-1]["ended_at"])
        if ready > sla:
            return {"status": "late_after_sla", "detail": f"gold was rebuilt by a rerun but only at "
                    f"{ready.astimezone(IST):%H:%M} IST, after the 06:00 SLA."}
        return {"status": "complete_delayed", "detail": "gold was rebuilt before the 06:00 SLA."}
    if not gold_ok:
        return {"status": "not_built", "detail": "gold_fact_sales has not succeeded for this date."}
    fix = next((a for a in attempts if a["status"] == "SUCCEEDED"), None)
    gold_start = _ts(gold_ok[-1]["started_at"])
    kind = "orders/revenue" if job in REVENUE_JOBS else "dimension (customers/products)"
    if fix is not None and _ts(fix["ended_at"]) <= gold_start:
        return {"status": "complete_delayed", "detail": f"this job's data was fixed before gold was built at "
                f"{gold_start.astimezone(IST):%H:%M} IST: gold is complete, the job was only delayed."}
    when = "never fixed" if fix is None else f"fixed only at {_ts(fix['ended_at']).astimezone(IST):%H:%M} IST"
    if job in REVENUE_JOBS:
        return {"status": "incomplete_revenue", "detail": f"gold was published at {gold_start.astimezone(IST):%H:%M} "
                f"IST WITHOUT this job's {kind} data ({when}) and was not rebuilt: gold revenue for this date "
                f"is incomplete."}
    return {"status": "stale_dimension", "detail": f"gold was published at {gold_start.astimezone(IST):%H:%M} IST "
            f"using the previous {kind} snapshot ({when}); revenue totals are not affected."}


def severity_floor(gold_status: str) -> tuple[str, str] | None:
    """Policy minimum from 01-sla-and-severity.md: gold not ready by 06:00, or gold revenue wrong/incomplete,
    is always P1. The LLM may choose a higher-impact level but never a lower one in these cases."""
    if gold_status in ("not_built", "late_after_sla", "incomplete_revenue"):
        return "P1", f"policy floor: gold status is '{gold_status}' (P1 rule in 01-sla-and-severity.md)"
    return None


@dataclass
class TriageDeps:
    llm: Callable = chat
    model: str | None = None
    knowledge_agent: object = None
    run_attempts: Callable = None
    recurrence: Callable = None
    gold_built: Callable = None
    existing_ticket: Callable = None
    read_log: Callable = None
    job_owners: Callable = None
    severity_rules: Callable = None
    ticket_template: Callable = None
    known_teams: Callable = list
    file_ticket: Callable = None
    log_action: Callable = None
    extra: dict = field(default_factory=dict)


def default_triage_deps(model: str | None = None) -> TriageDeps:
    from datapilot.agents.knowledge import KnowledgeAgent
    from datapilot.tools import incidents
    from datapilot.tools.ops import read_job_log
    return TriageDeps(
        llm=chat, model=model or settings.llm_fast_model, knowledge_agent=KnowledgeAgent(model=model),
        run_attempts=incidents.run_attempts, recurrence=incidents.recurrence, gold_built=incidents.gold_built,
        existing_ticket=incidents.existing_ticket, read_log=read_job_log, job_owners=incidents.job_owners,
        severity_rules=lambda: incidents.runbook_section("01-sla-and-severity.md", "Severity levels"),
        ticket_template=lambda: incidents.runbook_section("09-oncall-and-escalation.md", "Incident ticket template"),
        file_ticket=incidents.file_ticket, log_action=incidents.log_action, known_teams=incidents.known_teams)


def build_triage_graph(deps: TriageDeps) -> StateGraph:

    def gather(state: TriageState) -> dict:
        attempts = deps.run_attempts(state["job_name"], state["run_date"])
        failed = [a for a in attempts if a["status"] == "FAILED"]
        if not failed:
            return {"facts": {"found": False}, "outcome": {
                "status": "no_failure", "message": f"No failed run of {state['job_name']} on {state['run_date']}."}}
        run = failed[-1]
        rerun_ok = any(a["status"] == "SUCCEEDED" for a in attempts)
        history = deps.recurrence(state["job_name"], run["error_class"], state["run_date"])
        gold_attempts = attempts if state["job_name"] == GOLD_JOB else deps.run_attempts(GOLD_JOB, state["run_date"])
        gold = assess_gold_impact(state["job_name"], state["run_date"], attempts, gold_attempts)
        dedup_key = f"{state['job_name']}|{state['run_date']}|{run['error_class']}"
        facts = {
            "found": True, "job_name": run["job_name"], "layer": run["layer"], "run_date": run["run_date"],
            "run_id": run["run_id"], "attempt": run["attempt"], "error_class": run["error_class"],
            "error_message": run["error_message"], "workers": f"{run['num_workers']} x {run['worker_type']}",
            "log_file": run["log_file"], "attempts": [f"attempt {a['attempt']}: {a['status']} "
                                                      f"({a['num_workers']} x {a['worker_type']})" for a in attempts],
            "rerun_succeeded": rerun_ok,
            "rerun_kind": retry_kind(attempts),
            "gold_impact": gold["detail"],
            "gold_status": gold["status"],
            "recurring": len(history) >= 2,
            "recurrence_count_30d": len(history),
            "recurrence": [f"{h['run_date']} ({'rerun ok' if h['rerun_succeeded'] else 'NOT rerun'})" for h in history],
            "owner_team": deps.job_owners().get(run["job_name"], "Unknown - check 00-platform-overview.md"),
            "backfill_needed": not rerun_ok,
            "dedup_key": dedup_key,
            "existing_ticket": deps.existing_ticket(dedup_key),
        }
        log_text = ""
        if run.get("log_file"):
            try:
                log_text = deps.read_log(run["log_file"])
            except (ValueError, FileNotFoundError):
                log_text = ""
        return {"facts": facts, "log_text": log_text, "cost_usd": 0.0}

    def after_gather(state: TriageState) -> str:
        return "diagnose" if state["facts"].get("found") else END

    def diagnose(state: TriageState) -> dict:
        facts = state["facts"]
        log = state.get("log_text") or "(no log file exported for this run)"
        text, usage = deps.llm([{"role": "system", "content": DIAGNOSE_SYSTEM},
                                {"role": "user", "content": f"Facts:\n{json.dumps(facts, indent=1)}\n\nLog:\n{log}"}],
                               model=deps.model)
        raw = parse_json(text)
        evidence, rejected = verify_evidence(raw.get("evidence", []), state.get("log_text", ""))
        category = raw.get("category") if raw.get("category") in CATEGORIES else "other"
        diagnosis = {"category": category, "root_cause": raw.get("root_cause", "Could not determine."),
                     "evidence": evidence, "evidence_rejected": rejected,
                     "confidence": raw.get("confidence", "low")}
        return {"diagnosis": diagnosis, "cost_usd": state.get("cost_usd", 0.0) + usage.cost_usd}

    def lookup(state: TriageState) -> dict:
        facts, diag = state["facts"], state["diagnosis"]
        question = (f"{diag['category'].replace('_', ' ')} failure in Glue job {facts['job_name']} "
                    f"({facts['error_class']}): {diag['root_cause']} What is the immediate fix, the permanent fix, "
                    f"is a backfill needed, and which team owns it?")
        context = (f"Rerun: {facts['rerun_kind']}. Gold impact: {facts['gold_impact']} "
                   f"Same failure {facts['recurrence_count_30d']} time(s) in 30 days.")
        r = deps.knowledge_agent.answer(question, context=context)
        from datapilot.agents.knowledge import file_citations
        guidance = {"answer": file_citations(r.answer, r.retrieved),
                    "sources": sorted({c.doc_id for c in r.cited})}
        return {"guidance": guidance, "cost_usd": state.get("cost_usd", 0.0) + r.usage.cost_usd}

    def draft(state: TriageState) -> dict:
        facts, diag, guide = state["facts"], state["diagnosis"], state["guidance"]
        prompt = (f"Facts (from the database, authoritative):\n{json.dumps(facts, indent=1)}\n\n"
                  f"Diagnosis:\n{json.dumps(diag, indent=1)}\n\n"
                  f"Runbook guidance:\n{guide['answer']}\n\n"
                  f"Severity rules (01-sla-and-severity.md):\n{deps.severity_rules()}\n\n"
                  f"Ticket template (09-oncall-and-escalation.md):\n{deps.ticket_template()}")
        text, usage = deps.llm([{"role": "system", "content": DRAFT_SYSTEM},
                                {"role": "user", "content": prompt}], model=deps.model)
        raw = parse_json(text)
        severity = raw.get("severity") if raw.get("severity") in SEVERITIES else "P2"
        reason = (raw.get("severity_reason", "") if raw.get("severity") in SEVERITIES
                  else "LLM gave no valid severity; defaulted to P2 - please review.")
        escalate_to, escalation_note = validate_team(raw.get("escalate_to"), deps.known_teams())
        floor = severity_floor(facts["gold_status"])
        if floor and SEVERITIES.index(severity) > SEVERITIES.index(floor[0]):  # LLM chose a lower severity
            reason = f"Raised from {severity} to {floor[0]} by {floor[1]}. LLM reason was: {reason}"
            severity = floor[0]
        ticket = {
            # judgement fields (LLM, checked by policy)
            "severity": severity,
            "severity_reason": reason,
            "symptom": raw.get("symptom", f"{facts['error_class']}: {facts['error_message']}"),
            "suspected_root_cause": raw.get("suspected_root_cause", diag["root_cause"]),
            "business_impact": raw.get("business_impact") or facts["gold_impact"],
            "gold_status": facts["gold_status"],
            "rerun_kind": facts["rerun_kind"],
            "immediate_fix": raw.get("immediate_fix", ""),
            "permanent_fix": raw.get("permanent_fix", ""),
            "escalate_to": escalate_to,
            "escalation_note": escalation_note,
            # fact fields (code) - never taken from the LLM
            "title": f"[{severity}] {facts['job_name']} failed for {facts['run_date']}: "
                     f"{raw.get('short_cause') or diag['category'].replace('_', ' ')}",
            "job_name": facts["job_name"], "run_id": facts["run_id"], "run_date": facts["run_date"],
            "attempt": facts["attempt"], "owner_team": facts["owner_team"],
            "evidence": diag["evidence"], "log_file": facts["log_file"],
            "backfill_needed": facts["backfill_needed"],
            "backfill_dates": [facts["run_date"]] if facts["backfill_needed"] else [],
            "related_incidents": [r for r in facts["recurrence"] if not r.startswith(facts["run_date"])],
            "runbooks": guide["sources"],
            "confidence": diag["confidence"],
        }
        return {"ticket": ticket, "cost_usd": state.get("cost_usd", 0.0) + usage.cost_usd}

    def approval(state: TriageState) -> dict:
        # NO side effects before interrupt(): this node runs again from the top when resumed.
        review = interrupt({"ticket": state["ticket"], "existing_ticket": state["facts"].get("existing_ticket"),
                            "evidence_rejected": state["diagnosis"]["evidence_rejected"]})
        decision = str(review.get("decision", "")).lower()
        if decision not in ("approve", "reject"):
            decision = "reject"
        ticket, ignored = apply_review_edits(state["ticket"], review.get("edits", {}))
        return {"ticket": ticket, "review": {"decision": decision, "reviewer": review.get("reviewer") or "unknown",
                                             "comment": review.get("comment", ""), "ignored_edits": ignored}}

    def file_ticket(state: TriageState) -> dict:
        review, ticket, facts = state["review"], state["ticket"], state["facts"]
        thread = state.get("thread_id") or thread_for(facts["job_name"], facts["run_date"])
        if review["decision"] != "approve":
            deps.log_action(thread, "ticket_rejected", review["reviewer"],
                            {"dedup_key": facts["dedup_key"], "comment": review["comment"], "ticket": ticket})
            return {"outcome": {"status": "rejected", "message": "Ticket not filed (rejected by reviewer)."}}
        result = deps.file_ticket(ticket, facts["dedup_key"], review["reviewer"],
                                  deps.model or settings.llm_fast_model, thread)
        status = "filed" if result["created"] else "duplicate"
        message = (f"Ticket {result['ticket_key']} filed ({ticket['severity']}), approved by {review['reviewer']}."
                   if result["created"]
                   else f"Ticket {result['ticket_key']} already existed for this incident; nothing new created.")
        return {"outcome": {"status": status, "ticket_key": result["ticket_key"], "message": message}}

    g = StateGraph(TriageState)
    for name, fn in [("gather", gather), ("diagnose", diagnose), ("lookup", lookup), ("draft", draft),
                     ("approval", approval), ("file_ticket", file_ticket)]:
        g.add_node(name, fn)
    g.add_edge(START, "gather")
    g.add_conditional_edges("gather", after_gather, ["diagnose", END])
    g.add_edge("diagnose", "lookup")
    g.add_edge("lookup", "draft")
    g.add_edge("draft", "approval")
    g.add_edge("approval", "file_ticket")
    g.add_edge("file_ticket", END)
    return g


def thread_for(job_name: str, run_date: str) -> str:
    return f"triage-{job_name}-{run_date}"


class OpsTriage:
    """Compiled triage graph + checkpointer. One thread per incident: triage-<job>-<date>."""

    def __init__(self, checkpointer, deps: TriageDeps | None = None, model: str | None = None):
        self.graph = build_triage_graph(deps or default_triage_deps(model)).compile(checkpointer=checkpointer)

    def _config(self, thread_id: str) -> dict:
        return {"configurable": {"thread_id": thread_id}}

    def start(self, job_name: str, run_date: str, thread_id: str | None = None) -> tuple[str, dict]:
        """Investigate and draft. Stops at the approval pause. Re-running an already paused or finished
        incident does not redo the work - it just returns the saved state (pass a new thread_id to
        triage the same incident again, e.g. after a rejection)."""
        thread = thread_id or thread_for(job_name, run_date)
        state = self.graph.get_state(self._config(thread))
        if state and state.values and (state.next or state.values.get("outcome")):
            return thread, state.values
        return thread, self.graph.invoke({"thread_id": thread, "job_name": job_name, "run_date": run_date},
                                         self._config(thread))

    def pending(self, thread_id: str) -> dict | None:
        """The approval payload if this thread is waiting for a human, else None."""
        state = self.graph.get_state(self._config(thread_id))
        if state and state.next == ("approval",) and state.interrupts:
            return state.interrupts[0].value
        return None

    def resume(self, thread_id: str, decision: str, reviewer: str, edits: dict | None = None,
               comment: str = "") -> dict:
        if self.pending(thread_id) is None:
            raise ValueError(f"Thread {thread_id} is not waiting for approval.")
        return self.graph.invoke(Command(resume={"decision": decision, "reviewer": reviewer,
                                                 "edits": edits or {}, "comment": comment}), self._config(thread_id))

    def state(self, thread_id: str) -> dict:
        state = self.graph.get_state(self._config(thread_id))
        return state.values if state else {}


def format_ticket(ticket: dict) -> str:
    lines = [ticket["title"], "=" * min(len(ticket["title"]), 100)]
    order = [("Severity", "severity"), ("Why this severity", "severity_reason"), ("Job", "job_name"),
             ("Run ID", "run_id"), ("Run date", "run_date"), ("Attempt", "attempt"), ("Owner team", "owner_team"),
             ("Escalate to", "escalate_to"), ("Note", "escalation_note"), ("Symptom", "symptom"), ("Suspected root cause", "suspected_root_cause"),
             ("Gold status", "gold_status"), ("Business impact", "business_impact"), ("Rerun", "rerun_kind"),
             ("Immediate fix", "immediate_fix"),
             ("Permanent fix", "permanent_fix"), ("Backfill needed", "backfill_needed"),
             ("Backfill dates", "backfill_dates"), ("Related incidents", "related_incidents"),
             ("Runbooks", "runbooks"), ("Log file", "log_file"), ("Confidence", "confidence")]
    for label, key in order:
        value = ticket.get(key)
        if value in (None, "", []):
            continue
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        lines.append(f"{label + ':':<22}{value}")
    if ticket.get("evidence"):
        lines.append("Evidence (verified against the log):")
        lines += [f"  > {e[:180]}" for e in ticket["evidence"]]
    return "\n".join(lines)
