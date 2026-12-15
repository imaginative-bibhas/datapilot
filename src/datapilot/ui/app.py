"""DataPilot web UI (Chainlit). Talks ONLY to the DataPilot API, using the logged-in user's token.

Run (with the API already running on :8080):
    uv run chainlit run src/datapilot/ui/app.py --port 8000
Open http://localhost:8000 and log in with a user created by scripts/create_user.py.

Why the UI calls the API instead of importing the agents directly: one place enforces auth, roles and
validation (the API). The UI cannot do anything the API would refuse - and in Phase 8 the UI and API
become two separate containers on AWS without code changes.
"""
from __future__ import annotations

import json
import os
import re
import uuid

import chainlit as cl
import httpx

# Least privilege for the UI process: it is a pure API client, so it must not hold database credentials,
# LLM keys or the API's token-signing key. (Chainlit would also treat DATABASE_URL as "store chat history
# in this database" and try to use the warehouse for it.) Chainlit loads .env before importing this file,
# so we remove everything the UI must not have.
for _var in ("DATABASE_URL", "AGENT_READER_URL", "AGENT_WRITER_URL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
             "APP_SECRET_KEY"):
    os.environ.pop(_var, None)

API = os.getenv("DATAPILOT_API_URL", "http://localhost:8080")
RESUME = re.compile(r"--resume (triage-[A-Za-z0-9_.-]+)")


# ------------------------------------------------------------------ helpers
def _user() -> cl.User:
    return cl.user_session.get("user")


def _headers() -> dict:
    return {"Authorization": f"Bearer {_user().metadata['token']}"}


def _is_approver() -> bool:
    return _user().metadata.get("role") == "approver"


async def _call(method: str, path: str, **kwargs) -> dict | list | None:
    """Call the API; turn auth/permission errors into friendly chat messages."""
    async with httpx.AsyncClient(base_url=API, timeout=180) as client:
        r = await client.request(method, path, headers=_headers(), **kwargs)
    if r.status_code == 401:
        await cl.Message("Your session has expired. Please log out and log in again.").send()
        return None
    if r.status_code == 403:
        await cl.Message("You are logged in as a **viewer**. Only **approvers** can approve or reject tickets.").send()
        return None
    if r.status_code >= 400:
        await cl.Message(f"API error {r.status_code}: {r.text[:500]}").send()
        return None
    return r.json()


def _menu() -> list[cl.Action]:
    return [cl.Action(name="show_open", payload={}, label="Open failures"),
            cl.Action(name="show_all", payload={}, label="All failures"),
            cl.Action(name="show_pending", payload={}, label="Pending approvals"),
            cl.Action(name="show_tickets", payload={}, label="Tickets")]


def _decision_actions(thread_id: str) -> list[cl.Action]:
    if not _is_approver():
        return []
    p = {"thread_id": thread_id}
    return [cl.Action(name="approve", payload=p, label="Approve and file"),
            cl.Action(name="change_severity", payload=p, label="Change severity, then approve"),
            cl.Action(name="reject", payload=p, label="Reject")]


async def _show_triage(view: dict) -> None:
    if view.get("pending_approval"):
        notes = []
        if view.get("existing_ticket"):
            notes.append(f"A ticket already exists for this incident: **{view['existing_ticket']['ticket_key']}**.")
        if view.get("evidence_rejected"):
            notes.append(f"{view['evidence_rejected']} quoted log line(s) were not in the log and were removed.")
        who = "" if _is_approver() else "\n\n_You are a viewer: an approver must review this draft._"
        await cl.Message(
            content=f"**Draft ticket - not filed**\n```text\n{view['ticket_text']}\n```\n" + "\n".join(notes)
            + f"\n\n_Investigation cost ${view.get('cost_usd', 0):.5f}_{who}",
            actions=_decision_actions(view["thread_id"])).send()
    else:
        await cl.Message(f"{(view.get('outcome') or {}).get('message', 'Nothing to approve.')}").send()


# ------------------------------------------------------------------ auth + session
@cl.password_auth_callback
async def auth_callback(username: str, password: str) -> cl.User | None:
    async with httpx.AsyncClient(base_url=API, timeout=15) as client:
        r = await client.post("/auth/login", json={"username": username, "password": password})
    if r.status_code != 200:
        return None
    d = r.json()
    return cl.User(identifier=d["username"], display_name=d["display_name"],
                   metadata={"token": d["access_token"], "role": d["role"]})


@cl.on_chat_start
async def start() -> None:
    cl.user_session.set("thread_id", f"ui-{uuid.uuid4().hex[:8]}")
    user = _user()
    await cl.Message(
        content=f"Hi {user.display_name or user.identifier} ({user.metadata.get('role')}). Ask about ShopNova "
                "revenue, pipeline failures or runbooks - e.g. *Why was Marketplace revenue zero on 18 November "
                "2026?* - or use the buttons.",
        actions=_menu()).send()


