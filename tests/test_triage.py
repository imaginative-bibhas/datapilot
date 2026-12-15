"""Ops Triage tests: human-in-the-loop guarantees, verification of LLM claims, idempotent filing.
Fake LLM/tools + in-memory checkpoints: no database or API key needed.

Run:  uv run pytest -q
"""
import json
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from datapilot.agents.ops_triage import OpsTriage, TriageDeps, apply_review_edits, verify_evidence
from datapilot.llm import Usage

LOG = """2026-12-14 04:31:11,000 INFO  [main] spark.sql.adaptive: AQE enabled: spark.sql.adaptive.enabled=false
2026-12-14 04:38:35,000 ERROR [main] scheduler.TaskSetManager: Lost task 187.0 in stage 14.0: ExecutorLostFailure
2026-12-14 04:40:00,000 INFO  [main] glue.ProcessLauncher: JobRun state: FAILED"""

FAILED = {"run_id": "jr_1", "job_name": "gold_fact_sales", "layer": "gold", "run_date": "2026-12-13",
          "attempt": 1, "status": "FAILED", "num_workers": 5, "worker_type": "G.1X",
          "error_class": "SparkException", "error_message": "ExecutorLostFailure", "log_file": "x.log"}


class FakeLLM:
    def __init__(self, severity="P1"):
        self.severity = severity

    def __call__(self, messages, model=None):
        if "Find the root cause" in messages[0]["content"]:
            return json.dumps({"category": "out_of_memory", "root_cause": "Skewed join, AQE disabled.",
                               "confidence": "high", "evidence": [
                                   "ExecutorLostFailure",                                   # real (substring)
                                   "spark.sql.adaptive: AQE enabled: spark.sql.adaptive.enabled=false",
                                   "Container exploded because the moon was full"]}), Usage(cost_usd=0.001)
        return json.dumps({"short_cause": "executor OOM, recurring", "severity": self.severity,
                           "severity_reason": "Gold not ready", "business_impact": "gold stale",
                           "immediate_fix": "Rerun on G.2X x 10", "permanent_fix": "Enable AQE; overdue",
                           "symptom": "SparkException", "suspected_root_cause": "skew",
                           "job_name": "LLM_MUST_NOT_OVERRIDE", "escalate_to": None}), Usage(cost_usd=0.002)


class Recorder:
    def __init__(self):
        self.filed, self.actions, self.tickets = [], [], {}

    def file_ticket(self, ticket, dedup_key, approved_by, drafted_by, thread_id):
        self.filed.append((ticket, approved_by))
        created = dedup_key not in self.tickets
        self.tickets.setdefault(dedup_key, f"DATAOPS-{1001 + len(self.tickets)}")
        return {"ticket_key": self.tickets[dedup_key], "created": created}

    def log_action(self, thread_id, action, actor, payload):
        self.actions.append((action, actor))


def make(attempts=None, severity="P1"):
    rec = Recorder()
    knowledge = SimpleNamespace(answer=lambda q, context="": SimpleNamespace(
        answer="Rerun on G.2X [1]; enable AQE [1].", retrieved=[SimpleNamespace(doc_id="03-spark-out-of-memory.md")],
        cited=[SimpleNamespace(doc_id="03-spark-out-of-memory.md")], usage=Usage(cost_usd=0.0005)))
    deps = TriageDeps(
        llm=FakeLLM(severity), model="fake", knowledge_agent=knowledge,
        run_attempts=lambda job, d: attempts if attempts is not None else [FAILED],
        recurrence=lambda job, err, d: [{"run_date": "2026-11-25", "rerun_succeeded": True},
                                        {"run_date": "2026-12-13", "rerun_succeeded": False}],
        gold_built=lambda d: False, existing_ticket=lambda k: None, read_log=lambda f: LOG,
        job_owners=lambda: {"gold_fact_sales": "Analytics Engineering"},
        severity_rules=lambda: "P1 ...", ticket_template=lambda: "Title ...",
        file_ticket=rec.file_ticket, log_action=rec.log_action)
    return OpsTriage(InMemorySaver(), deps=deps), rec


