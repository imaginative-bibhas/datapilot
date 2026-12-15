"""Phase 4: routing accuracy of the supervisor's planner (evals/router_golden.json).

Only the router node runs (one cheap LLM call per question); specialist agents are NOT called.
PASS = the plan uses exactly the expected set of agents (order and repeats ignored).

Run:  uv run python scripts/eval_router.py
"""
from __future__ import annotations

import argparse
import json

from datapilot.agents.supervisor import ROUTER_SYSTEM, parse_plan
from datapilot.config import ROOT, settings
from datapilot.llm import Usage, chat
from datapilot.tools.ops import latest_run_date


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=settings.llm_fast_model)
    args = parser.parse_args()

    cases = json.loads((ROOT / "evals" / "router_golden.json").read_text(encoding="utf-8"))
    system = f"{ROUTER_SYSTEM}\n\nLatest data date: {latest_run_date()}."
    passed, usage = 0, Usage()
    print(f"Model: {args.model}\n")
    for case in cases:
        text, u = chat([{"role": "system", "content": system},
                        {"role": "user", "content": f"Conversation so far:\n(no earlier messages)\n\n"
                                                    f"Latest message: {case['question']}"}], model=args.model)
        usage = usage + u
        plan = parse_plan(text, case["question"])
        got = sorted({s.agent for s in plan.steps})
        ok = got == sorted(case["expected_agents"])
        passed += ok
        print(f"{case['id']} {'PASS' if ok else 'FAIL'}  got={got or ['direct']}  {case['question'][:70]}")
        if not ok:
            print(f"      expected={case['expected_agents'] or ['direct']}")
    print(f"\nRouting accuracy: {passed}/{len(cases)} ({passed / len(cases):.0%})   Cost: {usage}")


if __name__ == "__main__":
    main()
