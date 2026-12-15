"""Phase 4: chat with the DataPilot supervisor (multi-agent, with memory).

Run:  uv run python scripts/chat.py                      # thread "default"
      uv run python scripts/chat.py --thread incident-18nov --debug
      uv run python scripts/chat.py --threads            # list saved conversations
      uv run python scripts/chat.py --thread demo "Why was Marketplace revenue zero on 18 Nov 2026?"
In the chat: /history shows this thread's memory, /exit quits.
Conversations are saved in Postgres: quit, come back with the same --thread, and it remembers.
"""
from __future__ import annotations

import argparse

from datapilot.agents.supervisor import DataPilot, DataPilotState
from datapilot.memory import list_threads, postgres_checkpointer


def show(state: DataPilotState, debug: bool) -> None:
    if debug:
        print(f"\n--- plan  (standalone: {state.get('standalone_question')})")
        for i, step in enumerate(state.get("plan", []), start=1):
            extra = {k: v for k, v in step.items() if k not in ("agent", "task") and v}
            print(f"  {i}. {step['agent']:<9} {step['task']}  {extra or ''}")
        for r in state.get("results", []):
            print(f"\n--- {r['agent']} agent  [{r['status']}, ${r.get('cost_usd', 0):.5f}]")
            print("  " + r["answer"].replace("\n", "\n  ")[:1500])
            if r.get("sql"):
                print("  SQL: " + r["sql"].replace("\n", "\n       "))
        print("\n--- final answer")
    print(f"\n{state.get('final_answer', '')}")
    agents = " -> ".join(s["agent"] for s in state.get("plan", [])) or "direct"
    print(f"\n[{agents} | turn cost ${state.get('cost_usd', 0):.5f}]")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("question", nargs="*")
    parser.add_argument("--thread", default="default", help="conversation id (memory is per thread)")
    parser.add_argument("--model", help="LiteLLM model for all agents")
    parser.add_argument("--debug", action="store_true", help="show plan and each agent's result")
    parser.add_argument("--threads", action="store_true", help="list saved threads and exit")
    args = parser.parse_args()

    if args.threads:
        with postgres_checkpointer():
            pass
        for thread_id, checkpoints in list_threads():
            print(f"  {thread_id:<30} {checkpoints} checkpoints")
        return

    with postgres_checkpointer() as saver:
        pilot = DataPilot(saver, model=args.model)
        if args.question:
            show(pilot.ask(" ".join(args.question), args.thread), args.debug)
            return
        print(f"DataPilot supervisor - thread '{args.thread}'. /history, /exit")
        while (q := input("\nYou> ").strip()).lower() not in {"/exit", "exit", "quit"}:
            if q == "/history":
                for m in pilot.history(args.thread):
                    print(f"  {m['role']}: {m['content'][:150]}")
            elif q:
                show(pilot.ask(q, args.thread), args.debug)


if __name__ == "__main__":
    main()