def test_draft_pauses_for_approval_and_writes_nothing():
    triage, rec = make()
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    payload = triage.pending(thread)
    assert payload is not None and rec.filed == [] and rec.actions == []
    t = payload["ticket"]
    assert t["title"].startswith("[P1] gold_fact_sales failed for 2026-12-13")
    assert t["job_name"] == "gold_fact_sales"                # fact fields come from code, not the LLM
    assert t["owner_team"] == "Analytics Engineering"
    assert t["backfill_needed"] is True and t["backfill_dates"] == ["2026-12-13"]
    assert t["related_incidents"] == ["2026-11-25 (rerun ok)"]
    assert t["runbooks"] == ["03-spark-out-of-memory.md"]


def test_invented_log_evidence_is_removed():
    triage, _ = make()
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    payload = triage.pending(thread)
    assert payload["evidence_rejected"] == 1
    assert not any("moon" in e for e in payload["ticket"]["evidence"])


def test_approve_files_exactly_once_and_restart_does_not_redo():
    triage, rec = make()
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    final = triage.resume(thread, "approve", "bibhas", comment="looks right")
    assert final["outcome"]["status"] == "filed" and final["outcome"]["ticket_key"] == "DATAOPS-1001"
    assert len(rec.filed) == 1 and rec.filed[0][1] == "bibhas"
    with pytest.raises(ValueError):                          # not paused any more
        triage.resume(thread, "approve", "bibhas")
    _, state = triage.start("gold_fact_sales", "2026-12-13")  # same incident again -> saved result, no rework
    assert state["outcome"]["status"] == "filed" and len(rec.filed) == 1


def test_reject_files_nothing_and_is_audited():
    triage, rec = make()
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    final = triage.resume(thread, "reject", "bibhas", comment="duplicate of existing")
    assert final["outcome"]["status"] == "rejected" and rec.filed == []
    assert rec.actions == [("ticket_rejected", "bibhas")]


def test_unknown_decision_is_treated_as_reject():
    triage, rec = make()
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    assert triage.resume(thread, "yes please", "x")["outcome"]["status"] == "rejected" and rec.filed == []


def test_reviewer_edits_apply_only_to_allowed_fields():
    triage, rec = make()
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    final = triage.resume(thread, "approve", "bibhas",
                          edits={"severity": "P2", "owner_team": "Nobody", "run_id": "hacked"})
    ticket = rec.filed[0][0]
    assert ticket["severity"] == "P2" and ticket["title"].startswith("[P2]")
    assert ticket["owner_team"] == "Analytics Engineering" and ticket["run_id"] == "jr_1"
    assert sorted(final["review"]["ignored_edits"]) == ["owner_team", "run_id"]


def test_invalid_llm_severity_is_flagged_and_policy_floor_still_applies():
    triage, _ = make(severity="CRITICAL")           # gold not built -> floor P1 beats the P2 default
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    t = triage.pending(thread)["ticket"]
    assert t["severity"] == "P1" and "please review" in t["severity_reason"] and "policy floor" in t["severity_reason"]


def test_llm_cannot_go_below_policy_floor():
    triage, _ = make(severity="P3")                  # LLM under-rates a gold outage
    thread, _ = triage.start("gold_fact_sales", "2026-12-13")
    t = triage.pending(thread)["ticket"]
    assert t["severity"] == "P1" and t["title"].startswith("[P1]")
    assert t["severity_reason"].startswith("Raised from P3 to P1 by policy floor")
    assert t["gold_status"] == "not_built"


def _run(job, attempt, status, start, end):
    return {"job_name": job, "attempt": attempt, "status": status,
            "started_at": f"2026-12-10T{start}:00+05:30", "ended_at": f"2026-12-10T{end}:00+05:30"}


GOLD_OK = [_run("gold_fact_sales", 1, "SUCCEEDED", "04:30", "04:45")]


