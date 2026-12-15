"""Supervisor: a LangGraph state machine that plans, calls specialist agents, and combines results.

            ┌──────────────► sql_agent ───────┐
 question ─► router ──next──► ops_agent ───────┼──next──► ... ──► synthesize ─► finish ─► END
            │                 knowledge_agent ─┘
            └─ small talk ─────────────────────────────────────────────────────► finish
 "next" = the dispatcher: take the first pending step from the plan, or go to synthesize.

Concepts:
  * Router / planner: one LLM call turns the question (plus chat history) into a plan of steps.
  * Query rewriting: follow-ups like "and for East?" become standalone questions using memory.
  * Handoff with context: ops findings are passed into the knowledge step, so the runbook search
    looks for the actual error that happened, not just the user's words.
  * Synthesis: one more LLM call merges the evidence, but only when 2+ agents ran (saves cost).
  * State + checkpointer: everything in DataPilotState is saved per thread_id after each node.
"""
from __future__ import annotations

import json
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, ValidationError

from datapilot.config import settings
from datapilot.llm import chat

MAX_STEPS = 4
HISTORY_TURNS = 6  # last N messages the router sees


# ----------------------------------------------------------------------------- state
class Step(TypedDict, total=False):
    agent: str
    task: str
    date_from: str | None
    date_to: str | None
    job_name: str | None
    only_failed: bool


class AgentResult(TypedDict, total=False):
    agent: str
    task: str
    status: str
    answer: str
    evidence: str        # data the synthesizer may quote: result table, run list
    sources: list[str]
    sql: str
    cost_usd: float


class DataPilotState(TypedDict, total=False):
    history: Annotated[list[dict], operator.add]   # persists across turns (appended)
    question: str
    standalone_question: str
    plan: list[Step]
    pending: list[Step]
    results: list[AgentResult]
    final_answer: str
    cost_usd: float


# ----------------------------------------------------------------------------- router
class PlanStep(BaseModel):
    agent: Literal["sql", "knowledge", "ops", "triage"]
    task: str
    date_from: str | None = None
    date_to: str | None = None
    job_name: str | None = None
    only_failed: bool = False


class RoutePlan(BaseModel):
    standalone_question: str
    steps: list[PlanStep] = []
    direct_answer: str | None = None


ROUTER_SYSTEM = """You are the planner of DataPilot, a multi-agent assistant for the ShopNova data platform team.
Turn the user's latest message into a plan of steps for these specialist agents:

- "sql": business numbers from the gold warehouse (revenue, orders, customers, products, channels,
  regions, trends, comparisons). The task is a precise analytics question in plain English.
- "ops": Glue pipeline run history (which jobs ran, failed or were retried on which business dates,
  error classes, log file names). Give date_from/date_to as YYYY-MM-DD; optional job_name; only_failed.
  Job names: ingest_customers, ingest_products, ingest_orders_web, ingest_orders_app,
  ingest_orders_marketplace, silver_customers, silver_orders, gold_fact_sales.
- "knowledge": the team's runbooks: platform design, SLAs, severity, how to fix failures,
  metric definitions, escalation and ticket rules. The task is a question for the runbooks.
- "triage": investigate ONE specific failed job run in depth (reads its log, finds the root cause, checks if the
  failure keeps recurring) and DRAFTS an incident ticket for a human to approve. Requires job_name and
  date_from = the failed run's business date. It never files anything itself.

Rules:
1. First rewrite the latest message as a standalone question, resolving references to the conversation
   history ("it", "that day", "and for East?"). KEEP the facts already established in the conversation
   that matter for the answer: dates, job names, error, affected channel/table, business impact
   (e.g. "gold revenue for Marketplace is missing for 2026-11-18").
2. Every task must be self-contained and carry those facts too: agents do not see the conversation.
3. Use the fewest steps that fully answer it (max 4). Order matters: steps run in sequence.
4. Questions about WHY a number dropped, is missing or looks wrong for a date D: "sql" to measure it for a few
   days before and after D (for comparison), "ops" to check pipeline runs around D, then "knowledge" for
   what the runbooks say to do.
5. "Is it fixed / resolved?" questions about an incident on date D: "ops" with date_from = D (so reruns and
   backfills OF THAT DATE are visible) and date_to = the latest data date, plus "sql" re-checking the affected
   metric on D. Later dates running fine does NOT mean date D was repaired.
6. "What failed / did the pipeline run" questions: "ops" (add "knowledge" if they ask what to do or who owns it).
   Ownership or severity questions: the knowledge task must state the business impact, e.g. "ingest_orders_
   marketplace failed on 2026-11-18, gold revenue for the Marketplace channel is missing for that date: which
   team owns this job and what severity applies?"
7. Greetings, thanks, compliments or questions outside data/platform topics: NO steps; put a short reply in
   direct_answer. Example: "Hi, thanks for the help!" -> direct_answer "You're welcome!".
8. Relative dates are relative to the latest data date given below.
9. Asked to investigate / triage / diagnose a specific failed job run, or to raise / draft / create a ticket for it:
   use ONE "triage" step (it already covers logs, root cause, runbook and recurrence). If the job or date is
   unknown, first use "ops" to find failures instead.

Return ONLY a JSON object:
{"standalone_question": "...", "steps": [{"agent": "sql|ops|knowledge", "task": "...",
  "date_from": null, "date_to": null, "job_name": null, "only_failed": false}], "direct_answer": null}"""

