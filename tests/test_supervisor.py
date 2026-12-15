"""Supervisor graph tests with fake LLM/agents and in-memory checkpoints (no DB, no API key).

Run:  uv run pytest -q
"""
import json
from types import SimpleNamespace

import pytest

from datapilot.agents.supervisor import DataPilot, Deps, parse_plan
from datapilot.llm import Usage
from datapilot.tools.ops import read_job_log

ROUTER_PREFIX = "You are the planner"


class FakeLLM:
    """Router calls get the next scripted plan; synthesizer calls get a fixed text."""

    def __init__(self, plans):
        self.plans, self.router_inputs, self.synth_inputs = list(plans), [], []

    def __call__(self, messages, model=None):
        if messages[0]["content"].startswith(ROUTER_PREFIX):
            self.router_inputs.append(messages[1]["content"])
            return json.dumps(self.plans.pop(0)), Usage(cost_usd=0.001)
        self.synth_inputs.append(messages[1]["content"])
        return "SYNTHESIZED", Usage(cost_usd=0.002)


class FakeKnowledge:
    def __init__(self):
        self.questions, self.contexts = [], []

    def answer(self, q, context=""):
        self.questions.append(q)
        self.contexts.append(context)
        doc = SimpleNamespace(doc_id="02-schema-drift.md")
        return SimpleNamespace(answer="Backfill the date [1].", cited=[doc], retrieved=[doc],
                               usage=Usage(cost_usd=0.0005))


class FakeSql:
    def answer(self, q):
        return SimpleNamespace(status="answered", answer=f"SQL says: {q}", sql="SELECT 1", result=None,
                               usage=Usage(cost_usd=0.0003))


RUNS = [{"run_date": "2026-11-18", "job_name": "ingest_orders_marketplace", "status": "FAILED",
         "error_class": "AnalysisException", "error_message": "order_ts cannot be resolved"}]


def make(plans, runs=None):
    llm, knowledge = FakeLLM(plans), FakeKnowledge()
    runs = RUNS if runs is None else runs
    deps = Deps(llm=llm, model="fake", sql_agent=FakeSql(), knowledge_agent=knowledge,
                get_runs=lambda *a: [r for r in runs if not a[3] or r["status"] == "FAILED"], format_runs=lambda rows: "runs table",
                context=lambda: "Latest data date: 2026-12-13.")
    from langgraph.checkpoint.memory import InMemorySaver
    return DataPilot(InMemorySaver(), deps=deps), llm, knowledge


def plan(*steps, q="q", direct=None):
    return {"standalone_question": q, "steps": [{"agent": a, "task": t} for a, t in steps], "direct_answer": direct}


def test_multi_agent_plan_runs_in_order_and_hands_off_context():
    pilot, llm, knowledge = make([plan(("sql", "revenue 18 Nov"), ("ops", "runs 18 Nov"), ("knowledge", "what to do"))])
    state = pilot.ask("Why was Marketplace revenue zero on 18 Nov?", "t1")
    assert [r["agent"] for r in state["results"]] == ["sql", "ops", "knowledge"]
    assert "order_ts cannot be resolved" in knowledge.questions[0]          # ops -> knowledge handoff
    assert state["final_answer"] == "SYNTHESIZED"
    assert "02-schema-drift.md" in llm.synth_inputs[0]
    assert state["cost_usd"] == pytest.approx(0.001 + 0.0003 + 0.0005 + 0.002)


def test_single_agent_answer_skips_synthesis_call():
    pilot, llm, _ = make([plan(("knowledge", "gold SLA"))])
    state = pilot.ask("What is the gold SLA?", "t2")
    assert state["final_answer"].startswith("Backfill the date [02-schema-drift.md].") and not llm.synth_inputs


def test_direct_answer_for_small_talk():
    pilot, _llm, _ = make([plan(direct="Happy to help!")])
    state = pilot.ask("thanks!", "t3")
    assert state["final_answer"] == "Happy to help!" and state["results"] == []


def test_memory_is_per_thread_and_survives_turns():
    pilot, llm, _ = make([plan(("sql", "revenue 2026")), plan(("sql", "revenue 2026 East")), plan(("sql", "x"))])
    pilot.ask("Revenue in 2026?", "alpha")
    pilot.ask("And for East?", "alpha")
    pilot.ask("Something else", "beta")
    assert "Revenue in 2026?" in llm.router_inputs[1]       # alpha's 2nd turn sees its 1st turn
    assert "Revenue in 2026?" not in llm.router_inputs[2]   # beta sees nothing from alpha
    assert len(pilot.history("alpha")) == 4 and len(pilot.history("beta")) == 2


def test_bad_router_json_falls_back_to_knowledge():
    p = parse_plan("sorry, not json", "What is the SLA?")
    assert [s.agent for s in p.steps] == ["knowledge"] and p.steps[0].task == "What is the SLA?"


def test_router_rejects_unknown_agents():
    p = parse_plan('{"standalone_question": "q", "steps": [{"agent": "shell", "task": "rm -rf /"}]}', "q")
    assert [s.agent for s in p.steps] == ["knowledge"]


