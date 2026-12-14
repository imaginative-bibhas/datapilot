"""Database helpers shared by all modules."""
from __future__ import annotations

from collections.abc import Sequence

import psycopg

from datapilot.config import settings


def connect(url: str | None = None, **kwargs) -> psycopg.Connection:
    """Open a connection. Defaults to the admin URL; agents that only read gold use AGENT_READER_URL."""
    url = url or settings.database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not set - check your .env file")
    return psycopg.connect(url, **kwargs)


def to_pgvector(vector: Sequence[float]) -> str:
    """Format a Python list as a pgvector literal, e.g. '[0.12,-0.03,...]'.

    Passed as a parameter and cast with ::vector in SQL, so no extra Python package is needed.
    """
    return "[" + ",".join(f"{x:.7f}" for x in vector) + "]"
