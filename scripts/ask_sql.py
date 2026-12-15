"""Phase 3: ask the SQL Analyst agent a business question.

Run:  uv run python scripts/ask_sql.py "What was revenue by region in 2026?"
      uv run python scripts/ask_sql.py --debug "Marketplace revenue per day, 15-21 Nov 2026"
      uv run python scripts/ask_sql.py --schema      # print what the agent knows about the schema
      uv run python scripts/ask_sql.py               # interactive mode, type 'exit' to quit
"""
from __future__ import annotations

import argparse

from datapilot.agents.sql_analyst import SqlAnalystAgent, SqlAnswer
from datapilot.sql.catalog import schema_context
from datapilot.sql.executor import to_markdown


def show(r: SqlAnswer, debug: bool) -> None:
    if debug:
        print("\n--- attempts ---")
        for i, a in enumerate(r.attempts, start=1):
            print(f"#{i} {a.outcome}: {a.detail}")
            if a.sql:
                print("   " + a.sql.replace("\n", "\n   "))
    print(f"\n{r.answer}\n")
    if r.result is not None:
        print(to_markdown(r.result, limit=20))
    if r.sql and not debug:
        print("\nSQL:\n  " + r.sql.replace("\n", "\n  "))
    print(f"\n[{r.status} | {len(r.attempts)} attempt(s) | {r.latency_s:.1f}s | {r.usage}]")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("question", nargs="*")
    parser.add_argument("--debug", action="store_true", help="show every attempt and its outcome")
    parser.add_argument("--model", help="LiteLLM model name")
    parser.add_argument("--schema", action="store_true", help="print the schema context and exit")
    args = parser.parse_args()

    if args.schema:
        print(schema_context())
        return
    agent = SqlAnalystAgent(model=args.model)
    if args.question:
        show(agent.answer(" ".join(args.question)), args.debug)
        return
    print(f"DataPilot SQL Analyst ({agent.model}). Type 'exit' to quit.")
    while (q := input("\nYou> ").strip()).lower() not in {"exit", "quit"}:
        if q:
            show(agent.answer(q), args.debug)


if __name__ == "__main__":
    main()