@pytest.mark.parametrize("name", ["../../.env", "..\\..\\.env", "/etc/passwd", "notes.txt"])
def test_read_job_log_blocks_path_traversal(name):
    with pytest.raises((ValueError, FileNotFoundError)):
        read_job_log(name)


def test_file_citations_replace_numbers_with_runbook_names():
    from datapilot.agents.knowledge import file_citations
    from datapilot.rag.retriever import RetrievedChunk
    chunks = [RetrievedChunk("a", "02-schema-drift.md", "s", "c"), RetrievedChunk("b", "01-sla.md", "s", "c")]
    text = file_citations("Fix mapping [1][1]. It is P1 [2]. Unknown [7].", chunks)
    assert text == "Fix mapping [02-schema-drift.md]. It is P1 [01-sla.md]. Unknown ."


def test_ops_sees_successful_rerun_even_when_planner_asks_only_failed():
    runs = [dict(RUNS[0], run_date="2026-11-25", job_name="gold_fact_sales", error_class="SparkException",
                 error_message="ExecutorLostFailure"),
            {"run_date": "2026-11-25", "job_name": "gold_fact_sales", "status": "SUCCEEDED",
             "error_class": None, "error_message": None}]
    step = {"agent": "ops", "task": "failures on 25 Nov", "date_from": "2026-11-25", "date_to": "2026-11-25",
            "only_failed": True}
    pilot, _, _ = make([{"standalone_question": "q", "steps": [step], "direct_answer": None}], runs=runs)
    state = pilot.ask("Did gold_fact_sales fail on 25 Nov?", "t-rerun")
    assert "later rerun SUCCEEDED" in state["results"][0]["answer"]


def test_knowledge_gets_established_facts_from_earlier_turns():
    pilot, _, knowledge = make([plan(("sql", "revenue 18 Nov")),
                                plan(("knowledge", "who owns it and severity"), q="Who owns the 18 Nov issue?")])
    pilot.ask("Why was Marketplace revenue zero on 18 Nov?", "t-facts")
    pilot.ask("Who owns that, and what severity is it?", "t-facts")
    context = knowledge.contexts[-1]
    assert "Earlier finding: SQL says: revenue 18 Nov" in context
    assert "Question being answered: Who owns the 18 Nov issue?" in context
    # the search uses the task + the user's full question, but NOT the long conversation facts
    assert knowledge.questions[-1] == "who owns it and severity\nUser's question: Who owns the 18 Nov issue?"


def test_triage_step_returns_draft_and_never_files():
    class FakeTriage:
        def __init__(self):
            self.started = []

        def start(self, job, run_date):
            self.started.append((job, run_date))
            return "triage-x", {"cost_usd": 0.004, "guidance": {"sources": ["03-spark-out-of-memory.md"]}}

        def pending(self, thread):
            return {"ticket": {"title": "[P1] gold_fact_sales failed for 2026-12-13: OOM", "severity": "P1"}}

        def state(self, thread):
            return {}

    step = {"agent": "triage", "task": "draft a ticket", "job_name": "gold_fact_sales", "date_from": "2026-12-13"}
    pilot, llm, _ = make([{"standalone_question": "q", "steps": [step], "direct_answer": None}])
    fake = FakeTriage()
    pilot.graph = __import__("datapilot.agents.supervisor", fromlist=["build_graph"]).build_graph(
        Deps(llm=llm, model="fake", triage=fake, context=lambda: "")).compile(
        checkpointer=__import__("langgraph.checkpoint.memory", fromlist=["InMemorySaver"]).InMemorySaver())
    state = pilot.ask("Raise a ticket for the 13 Dec gold failure", "t-triage")
    assert fake.started == [("gold_fact_sales", "2026-12-13")]
    assert "DRAFT" in state["final_answer"] and "--resume triage-x" in state["final_answer"]
    assert state["cost_usd"] > 0.004


def test_already_triaged_incident_is_reported_as_past_not_new():
    class DoneTriage:
        def state(self, thread):
            return {"outcome": {"message": "Ticket DATAOPS-1001 filed (P1), approved by Bibhas Deb."}}

        def start(self, job, run_date):
            return "triage-x", self.state("triage-x")

        def pending(self, thread):
            return None

    step = {"agent": "triage", "task": "ticket", "job_name": "gold_fact_sales", "date_from": "2026-12-13"}
    llm = FakeLLM([{"standalone_question": "q", "steps": [step], "direct_answer": None}])
    from langgraph.checkpoint.memory import InMemorySaver

    from datapilot.agents.supervisor import build_graph
    graph = build_graph(Deps(llm=llm, model="fake", triage=DoneTriage(), context=lambda: "")).compile(
        checkpointer=InMemorySaver())
    state = graph.invoke({"question": "Raise a ticket", "cost_usd": 0.0}, {"configurable": {"thread_id": "t"}})
    assert state["final_answer"].startswith("This incident was already triaged earlier; nothing new was done now.")
