"""Central settings, read once from .env. Import `settings` everywhere instead of os.getenv."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "")
    agent_reader_url: str = os.getenv("AGENT_READER_URL", "")
    # Phase 5: least-privilege role that can only INSERT tickets and audit rows
    agent_writer_url: str = os.getenv(
        "AGENT_WRITER_URL", "postgresql://agent_writer:agent_writer_local@localhost:5432/datapilot")
    llm_fast_model: str = os.getenv("LLM_FAST_MODEL", "openai/gpt-4o-mini")
    llm_smart_model: str = os.getenv("LLM_SMART_MODEL", "openai/gpt-4o")
    claude_model: str = os.getenv("CLAUDE_MODEL", "anthropic/claude-haiku-5-5")
    embedding_model: str = os.getenv("EMBEDDING_MODEL", "openai/text-embedding-3-small")
    embedding_dim: int = int(os.getenv("EMBEDDING_DIM", "1536"))
    # Below this cosine similarity (and with no keyword match) the Knowledge agent
    # answers "I don't know" without calling the LLM. Tune it with scripts/ask.py --debug.
    rag_min_similarity: float = float(os.getenv("RAG_MIN_SIMILARITY", "0.25"))
    runbooks_dir: Path = ROOT / "data" / "runbooks"
    # Phase 6: API + UI
    app_secret_key: str = os.getenv("APP_SECRET_KEY", "")      # signs login tokens (JWT)
    token_ttl_minutes: int = int(os.getenv("TOKEN_TTL_MINUTES", "480"))
    api_url: str = os.getenv("DATAPILOT_API_URL", "http://localhost:8080")


settings = Settings()