SYNTH_SYSTEM = """You are DataPilot, writing the final answer for the ShopNova data platform team.
You receive results from specialist agents. Combine them into one answer.

Rules:
- Start with a 1-2 sentence direct answer to the question.
- Then "Evidence": the key numbers and pipeline facts, each from the agent results. Never invent numbers.
- Then "What to do" when runbook guidance was retrieved: concrete steps, citing runbook file names
  in brackets, e.g. [02-schema-drift.md].
- Connect the evidence: if a data gap lines up with a failed pipeline run, say so explicitly.
- A failed run for a date with NO successful rerun means that date's data is still missing, even if later
  dates run fine. Then say: the forward fix is in place, but the backfill for that date is still outstanding.
  Never call an incident fixed unless the failed date itself has a successful rerun.
- If an agent could not answer part of the question (e.g. "I don't know based on the runbooks"), say that part
  could not be determined from the runbooks. NEVER fill the gap yourself: no invented owners, teams,
  severities, statuses or escalation paths. Only state facts that appear in the agent results.
- If results conflict or something could not be checked, say so.
- Money values appear pre-formatted in brackets, e.g. "(₹2.06 lakh)": copy them exactly, never convert units
  yourself. Be concise; use short bullet lists."""


def parse_plan(text: str, question: str) -> RoutePlan:
    """Parse the router's JSON; fall back to a knowledge lookup if it is malformed."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    try:
        plan = RoutePlan.model_validate(json.loads(match.group(0))) if match else None
    except (json.JSONDecodeError, ValidationError):
        plan = None
    if plan is None:
        return RoutePlan(standalone_question=question, steps=[PlanStep(agent="knowledge", task=question)])
    plan.steps = plan.steps[:MAX_STEPS]
    if not plan.steps and not plan.direct_answer:
        plan.steps = [PlanStep(agent="knowledge", task=plan.standalone_question)]
    return plan


# ----------------------------------------------------------------------------- dependencies
@dataclass
class Deps:
    """Everything the graph calls out to. Injected, so tests can replace each piece."""
    llm: Callable = chat
    model: str | None = None
    sql_agent: object = None          # SqlAnalystAgent
    knowledge_agent: object = None    # KnowledgeAgent
    get_runs: Callable = None         # tools.ops.get_pipeline_runs
    format_runs: Callable = None
    context: Callable[[], str] = lambda: ""
    triage: object = None             # OpsTriage (drafts only; approval happens in scripts/triage.py)


def default_deps(model: str | None = None) -> Deps:
    from datapilot.agents.knowledge import KnowledgeAgent
    from datapilot.agents.sql_analyst import SqlAnalystAgent
    from datapilot.tools.ops import format_runs, get_pipeline_runs, latest_run_date

    def context() -> str:
        return f"Latest data date: {latest_run_date()}."

    return Deps(llm=chat, model=model or settings.llm_fast_model,
                sql_agent=SqlAnalystAgent(model=model), knowledge_agent=KnowledgeAgent(model=model),
                get_runs=get_pipeline_runs, format_runs=format_runs, context=context)


# ----------------------------------------------------------------------------- graph
def build_graph(deps: Deps) -> StateGraph:

    def router(state: DataPilotState) -> dict:
        history = state.get("history", [])[-HISTORY_TURNS:]
        convo = "\n".join(f"{m['role']}: {m['content'][:500]}" for m in history) or "(no earlier messages)"
        messages = [{"role": "system", "content": f"{ROUTER_SYSTEM}\n\n{deps.context()}"},
                    {"role": "user", "content": f"Conversation so far:\n{convo}\n\nLatest message: {state['question']}"}]
        text, usage = deps.llm(messages, model=deps.model)
        plan = parse_plan(text, state["question"])
        steps = [s.model_dump() for s in plan.steps]
        return {"standalone_question": plan.standalone_question, "plan": steps, "pending": steps,
                "results": [], "final_answer": (plan.direct_answer or "") if not steps else "",
                "cost_usd": state.get("cost_usd", 0.0) + usage.cost_usd}

    def next_node(state: DataPilotState) -> str:
        pending = state.get("pending") or []
        if pending:
            return f"{pending[0]['agent']}_agent"
        return "finish" if state.get("final_answer") else "synthesize"

    def _record(state: DataPilotState, result: AgentResult) -> dict:
        return {"pending": state["pending"][1:], "results": state.get("results", []) + [result],
                "cost_usd": state.get("cost_usd", 0.0) + result.get("cost_usd", 0.0)}

    def sql_agent(state: DataPilotState) -> dict:
        step = state["pending"][0]
        from datapilot.sql.executor import to_markdown
        r = deps.sql_agent.answer(step["task"])
        evidence = to_markdown(r.result, limit=40) if r.result is not None else ""
        return _record(state, AgentResult(agent="sql", task=step["task"], status=r.status, answer=r.answer,
                                          evidence=evidence, sql=r.sql, sources=[], cost_usd=r.usage.cost_usd))

    def ops_agent(state: DataPilotState) -> dict:
        step = state["pending"][0]
        # Always fetch ALL runs (ignore only_failed): a successful rerun is only visible among all runs.
        # With only_failed=True every failure would wrongly look "not rerun".
        all_rows = deps.get_runs(step.get("date_from"), step.get("date_to"), step.get("job_name"), False)
        failed = [r for r in all_rows if r["status"] == "FAILED"]
        summary = (f"{len(failed)} failed run(s) out of {len(all_rows)} between "
                   f"{all_rows[0]['run_date']} and {all_rows[-1]['run_date']}." if all_rows else "No runs found.")
        for f in failed:
            rerun_ok = any(r["job_name"] == f["job_name"] and r["run_date"] == f["run_date"]
                           and r["status"] == "SUCCEEDED" for r in all_rows)
            summary += (f"\n- {f['run_date']} {f['job_name']}: {f['error_class']} - {f['error_message']} "
                        f"({'later rerun SUCCEEDED' if rerun_ok else 'NO successful rerun for this date'})")
        # Evidence for the synthesizer: only failed runs and their reruns (successful runs are noise)
        failed_keys = {(f["job_name"], f["run_date"]) for f in failed}
        relevant = [r for r in all_rows if (r["job_name"], r["run_date"]) in failed_keys]
        evidence = deps.format_runs(relevant) if relevant else f"All {len(all_rows)} runs succeeded."
        return _record(state, AgentResult(agent="ops", task=step["task"], status="answered", answer=summary,
                                          evidence=evidence, sources=["ops.pipeline_runs"],
                                          cost_usd=0.0))

    def knowledge_agent(state: DataPilotState) -> dict:
        step = state["pending"][0]
        question = step["task"]
        # The planner's task can silently drop part of what the user asked (e.g. "who owns it").
        # Searching with the user's full standalone question as well guarantees every part is looked up.
        standalone = state.get("standalone_question", "")
        if standalone and standalone.lower() not in question.lower():
            question += f"\nUser's question: {standalone}"
        # Handoff 1 (search): failures found by ops THIS turn, so retrieval looks for the actual error.
        ops_findings = [r["answer"] for r in state.get("results", []) if r["agent"] == "ops" and "\n- " in r["answer"]]
        if ops_findings:
            question += "\n\nContext from pipeline history:\n" + "\n".join(ops_findings)
        # Handoff 2 (reasoning only, not search): facts established earlier in the conversation, so the
        # agent can apply rules such as severity. Done in code, not left to the planner's memory.
        facts = [f"Question being answered: {state.get('standalone_question', step['task'])}"]
        earlier = [m["content"] for m in state.get("history", []) if m["role"] == "assistant"][-2:]
        facts += [f"Earlier finding: {text[:700]}" for text in earlier]
        facts += [f"{r['agent']} result this turn: {r['answer'][:700]}" for r in state.get("results", [])
                  if r["agent"] == "sql"]
        r = deps.knowledge_agent.answer(question, context="\n".join(facts))
        from datapilot.agents.knowledge import file_citations
        return _record(state, AgentResult(agent="knowledge", task=step["task"],
                                          status="no_answer" if r.answer.startswith("I don't know") else "answered",
                                          answer=file_citations(r.answer, r.retrieved), evidence="",
                                          sources=sorted({c.doc_id for c in r.cited}),
                                          cost_usd=r.usage.cost_usd))

    def triage_agent(state: DataPilotState) -> dict:
        step = state["pending"][0]
        job, run_date = step.get("job_name"), step.get("date_from")
        if not (job and run_date and deps.triage):
            return _record(state, AgentResult(agent="triage", task=step["task"], status="failed", sources=[],
                                              answer="Triage needs a specific job name and failed date.",
                                              evidence="", cost_usd=0.0))
        from datapilot.agents.ops_triage import format_ticket, thread_for
        previous = getattr(deps.triage, "state", lambda t: {})(thread_for(job, run_date)) or {}
        already_done = bool(previous.get("outcome"))
        thread, tstate = deps.triage.start(job, run_date)
        payload = deps.triage.pending(thread)
        if payload:
            answer = (f"{format_ticket(payload['ticket'])}\n\nThis is a DRAFT. It has NOT been filed. "
                      f"A human must review and approve it:\n  uv run python scripts/triage.py --resume {thread}")
        else:
            message = tstate.get("outcome", {}).get("message", "Triage finished.")
            # Make it clear that nothing happened now: this chat can only draft, never file.
            answer = (f"This incident was already triaged earlier; nothing new was done now. Result: {message}"
                      if already_done else message)
        return _record(state, AgentResult(agent="triage", task=step["task"], status="answered", answer=answer,
                                          evidence="", sources=tstate.get("guidance", {}).get("sources", []),
                                          cost_usd=tstate.get("cost_usd", 0.0)))

    def synthesize(state: DataPilotState) -> dict:
        results = state.get("results", [])
        if len(results) == 1 and results[0]["agent"] in ("sql", "knowledge", "triage"):  # nothing to merge
            only = results[0]
            sources = f"\n\nSources: {', '.join(only['sources'])}" if only.get("sources") else ""
            return {"final_answer": only["answer"] + sources}
        blocks = []
        for i, r in enumerate(results, start=1):
            block = f"### Result {i}: {r['agent']} agent\nTask: {r['task']}\nAnswer:\n{r['answer']}"
            if r.get("evidence"):
                block += f"\nData:\n{r['evidence']}"
            if r.get("sources"):
                block += f"\nSources: {', '.join(r['sources'])}"
            blocks.append(block)
        messages = [{"role": "system", "content": SYNTH_SYSTEM},
                    {"role": "user", "content": f"Question: {state['standalone_question']}\n\n" + "\n\n".join(blocks)}]
        text, usage = deps.llm(messages, model=deps.model)
        return {"final_answer": text, "cost_usd": state.get("cost_usd", 0.0) + usage.cost_usd}

    def finish(state: DataPilotState) -> dict:
        return {"history": [{"role": "user", "content": state["question"]},
                            {"role": "assistant", "content": state["final_answer"]}]}

    graph = StateGraph(DataPilotState)
    for name, fn in [("router", router), ("sql_agent", sql_agent), ("ops_agent", ops_agent),
                     ("knowledge_agent", knowledge_agent), ("triage_agent", triage_agent),
                     ("synthesize", synthesize), ("finish", finish)]:
        graph.add_node(name, fn)
    graph.add_edge(START, "router")
    targets = ["sql_agent", "ops_agent", "knowledge_agent", "triage_agent", "synthesize", "finish"]
    for source in ("router", "sql_agent", "ops_agent", "knowledge_agent", "triage_agent"):
        graph.add_conditional_edges(source, next_node, targets)
    graph.add_edge("synthesize", "finish")
    graph.add_edge("finish", END)
    return graph


class DataPilot:
    """Compiled supervisor + checkpointer. One instance can serve many conversation threads."""

    def __init__(self, checkpointer, deps: Deps | None = None, model: str | None = None):
        if deps is None:
            from datapilot.agents.ops_triage import OpsTriage
            deps = default_deps(model)
            deps.triage = OpsTriage(checkpointer, model=model)  # same Postgres memory -> resumable from CLI
        self.graph = build_graph(deps).compile(checkpointer=checkpointer)

    def ask(self, question: str, thread_id: str = "default") -> DataPilotState:
        config = {"configurable": {"thread_id": thread_id}}
        return self.graph.invoke({"question": question, "cost_usd": 0.0}, config)

    def history(self, thread_id: str) -> list[dict]:
        state = self.graph.get_state({"configurable": {"thread_id": thread_id}})
        return state.values.get("history", []) if state else []
