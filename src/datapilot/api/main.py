"""DataPilot REST API (FastAPI).

Run:   uv run uvicorn datapilot.api.main:app --port 8080
Docs:  http://localhost:8080/docs   (interactive Swagger UI: log in, then try every endpoint)

Endpoints
  POST /auth/login                  -> token
  GET  /health                      -> database check (no login)
  POST /chat                        -> supervisor answer (one request, one answer)
  POST /chat/stream                 -> same, streamed as Server-Sent Events: one event per agent step
  GET  /chat/threads, /chat/{id}/history
  GET  /incidents?open_only=true    -> failures (optionally only those without a successful rerun)
  POST /triage                      -> investigate + draft ticket (any logged-in user; nothing is filed)
  GET  /triage/pending, /triage/{thread_id}
  POST /triage/{thread_id}/decision -> approve/reject (APPROVERS only; reviewer = logged-in user)
  GET  /tickets

Security design
  * Every endpoint except /health and /auth/login needs a valid token.
  * Conversation threads are namespaced per user ("<username>:<thread>"), so nobody can read or continue
    someone else's conversation by guessing a thread id.
  * Approval identity comes from the token. The request body cannot say who approved.
  * Inputs are validated by Pydantic (job names from a fixed list, ISO dates, decision enum).
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from datapilot.agents.ops_triage import EDITABLE_FIELDS, format_ticket
from datapilot.api.auth import User, create_token, current_user, require_approver
from datapilot.api.services import Services, build_services
from datapilot.tools import incidents

JOBS = ["ingest_customers", "ingest_products", "ingest_orders_web", "ingest_orders_app",
        "ingest_orders_marketplace", "silver_customers", "silver_orders", "gold_fact_sales"]
THREAD_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not hasattr(app.state, "services"):          # tests inject their own services
        app.state.services = build_services()
    yield
    app.state.services.close()


app = FastAPI(title="DataPilot API", version="0.6.0", lifespan=lifespan,
              description="Multi-agent copilot for the ShopNova data platform.")


def services(request: Request) -> Services:
    return request.app.state.services


# Dependency aliases: FastAPI resolves these per request (login check, role check, shared services)
CurrentUser = Annotated[User, Depends(current_user)]
Approver = Annotated[User, Depends(require_approver)]
Svc = Annotated[Services, Depends(services)]


# ------------------------------------------------------------------ models
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    thread_id: str = "default"

    @field_validator("thread_id")
    @classmethod
    def _thread(cls, v: str) -> str:
        if not THREAD_ID.match(v):
            raise ValueError("thread_id: 1-64 letters, digits, '.', '_' or '-'")
        return v


class TriageIn(BaseModel):
    job_name: Literal[tuple(JOBS)]  # type: ignore[valid-type]
    run_date: date
    fresh: bool = False


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    comment: str = Field(default="", max_length=1000)
    edits: dict[str, str] = Field(default_factory=dict)

    @field_validator("edits")
    @classmethod
    def _edits(cls, v: dict) -> dict:
        unknown = set(v) - EDITABLE_FIELDS
        if unknown:
            raise ValueError(f"not editable: {sorted(unknown)}; editable: {sorted(EDITABLE_FIELDS)}")
        return v


def user_thread(user: User, thread_id: str) -> str:
    return f"{user.username}:{thread_id}"


def summarize(state: dict, thread_id: str) -> dict:
    return {"thread_id": thread_id, "answer": state.get("final_answer", ""),
            "standalone_question": state.get("standalone_question"),
            "plan": state.get("plan", []),
            "steps": [{k: r.get(k) for k in ("agent", "task", "status", "answer", "sql", "sources", "cost_usd")}
                      for r in state.get("results", [])],
            "cost_usd": round(state.get("cost_usd", 0.0), 6)}


# ------------------------------------------------------------------ auth + health
@app.post("/auth/login", tags=["auth"])
def login(body: LoginIn, svc: Svc) -> dict:
    user = svc.users.authenticate(body.username, body.password)
    if user is None:
        raise HTTPException(401, "Wrong username or password")
    return {"access_token": create_token(user), "token_type": "bearer",
            "username": user.username, "display_name": user.display_name, "role": user.role}


@app.get("/auth/me", tags=["auth"])
def me(user: CurrentUser) -> dict:
    return {"username": user.username, "display_name": user.display_name, "role": user.role}


@app.get("/health", tags=["ops"])
def health() -> dict:
    try:
        n = len(incidents.open_failures())
        return {"status": "ok", "database": "ok", "open_failures": n}
    except Exception as err:
        raise HTTPException(503, f"database unavailable: {type(err).__name__}") from err


# ------------------------------------------------------------------ chat
@app.post("/chat", tags=["chat"])
def chat(body: ChatIn, user: CurrentUser, svc: Svc) -> dict:
    state = svc.pilot.ask(body.question, user_thread(user, body.thread_id))
    return summarize(state, body.thread_id)


@app.post("/chat/stream", tags=["chat"])
def chat_stream(body: ChatIn, user: CurrentUser, svc: Svc):
    """Server-Sent Events: `step` events as each agent finishes, then one `final` event."""
    config = {"configurable": {"thread_id": user_thread(user, body.thread_id)}}

    def events() -> Iterator[str]:
        try:
            for update in svc.pilot.graph.stream({"question": body.question, "cost_usd": 0.0}, config,
                                                 stream_mode="updates"):
                for node, change in update.items():
                    payload = {"node": node}
                    if node == "router":
                        payload["plan"] = change.get("plan", [])
                        payload["standalone_question"] = change.get("standalone_question")
                    elif node.endswith("_agent") and change.get("results"):
                        r = change["results"][-1]
                        payload["result"] = {k: r.get(k) for k in ("agent", "task", "status", "answer", "sql",
                                                                   "sources", "cost_usd")}
                    yield f"event: step\ndata: {json.dumps(payload, default=str)}\n\n"
            state = svc.pilot.graph.get_state(config).values
            yield f"event: final\ndata: {json.dumps(summarize(state, body.thread_id), default=str)}\n\n"
        except Exception as err:  # noqa: BLE001 - report errors to the client instead of a broken stream
            yield f"event: error\ndata: {json.dumps({'error': f'{type(err).__name__}: {err}'})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/chat/threads", tags=["chat"])
def threads(user: CurrentUser, svc: Svc) -> list[str]:
    from datapilot.memory import list_threads
    prefix = f"{user.username}:"
    return [t[len(prefix):] for t, _ in list_threads(200) if t.startswith(prefix)]


@app.get("/chat/{thread_id}/history", tags=["chat"])
def history(thread_id: str, user: CurrentUser, svc: Svc) -> list[dict]:
    if not THREAD_ID.match(thread_id):
        raise HTTPException(422, "invalid thread_id")
    return svc.pilot.history(user_thread(user, thread_id))


# ------------------------------------------------------------------ incidents + triage
@app.get("/incidents", tags=["ops"])
def list_incidents(user: CurrentUser, open_only: bool = False) -> list[dict]:
    return incidents.open_failures() if open_only else incidents.all_failures()


@app.post("/triage", tags=["triage"])
def triage(body: TriageIn, user: CurrentUser, svc: Svc) -> dict:
    run_date = body.run_date.isoformat()
    thread_id = None
    if body.fresh:
        from time import time
        thread_id = f"triage-{body.job_name}-{run_date}-{int(time())}"
    thread, state = svc.triage.start(body.job_name, run_date, thread_id)
    return triage_view(svc, thread, state)


@app.get("/triage/pending", tags=["triage"])
def pending(user: CurrentUser, svc: Svc) -> list[dict]:
    from datapilot.memory import list_threads
    out = []
    for thread, _ in list_threads(500):
        if thread.startswith("triage-") and (p := svc.triage.pending(thread)):
            out.append({"thread_id": thread, "title": p["ticket"]["title"], "severity": p["ticket"]["severity"]})
    return out


@app.get("/triage/{thread_id}", tags=["triage"])
def triage_get(thread_id: str, user: CurrentUser, svc: Svc) -> dict:
    state = svc.triage.state(thread_id)
    if not state:
        raise HTTPException(404, "No such triage thread")
    return triage_view(svc, thread_id, state)


@app.post("/triage/{thread_id}/decision", tags=["triage"])
def decide(thread_id: str, body: DecisionIn, approver: Approver,
           svc: Svc) -> dict:
    if svc.triage.pending(thread_id) is None:
        raise HTTPException(409, "This incident is not waiting for approval")
    reviewer = f"{approver.display_name} ({approver.username})"   # from the token, not the request body
    state = svc.triage.resume(thread_id, body.decision, reviewer, body.edits, body.comment)
    return {"thread_id": thread_id, "outcome": state.get("outcome"), "reviewer": reviewer,
            "ignored_edits": state.get("review", {}).get("ignored_edits", [])}


def triage_view(svc: Services, thread: str, state: dict) -> dict:
    payload = svc.triage.pending(thread)
    view = {"thread_id": thread, "pending_approval": payload is not None, "outcome": state.get("outcome"),
            "diagnosis": state.get("diagnosis"), "cost_usd": round(state.get("cost_usd", 0.0), 6)}
    if payload:
        view.update(ticket=payload["ticket"], ticket_text=format_ticket(payload["ticket"]),
                    existing_ticket=payload.get("existing_ticket"),
                    evidence_rejected=payload.get("evidence_rejected", 0))
    return view


@app.get("/tickets", tags=["triage"])
def tickets(user: CurrentUser) -> list[dict]:
    return incidents.list_tickets(50)
