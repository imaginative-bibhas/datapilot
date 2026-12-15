"""Conversation memory: LangGraph checkpoints stored in Postgres (schema `memory`).

A checkpointer saves the graph state after every step, keyed by a thread_id. Ask a follow-up
with the same thread_id and the supervisor sees the earlier turns ("and for the East region?").
Restart the program and the conversation is still there - it lives in the database, not in RAM.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

from datapilot.config import settings


@contextmanager
def postgres_checkpointer() -> Iterator[PostgresSaver]:
    conn = psycopg.connect(settings.database_url, autocommit=True, prepare_threshold=0,
                           row_factory=dict_row, options="-c search_path=memory")
    try:
        saver = PostgresSaver(conn)
        saver.setup()  # creates the checkpoint tables on first use
        yield saver
    finally:
        conn.close()


@contextmanager
def in_memory_checkpointer() -> Iterator[InMemorySaver]:
    """For tests and quick experiments: forgets everything when the program ends."""
    yield InMemorySaver()


def list_threads(limit: int = 20) -> list[tuple[str, int]]:
    """Thread ids with their number of checkpoints, most recent first."""
    with psycopg.connect(settings.database_url, options="-c search_path=memory") as conn:
        return conn.execute(
            "SELECT thread_id, count(*) FROM checkpoints GROUP BY thread_id "
            "ORDER BY max(checkpoint_id) DESC LIMIT %s", (limit,)).fetchall()
