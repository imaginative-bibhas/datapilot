"""Hybrid retrieval: vector search + keyword search, merged with Reciprocal Rank Fusion (RRF).

Why both?
  * Vector search finds meaning: "job ran out of RAM" matches the OOM runbook.
  * Keyword search finds exact terms that embeddings blur: error codes like
    `CommitFailedException`, `UNRESOLVED_COLUMN`, table names, "G.2X".
RRF combines the two ranked lists without having to compare their very different scores:
    score(chunk) = sum over lists of 1 / (60 + rank in that list)
"""
from __future__ import annotations

from dataclasses import dataclass

from datapilot.db import connect, to_pgvector
from datapilot.llm import Usage, embed

RRF_K = 60

VECTOR_SQL = """
SELECT chunk_id, doc_id, section, content, 1 - (embedding <=> %(q)s::vector) AS similarity
FROM rag.chunks
ORDER BY embedding <=> %(q)s::vector
LIMIT %(n)s
"""

# Keyword search, step by step:
#  1. Normalise the question the same way as the tsv column (split identifiers, stem words).
#  2. Keep only *selective* words: ones that appear in at most 15% of chunks. Common words like
#     "fix", "job", "order" match everything and drown out rare, meaningful terms such as
#     "commitfailedexcept". This is a simple stand-in for the IDF part of BM25.
#  3. OR the remaining words together (a question rarely contains all of them) and rank matches.
KEYWORD_SQL = """
WITH terms AS (
    SELECT DISTINCT unnest(tsvector_to_array(
        to_tsvector('english', regexp_replace(%(text)s, '[._/:`=]', ' ', 'g')))) AS lexeme
),
total AS (SELECT count(*) AS n FROM rag.chunks),
selective AS (
    SELECT t.lexeme
    FROM terms t
    JOIN ts_stat('SELECT tsv FROM rag.chunks') s ON s.word = t.lexeme
    CROSS JOIN total
    WHERE s.ndoc <= GREATEST(3, total.n * 0.15)
),
q AS (
    SELECT to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS query
    FROM selective
)
SELECT c.chunk_id, c.doc_id, c.section, c.content, ts_rank_cd(c.tsv, q.query) AS rank
FROM rag.chunks c, q
WHERE q.query IS NOT NULL AND c.tsv @@ q.query
ORDER BY rank DESC
LIMIT %(n)s
"""


@dataclass
class RetrievedChunk:
    chunk_id: str
    doc_id: str
    section: str
    content: str
    similarity: float | None = None  # cosine similarity, 0..1 (vector list only)
    vector_rank: int | None = None
    keyword_rank: int | None = None
    rrf_score: float = 0.0


def fuse(vector_rows: list[tuple], keyword_rows: list[tuple], k: int) -> list[RetrievedChunk]:
    """Reciprocal Rank Fusion of the two ranked lists. Rows are (chunk_id, doc_id, section, content, score)."""
    merged: dict[str, RetrievedChunk] = {}
    for rank, (cid, doc, section, content, sim) in enumerate(vector_rows, start=1):
        hit = merged.setdefault(cid, RetrievedChunk(cid, doc, section, content))
        hit.similarity, hit.vector_rank = float(sim), rank
        hit.rrf_score += 1 / (RRF_K + rank)
    for rank, (cid, doc, section, content, _score) in enumerate(keyword_rows, start=1):
        hit = merged.setdefault(cid, RetrievedChunk(cid, doc, section, content))
        hit.keyword_rank = rank
        hit.rrf_score += 1 / (RRF_K + rank)
    return sorted(merged.values(), key=lambda h: h.rrf_score, reverse=True)[:k]


def vector_search(conn, query_vector: list[float], n: int) -> list[tuple]:
    return conn.execute(VECTOR_SQL, {"q": to_pgvector(query_vector), "n": n}).fetchall()


def keyword_search(conn, query: str, n: int) -> list[tuple]:
    return conn.execute(KEYWORD_SQL, {"text": query, "n": n}).fetchall()


def hybrid_search(query: str, k: int = 5, candidates: int = 20) -> tuple[list[RetrievedChunk], Usage]:
    """Return the top-k chunks for a question, plus the embedding cost."""
    vectors, usage = embed([query])
    with connect() as conn:
        vector_rows = vector_search(conn, vectors[0], candidates)
        keyword_rows = keyword_search(conn, query, candidates)
    return fuse(vector_rows, keyword_rows, k), usage
