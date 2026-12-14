"""Phase 2: ask the Knowledge agent a question.

Run:  uv run python scripts/ask.py "What is the gold layer SLA?"
      uv run python scripts/ask.py --debug "How do I fix an Iceberg commit conflict?"
      uv run python scripts/ask.py            # interactive mode, type 'exit' to quit
"""
from __future__ import annotations

import argparse

from datapilot.agents.knowledge import KnowledgeAgent, KnowledgeAnswer


def show(result: KnowledgeAnswer, debug: bool) -> None:
    if debug:
        print("\n--- retrieved chunks (RRF order) ---")
        print(f"{'#':>2}  {'similarity':>10}  {'vec rank':>8}  {'kw rank':>7}  {'rrf':>7}  section")
        for i, c in enumerate(result.retrieved, start=1):
            sim = f"{c.similarity:.3f}" if c.similarity is not None else "-"
            print(f"{i:>2}  {sim:>10}  {c.vector_rank or '-':>8}  {c.keyword_rank or '-':>7}  "
                  f"{c.rrf_score:.4f}  {c.section}")
    print(f"\n{result.answer}\n")
    if result.cited:
        print("Sources:")
        for c in result.cited:
            print(f"  - {c.doc_id}  ({c.section})")
    note = "" if result.llm_called else "  (LLM not called: nothing relevant retrieved)"
    print(f"\n[{result.latency_s:.1f}s | {result.usage}]{note}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("question", nargs="*", help="question to ask; omit for interactive mode")
    parser.add_argument("--debug", action="store_true", help="show retrieved chunks and scores")
    parser.add_argument("--model", help="LiteLLM model name, e.g. anthropic/claude-haiku-5-5")
    parser.add_argument("-k", type=int, default=5, help="chunks to give the LLM (default 5)")
    args = parser.parse_args()

    agent = KnowledgeAgent(model=args.model, k=args.k)
    if args.question:
        show(agent.answer(" ".join(args.question)), args.debug)
        return
    print(f"DataPilot Knowledge agent ({agent.model}). Type 'exit' to quit.")
    while (q := input("\nYou> ").strip()).lower() not in {"exit", "quit"}:
        if q:
            show(agent.answer(q), args.debug)


if __name__ == "__main__":
    main()