# ------------------------------------------------------------------ chat (streamed agent steps)
@cl.on_message
async def on_message(message: cl.Message) -> None:
    body = {"question": message.content, "thread_id": cl.user_session.get("thread_id")}
    final, event = None, None
    async with httpx.AsyncClient(base_url=API, timeout=300) as client, \
            client.stream("POST", "/chat/stream", json=body, headers=_headers()) as r:
        if r.status_code != 200:
            await cl.Message(f"API error {r.status_code}. If your session expired, log in again.").send()
            return
        async for line in r.aiter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
                if event == "step":
                    await _render_step(data)
                elif event == "final":
                    final = data
                elif event == "error":
                    await cl.Message(f"Something went wrong: {data['error']}").send()
                    return
    if final is None:
        return
    cost = f"\n\n_{' -> '.join(s['agent'] for s in final['plan']) or 'direct'} | cost ${final['cost_usd']:.5f}_"
    match = RESUME.search(final["answer"])
    await cl.Message(content=final["answer"] + cost,
                     actions=_decision_actions(match.group(1)) if match else []).send()


async def _render_step(data: dict) -> None:
    node = data["node"]
    if node == "router" and data.get("plan"):
        async with cl.Step(name="Plan", type="run") as step:
            step.output = "\n".join(f"{i}. **{s['agent']}**: {s['task']}" for i, s in enumerate(data["plan"], 1))
    elif data.get("result"):
        r = data["result"]
        async with cl.Step(name=f"{r['agent']} agent", type="tool") as step:
            out = r["answer"]
            if r.get("sql"):
                out += f"\n\n```sql\n{r['sql']}\n```"
            if r.get("sources"):
                out += f"\n\nSources: {', '.join(r['sources'])}"
            step.output = out + f"\n\n_{r['status']} | ${r.get('cost_usd') or 0:.5f}_"


# ------------------------------------------------------------------ buttons
@cl.action_callback("show_open")
async def show_open(action: cl.Action) -> None:
    await _list_failures(open_only=True)


@cl.action_callback("show_all")
async def show_all(action: cl.Action) -> None:
    await _list_failures(open_only=False)


async def _list_failures(open_only: bool) -> None:
    rows = await _call("GET", "/incidents", params={"open_only": open_only})
    if rows is None:
        return
    if not rows:
        await cl.Message("No failures found.").send()
        return
    lines, actions = [], []
    for r in rows:
        status = "" if open_only else (" (rerun ok)" if r.get("rerun_succeeded") else " (NOT rerun)")
        lines.append(f"- {r['run_date']} **{r['job_name']}** - {r['error_class']}{status}")
        actions.append(cl.Action(name="triage", payload={"job_name": r["job_name"], "run_date": r["run_date"]},
                                 label=f"Triage {r['job_name']} {r['run_date']}"))
    title = "Failures without a successful rerun" if open_only else "All failures"
    await cl.Message(f"**{title}**\n" + "\n".join(lines), actions=actions).send()


@cl.action_callback("triage")
async def triage(action: cl.Action) -> None:
    await cl.Message(f"Investigating {action.payload['job_name']} on {action.payload['run_date']} ...").send()
    view = await _call("POST", "/triage", json=action.payload)
    if view:
        await _show_triage(view)


@cl.action_callback("show_pending")
async def show_pending(action: cl.Action) -> None:
    rows = await _call("GET", "/triage/pending")
    if rows is None:
        return
    if not rows:
        await cl.Message("Nothing is waiting for approval.").send()
        return
    actions = [cl.Action(name="open_triage", payload={"thread_id": r["thread_id"]}, label=r["title"][:60])
               for r in rows]
    await cl.Message(f"**{len(rows)} draft(s) waiting for approval**", actions=actions).send()


@cl.action_callback("open_triage")
async def open_triage(action: cl.Action) -> None:
    view = await _call("GET", f"/triage/{action.payload['thread_id']}")
    if view:
        await _show_triage(view)


@cl.action_callback("show_tickets")
async def show_tickets(action: cl.Action) -> None:
    rows = await _call("GET", "/tickets")
    if rows is None:
        return
    table = "| Ticket | Severity | Title | Owner | Approved by |\n|---|---|---|---|---|\n" + "\n".join(
        f"| {t['ticket_key']} | {t['severity']} | {t['title'][:70]} | {t['owner_team']} | {t['approved_by']} |"
        for t in rows)
    await cl.Message(table if rows else "No tickets yet.").send()


@cl.action_callback("approve")
async def approve(action: cl.Action) -> None:
    await _decide(action, "approve", {})


@cl.action_callback("change_severity")
async def change_severity(action: cl.Action) -> None:
    choice = await cl.AskActionMessage(
        content="New severity?",
        actions=[cl.Action(name=f"sev_{p}", payload={"severity": p}, label=p) for p in ("P1", "P2", "P3", "P4")],
        timeout=120).send()
    if choice:
        await _decide(action, "approve", {"severity": choice["payload"]["severity"]})


@cl.action_callback("reject")
async def reject(action: cl.Action) -> None:
    answer = await cl.AskUserMessage(content="Reason for rejecting? (recorded in the audit log)", timeout=180).send()
    await _decide(action, "reject", {}, comment=(answer or {}).get("output", ""))


async def _decide(action: cl.Action, decision: str, edits: dict, comment: str = "") -> None:
    result = await _call("POST", f"/triage/{action.payload['thread_id']}/decision",
                         json={"decision": decision, "edits": edits, "comment": comment or f"{decision} via web UI"})
    if result:
        await action.remove()
        await cl.Message(f"**{result['outcome']['message']}**\n\nRecorded reviewer: {result['reviewer']}").send()
