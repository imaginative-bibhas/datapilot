"""API tests with fake services (no database, no API key). Focus: auth, roles, identity, validation.

Run:  uv run pytest -q
"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from datapilot.api import auth, main
from datapilot.api.auth import User, create_token, hash_password, verify_password
from datapilot.api.services import Services

ALICE = User("alice", "Alice Approver", "approver")
VICTOR = User("victor", "Victor Viewer", "viewer")


class FakeUsers:
    def authenticate(self, username, password):
        return {"alice": ALICE, "victor": VICTOR}.get(username) if password == "correct-horse" else None


class FakePilot:
    def __init__(self):
        self.threads = []
        self.graph = SimpleNamespace(
            stream=lambda inp, config, stream_mode: iter([
                {"router": {"plan": [{"agent": "sql", "task": "t"}], "standalone_question": "q"}},
                {"sql_agent": {"results": [{"agent": "sql", "task": "t", "status": "answered", "answer": "42"}]}}]),
            get_state=lambda config: SimpleNamespace(values={"final_answer": "42", "plan": [], "results": []}))

    def ask(self, question, thread_id):
        self.threads.append(thread_id)
        return {"final_answer": f"answer to {question}", "plan": [{"agent": "sql", "task": question}],
                "results": [], "cost_usd": 0.001}

    def history(self, thread_id):
        self.threads.append(thread_id)
        return []


class FakeTriage:
    def __init__(self):
        self.waiting, self.decisions = {"triage-x": True}, []

    def pending(self, thread):
        return {"ticket": {"title": "[P1] t", "severity": "P1"}} if self.waiting.get(thread) else None

    def resume(self, thread, decision, reviewer, edits, comment):
        self.decisions.append((thread, decision, reviewer, edits))
        self.waiting[thread] = False
        return {"outcome": {"status": "filed", "message": "Ticket DATAOPS-1003 filed"}, "review": {"ignored_edits": []}}

    def start(self, job, run_date, thread_id=None):
        return "triage-y", {"outcome": {"status": "no_failure", "message": "No failed run"}}

    def state(self, thread):
        return {}


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(auth, "_secret", lambda: "s" * 48)
    svc = Services(pilot=FakePilot(), triage=FakeTriage(), users=FakeUsers())
    main.app.state.services = svc
    with TestClient(main.app) as client:
        yield client, svc
    del main.app.state.services


def bearer(user, ttl=None):
    return {"Authorization": f"Bearer {create_token(user, ttl)}"}


def test_password_hashing_roundtrip():
    stored = hash_password("s3cret-pass")
    assert stored.startswith("pbkdf2_sha256$") and "s3cret-pass" not in stored
    assert verify_password("s3cret-pass", stored) and not verify_password("wrong", stored)


def test_login(api):
    client, _ = api
    assert client.post("/auth/login", json={"username": "alice", "password": "nope"}).status_code == 401
    r = client.post("/auth/login", json={"username": "alice", "password": "correct-horse"})
    assert r.status_code == 200 and r.json()["role"] == "approver"
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.json()["username"] == "alice"


@pytest.mark.parametrize("method, path", [("post", "/chat"), ("get", "/tickets"), ("get", "/incidents"),
                                          ("get", "/triage/pending"), ("post", "/triage/triage-x/decision")])
def test_endpoints_require_login(api, method, path):
    client, _ = api
    assert client.request(method.upper(), path, json={}).status_code == 401


def test_expired_and_forged_tokens_are_rejected(api):
    client, _ = api
    assert client.get("/auth/me", headers=bearer(ALICE, ttl=-1)).status_code == 401
    forged = create_token(ALICE)[:-4] + "AAAA"
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_chat_threads_are_namespaced_per_user(api):
    client, svc = api
    client.post("/chat", json={"question": "revenue?", "thread_id": "t1"}, headers=bearer(ALICE))
    client.post("/chat", json={"question": "revenue?", "thread_id": "t1"}, headers=bearer(VICTOR))
    client.get("/chat/t1/history", headers=bearer(VICTOR))
    assert svc.pilot.threads == ["alice:t1", "victor:t1", "victor:t1"]


def test_viewer_cannot_approve(api):
    client, svc = api
    r = client.post("/triage/triage-x/decision", json={"decision": "approve"}, headers=bearer(VICTOR))
    assert r.status_code == 403 and svc.triage.decisions == []


def test_reviewer_identity_comes_from_token_not_body(api):
    client, svc = api
    r = client.post("/triage/triage-x/decision", headers=bearer(ALICE),
                    json={"decision": "approve", "reviewer": "Mallory", "approved_by": "Mallory"})
    assert r.status_code == 200
    assert svc.triage.decisions[0][2] == "Alice Approver (alice)"
    assert r.json()["reviewer"] == "Alice Approver (alice)"


def test_decision_on_non_pending_thread_conflicts(api):
    client, _ = api
    r = client.post("/triage/triage-zzz/decision", json={"decision": "approve"}, headers=bearer(ALICE))
    assert r.status_code == 409


@pytest.mark.parametrize("path, body", [
    ("/triage", {"job_name": "drop_table_users", "run_date": "2026-12-13"}),       # unknown job
    ("/triage", {"job_name": "gold_fact_sales", "run_date": "13/12/2026"}),        # bad date
    ("/triage/triage-x/decision", {"decision": "approve", "edits": {"run_id": "x"}}),  # fact field
    ("/triage/triage-x/decision", {"decision": "maybe"}),                          # bad decision
    ("/chat", {"question": "hi", "thread_id": "../../etc"}),                       # bad thread id
])
def test_invalid_input_is_rejected(api, path, body):
    client, svc = api
    assert client.post(path, json=body, headers=bearer(ALICE)).status_code == 422
    assert svc.triage.decisions == []


def test_chat_stream_sends_steps_then_final(api):
    client, _ = api
    r = client.post("/chat/stream", json={"question": "q"}, headers=bearer(VICTOR))
    text = r.text
    assert r.status_code == 200 and text.index("event: step") < text.index("event: final")
    assert '"node": "sql_agent"' in text
