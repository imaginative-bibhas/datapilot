"""Phase 5: Ops Triage with human approval.

Run:  uv run python scripts/triage.py --open                         # failures with no successful rerun
      uv run python scripts/triage.py --all                          # every failure, rerun or not
      uv run python scripts/triage.py gold_fact_sales 2026-12-13     # investigate + draft, then ask you
      uv run python scripts/triage.py --pending                      # incidents waiting for approval
      uv run python scripts/triage.py --resume triage-gold_fact_sales-2026-12-13
      uv run python scripts/triage.py --tickets                      # filed tickets
      uv run python scripts/triage.py gold_fact_sales 2026-12-13 --fresh   # triage again after a reject

At the approval prompt: a = approve, r = reject, e = edit a field, q = decide later.
"q" leaves the incident PAUSED in Postgres: close the terminal, come back tomorrow, --resume it.
"""
from __future__ import annotations

import argparse
import time

from datapilot.agents.ops_triage import EDITABLE_FIELDS, OpsTriage, format_ticket
from datapilot.memory import list_threads, postgres_checkpointer
from datapilot.tools import incidents


def show_draft(payload: dict, state: dict) -> None:
    diag, cost = state.get("diagnosis", {}), state.get("cost_usd", 0.0)
    print(f"\n--- diagnosis: {diag.get('category')} (confidence {diag.get('confidence')})")
    print(f"    {diag.get('root_cause')}")
    if payload.get("evidence_rejected"):
        print(f"    ! {payload['evidence_rejected']} quoted log line(s) were NOT in the log and were removed")
    print("\n--- DRAFT TICKET (not filed) ---------------------------------------------")
    print(format_ticket(payload["ticket"]))
    if payload.get("existing_ticket"):
        print(f"\n! A ticket already exists for this incident: {payload['existing_ticket']['ticket_key']}")
    print(f"\n[investigation cost ${cost:.5f}]")


def review_loop(triage: OpsTriage, thread: str) -> None:
    edits: dict = {}
    while True:
        payload = triage.pending(thread)
        if payload is None:
            print("Not waiting for approval.")
            return
        choice = input("\nApprove and file this ticket? [a]pprove / [r]eject / [e]dit / [q] decide later: ").strip().lower()
        if choice == "q":
            print(f"Left paused. Resume any time with:  uv run python scripts/triage.py --resume {thread}")
            return
        if choice == "e":
            print(f"Editable fields: {', '.join(sorted(EDITABLE_FIELDS))}")
            key = input("  field: ").strip()
            edits[key] = input("  new value: ").strip()
            print(f"  (edit queued: {key}; it is applied when you approve or reject)")
            continue
        if choice in ("a", "r"):
            reviewer = input("Your name (recorded in the audit log): ").strip() or "unknown"
            comment = input("Comment (optional): ").strip()
            final = triage.resume(thread, "approve" if choice == "a" else "reject", reviewer, edits, comment)
            if final.get("review", {}).get("ignored_edits"):
                print(f"Ignored edits (not editable or invalid): {final['review']['ignored_edits']}")
            print(f"\n==> {final['outcome']['message']}")
            return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("job_name", nargs="?")
    parser.add_argument("run_date", nargs="?")
    parser.add_argument("--open", action="store_true", help="list failures without a successful rerun")
    parser.add_argument("--all", action="store_true", help="list all failures")
    parser.add_argument("--pending", action="store_true", help="list incidents waiting for approval")
    parser.add_argument("--resume", metavar="THREAD_ID", help="review a paused incident")
    parser.add_argument("--tickets", action="store_true", help="list filed tickets")
    parser.add_argument("--fresh", action="store_true", help="new investigation even if one exists")
    parser.add_argument("--model")
    args = parser.parse_args()

    if args.open or args.all:
        rows = incidents.open_failures() if args.open else incidents.all_failures()
        for r in rows:
            rerun = "" if args.open else ("  (rerun ok)" if r["rerun_succeeded"] else "  (NOT rerun)")
            print(f"  {r['run_date']}  {r['job_name']:<27} {r['error_class']}{rerun}")
        return
    if args.tickets:
        for t in incidents.list_tickets():
            print(f"  {t['ticket_key']}  {t['severity']}  {t['title'][:80]}  (approved by {t['approved_by']})")
        return

    with postgres_checkpointer() as saver:
        triage = OpsTriage(saver, model=args.model)
        if args.pending:
            waiting = [t for t, _ in list_threads(200) if t.startswith("triage-") and triage.pending(t)]
            print("\n".join(f"  {t}" for t in waiting) or "  Nothing is waiting for approval.")
            return
        if args.resume:
            payload = triage.pending(args.resume)
            if payload is None:
                print(f"{args.resume} is not waiting for approval. Outcome: {triage.state(args.resume).get('outcome')}")
                return
            show_draft(payload, triage.state(args.resume))
            review_loop(triage, args.resume)
            return
        if not (args.job_name and args.run_date):
            parser.error("give JOB_NAME RUN_DATE, or one of --open/--all/--pending/--resume/--tickets")

        print(f"Investigating {args.job_name} on {args.run_date} ...")
        thread_id = f"triage-{args.job_name}-{args.run_date}-{int(time.time())}" if args.fresh else None
        thread, state = triage.start(args.job_name, args.run_date, thread_id)
        if state.get("outcome") and not triage.pending(thread):
            print(f"==> {state['outcome']['message']}")
            return
        show_draft(triage.pending(thread), state)
        review_loop(triage, thread)


if __name__ == "__main__":
    main()
