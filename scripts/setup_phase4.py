"""Phase 4 one-time setup: memory schema, ops read access, checkpoint tables.

Run:  uv run python scripts/setup_phase4.py
"""
from datapilot.config import ROOT
from datapilot.db import connect
from datapilot.memory import postgres_checkpointer
from datapilot.tools.ops import get_pipeline_runs


def main() -> None:
    with connect(autocommit=True) as conn:
        conn.execute((ROOT / "infra" / "db" / "phase4.sql").read_text(encoding="utf-8"))
    print("  memory schema + ops grants ......... ok")
    with postgres_checkpointer():
        pass
    print("  LangGraph checkpoint tables ......... ok")
    failed = get_pipeline_runs("2026-11-01", "2026-12-31", only_failed=True)
    print(f"  agent_reader can read ops runs ...... ok ({len(failed)} failed runs found)")


if __name__ == "__main__":
    main()
