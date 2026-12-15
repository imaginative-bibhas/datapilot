"""Phase 5 one-time setup: ticket + audit tables and the INSERT-only agent_writer role.

Run:  uv run python scripts/setup_phase5.py
"""
import psycopg

from datapilot.config import ROOT, settings
from datapilot.db import connect
from datapilot.tools import incidents


def main() -> None:
    with connect(autocommit=True) as conn:
        conn.execute((ROOT / "infra" / "db" / "phase5.sql").read_text(encoding="utf-8"))
    print("  ops.incident_tickets + ops.agent_actions ... ok")
    with psycopg.connect(settings.agent_writer_url) as conn:
        try:
            conn.execute("DELETE FROM ops.incident_tickets")
            print("  !! agent_writer can DELETE - check grants")
        except psycopg.errors.InsufficientPrivilege:
            print("  agent_writer is insert-only ............... ok")
    print(f"  owners parsed from runbook ................. ok ({len(incidents.job_owners())} jobs)")
    print(f"  failures without a successful rerun ........ {len(incidents.open_failures())}")


if __name__ == "__main__":
    main()
