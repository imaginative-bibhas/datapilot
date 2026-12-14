"""Phase 2: mini evaluation of the Knowledge agent against evals/knowledge_golden.json.

Metrics per question:
  retrieval  - an expected runbook is among the retrieved chunks (did search find it?)
  citation   - an expected runbook is among the cited sources (did the answer use it?)
  content    - the answer contains the expected key facts (e.g. "06:00")
  refusal    - for unanswerable questions, the agent says "I don't know"

Run:  uv run python scripts/eval_knowledge.py
      uv run python scripts/eval_knowledge.py --model anthropic/claude-haiku-5-5
"""
from __future__ import annotations

import argparse
import json

from datapilot.agents.knowledge import KnowledgeAgent
from datapilot.config import ROOT
from datapilot.llm import Usage

GOLDEN = ROOT / "evals" / "knowledge_golden.json"


def mark(ok: bool | None) -> str:
    return "  -  " if ok is None else (" PASS" if ok else " FAIL")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model")
    parser.add_argument("-k", type=int, default=5)
    args = parser.parse_args()

    cases = json.loads(GOLDEN.read_text(encoding="utf-8"))
    agent = KnowledgeAgent(model=args.model, k=args.k)
    total, passed, usage = len(cases), 0, Usage()
    print(f"Model: {agent.model}   k={agent.k}\n")
    print(f"{'id':<4} {'retrieval':>9} {'citation':>9} {'content':>8} {'refusal':>8}  question")

    for case in cases:
        r = agent.answer(case["question"])
        usage = usage + r.usage
        if case["answerable"]:
            expected = set(case["expected_docs"])
            retrieval = any(c.doc_id in expected for c in r.retrieved)
            citation = any(c.doc_id in expected for c in r.cited)
            content = all(t.lower() in r.answer.lower() for t in case["must_contain"])
            refusal = None
            ok = retrieval and citation and content and not r.is_no_answer
        else:
            retrieval = citation = content = None
            refusal = r.is_no_answer
            ok = refusal
        passed += ok
        print(f"{case['id']:<4} {mark(retrieval):>9} {mark(citation):>9} {mark(content):>8} {mark(refusal):>8}  "
              f"{case['question'][:70]}")
        if not ok:
            print(f"      answer: {r.answer[:200]!r}")

    print(f"\nScore: {passed}/{total} ({passed / total:.0%})   Total cost: {usage}")


if __name__ == "__main__":
    main()
