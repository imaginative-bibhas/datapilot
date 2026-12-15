"""Long-lived objects the API shares across requests, created once at startup.

Why a connection POOL for the checkpointer: FastAPI runs each request in a worker thread, so several
conversations hit Postgres at the same time. One shared connection is not safe for that; a pool gives
each request its own connection and reuses them (no reconnect cost per request).
"""
from __future__ import annotations

from dataclasses import dataclass

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from datapilot.agents.ops_triage import OpsTriage
from datapilot.agents.supervisor import DataPilot
from datapilot.api.auth import UserStore
from datapilot.config import settings


@dataclass
class Services:
    pilot: DataPilot
    triage: OpsTriage
    users: UserStore
    pool: ConnectionPool | None = None

    def close(self) -> None:
        if self.pool is not None:
            self.pool.close()


def build_services(model: str | None = None) -> Services:
    pool = ConnectionPool(
        settings.database_url, min_size=1, max_size=5, open=True,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                "options": "-c search_path=memory"})
    saver = PostgresSaver(pool)
    saver.setup()
    pilot = DataPilot(saver, model=model)
    triage = OpsTriage(saver, model=model)
    return Services(pilot=pilot, triage=triage, users=UserStore(), pool=pool)
