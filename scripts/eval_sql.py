"""Phase 3: execution-accuracy evaluation of the SQL Analyst agent (evals/sql_golden.json).

Execution accuracy = the agent's query returns the same data as a hand-written reference query.
We compare RESULTS, not SQL text, because many different queries are correct.
Comparison rules: row order ignored unless "ordered"; amounts rounded to whole rupees; NULL = 0;
dates compared as YYYY-MM-DD ("2026-03" counts as "2026-03-01"); extra columns in the agent's
answer are allowed as long as every reference value appears in the matching row.

Run:  uv run python scripts/eval_sql.py
      uv run python scripts/eval_sql.py --model openai/gpt-4o --only s05 s06
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter

from datapilot.agents.sql_analyst import SqlAnalystAgent
from datapilot.config import ROOT
from datapilot.llm import Usage
from datapilot.sql.executor import run_readonly

GOLDEN = ROOT / "evals" / "sql_golden.json"


def norm(value) -> str:
    if value is None:
        return "0"
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return str(round(float(value)))
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}", text):
        return text + "-01"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T].*)?", text):
        return text[:10]
    return text.lower()


def rows_match(reference: list[tuple], actual: list[tuple], ordered: bool) -> bool:
    if len(reference) != len(actual):
        return False
    ref = [Counter(norm(v) for v in r) for r in reference]
    act = [Counter(norm(v) for v in r) for r in actual]
    if ordered:
        return all(not (r - a) for r, a in zip(ref, act))
    remaining = list(act)
    for r in ref:
        hit = next((i for i, a in enumerate(remaining) if not (r - a)), None)
        if hit is None:
            return False
        remaining.pop(hit)
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("--only", nargs="*", help="run only these case ids")
    parser.add_argument("--verbose", action="store_true", help="print SQL for every case")
    args = parser.parse_args()

    cases = json.loads(GOLDEN.read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"] in args.only]
    agent = SqlAnalystAgent(model=args.model)
    passed, usage = 0, Usage()
    print(f"Model: {agent.model}\n")
    print(f"{'id':<4} {'result':<6} {'status':<9} {'tries':>5} {'secs':>5}  question")

    for case in cases:
        r = agent.answer(case["question"])
        usage = usage + r.usage
        if case.get("expect") == "refuse":
            ok, why = r.status in ("refused", "blocked"), f"expected refusal, got {r.status}"
        elif r.status != "answered":
            ok, why = False, r.answer
        else:
            ref = run_readonly(case["reference_sql"])
            if not ref.ok:
                raise SystemExit(f"Reference SQL for {case['id']} failed: {ref.error}")
            ok = rows_match(ref.rows, r.result.rows, case.get("ordered", False))
            why = f"expected {len(ref.rows)} rows like {ref.rows[:2]}, got {len(r.result.rows)} like {r.result.rows[:2]}"
        passed += ok
        print(f"{case['id']:<4} {'PASS' if ok else 'FAIL':<6} {r.status:<9} {len(r.attempts):>5} "
              f"{r.latency_s:>5.1f}  {case['question'][:70]}")
        if not ok or args.verbose:
            if not ok:
                print(f"      why: {why[:300]}")
            if r.sql:
                print("      sql: " + r.sql.replace("\n", "\n           "))

    print(f"\nExecution accuracy: {passed}/{len(cases)} ({passed / len(cases):.0%})   Total cost: {usage}")


if __name__ == "__main__":
    main()
