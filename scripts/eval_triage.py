"""Phase 5: evaluate the Ops Triage agent on the 6 built-in incidents (evals/triage_golden.json).

Runs each investigation up to the approval pause with IN-MEMORY checkpoints, so nothing is saved or filed.
Checks per incident:
  category   - diagnosis category matches
  severity   - severity is one of the acceptable levels per the runbook rules
  runbook    - the right runbook was cited
  evidence   - at least one quoted log line survived verification against the real log
  owner/backfill are computed by code, so they should always pass (a regression check)

Run:  uv run python scripts/eval_triage.py          (about 3 LLM calls per incident, a few US cents total)
"""
from __future__ import annotations

import argparse
import json

from langgraph.checkpoint.memory import InMemorySaver

from datapilot.agents.ops_triage import OpsTriage
from datapilot.config import ROOT


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--only", nargs="*")
    args = parser.parse_args()
    cases = json.loads((ROOT / "evals" / "triage_golden.json").read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"] in args.only]

    triage = OpsTriage(InMemorySaver(), model=args.model)
    passed, total_cost = 0, 0.0
    print(f"{'id':<4} {'category':<9}{'severity':<9}{'runbook':<8}{'evidence':<9}{'owner':<6}{'backfill':<9} incident")
    for case in cases:
        thread, state = triage.start(case["job_name"], case["run_date"], thread_id=f"eval-{case['id']}")
        total_cost += state.get("cost_usd", 0.0)
        if case.get("expect_no_failure"):
            ok = state.get("outcome", {}).get("status") == "no_failure"
            passed += ok
            print(f"{case['id']:<4} {'PASS' if ok else 'FAIL'} (no failure expected)  {case['job_name']} {case['run_date']}")
            continue
        payload = triage.pending(thread)
        t, diag = payload["ticket"], state["diagnosis"]
        checks = {
            "category": diag["category"] == case["category"],
            "severity": t["severity"] in case["severity_any"],
            "runbook": case["runbook"] in t["runbooks"],
            "evidence": len(t["evidence"]) > 0,
            "owner": t["owner_team"] == case["owner_team"],
            "backfill": t["backfill_needed"] == case["backfill_needed"],
        }
        if case.get("expect_related"):
            checks["related"] = bool(t["related_incidents"])
        if case.get("escalate_contains"):
            checks["escalate"] = case["escalate_contains"].lower() in json.dumps(t).lower()
        ok = all(checks.values())
        passed += ok
        marks = "".join(f"{'PASS' if checks[k] else 'FAIL':<{w}}" for k, w in
                        [("category", 9), ("severity", 9), ("runbook", 8), ("evidence", 9), ("owner", 6), ("backfill", 9)])
        print(f"{case['id']:<4} {marks} {case['job_name']} {case['run_date']}")
        failed = [k for k, v in checks.items() if not v]
        if failed:
            print(f"      failed: {failed} | got category={diag['category']} severity={t['severity']} "
                  f"runbooks={t['runbooks']} rejected_evidence={diag['evidence_rejected']}")
            print(f"      severity_reason: {t['severity_reason'][:200]}")
    print(f"\nScore: {passed}/{len(cases)} ({passed / len(cases):.0%})   Total cost: ${total_cost:.4f}")


if __name__ == "__main__":
    main()