@pytest.mark.parametrize("job, attempts, gold, status, floor", [
    # upstream fixed BEFORE gold ran -> complete, no floor
    ("silver_orders", [_run("silver_orders", 1, "FAILED", "03:20", "03:24"),
                       _run("silver_orders", 2, "SUCCEEDED", "03:34", "03:50")], GOLD_OK, "complete_delayed", None),
    # revenue job fixed AFTER gold ran -> gold published without it -> P1
    ("ingest_orders_web", [_run("ingest_orders_web", 1, "FAILED", "02:10", "02:12"),
                           _run("ingest_orders_web", 2, "SUCCEEDED", "09:15", "09:23")], GOLD_OK, "incomplete_revenue", "P1"),
    # revenue job never fixed -> P1
    ("ingest_orders_marketplace", [_run("ingest_orders_marketplace", 1, "FAILED", "02:15", "02:16")], GOLD_OK,
     "incomplete_revenue", "P1"),
    # dimension job fixed after gold -> stale dimension, no floor
    ("ingest_products", [_run("ingest_products", 1, "FAILED", "02:05", "02:06"),
                         _run("ingest_products", 2, "SUCCEEDED", "08:30", "08:36")], GOLD_OK, "stale_dimension", None),
    # gold itself rerun after 06:00 -> late -> P1
    ("gold_fact_sales", [_run("gold_fact_sales", 1, "FAILED", "04:30", "04:41"),
                         _run("gold_fact_sales", 2, "SUCCEEDED", "09:40", "09:51")], None, "late_after_sla", "P1"),
])
def test_gold_impact_is_decided_by_the_timeline(job, attempts, gold, status, floor):
    from datapilot.agents.ops_triage import assess_gold_impact, severity_floor
    # business date 2026-12-09 -> runs happen on the morning of 2026-12-10, SLA 2026-12-10 06:00 IST
    impact = assess_gold_impact(job, "2026-12-09", attempts, gold if gold is not None else attempts)
    assert impact["status"] == status
    assert (severity_floor(impact["status"]) or (None,))[0] == floor


def test_retry_kind_distinguishes_automatic_from_manual():
    from datapilot.agents.ops_triage import retry_kind
    auto = [_run("x", 1, "FAILED", "03:20", "03:24"), _run("x", 2, "SUCCEEDED", "03:34", "03:50")]
    manual = [_run("x", 1, "FAILED", "02:10", "02:12"), _run("x", 2, "SUCCEEDED", "09:15", "09:23")]
    assert retry_kind(auto).startswith("automatic retry 10 min")
    assert retry_kind(manual).startswith("manual rerun 7.0 hours")
    assert retry_kind(auto[:1]) == "no successful rerun"


def test_no_failed_run_ends_without_llm_calls():
    ok = dict(FAILED, status="SUCCEEDED")
    triage, rec = make(attempts=[ok])
    thread, state = triage.start("gold_fact_sales", "2026-12-12")
    assert state["outcome"]["status"] == "no_failure" and triage.pending(thread) is None
    assert "diagnosis" not in state and rec.filed == []


def test_verify_and_edit_helpers():
    verified, rejected = verify_evidence(["JobRun state: FAILED", "made up"], LOG)
    assert verified == ["JobRun state: FAILED"] and rejected == 1
    _, ignored = apply_review_edits({"title": "[P1] x", "severity": "P1"}, {"severity": "P9"})
    assert ignored == ["severity"]


@pytest.mark.parametrize("suggested, team, has_note", [
    ("source team", None, True),                       # invented -> removed, with a visible note
    ("Vendor Management team", "Vendor Management", False),
    ("Data Platform Lead", "Data Platform Lead", False),
    (None, None, False), ("null", None, False),
])
def test_escalation_team_must_exist_in_runbooks(suggested, team, has_note):
    from datapilot.agents.ops_triage import validate_team
    teams = ["Analytics Engineering", "Cloud Platform", "Data Ingestion", "Data Platform", "Data Platform Lead",
             "Vendor Management"]
    got, note = validate_team(suggested, teams)
    assert got == team and bool(note) == has_note
