"""Incremental ingestion: markdown files -> chunks -> embeddings -> rag.documents / rag.chunks.

Like CDC in a data pipeline: a file is re-embedded only when its content hash changed, and
documents whose file was deleted are removed. Re-running costs nothing if nothing changed.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from datapilot.config import ROOT, settings
from datapilot.db import connect, to_pgvector
from datapilot.llm import Usage, embed
from datapilot.rag.chunker import chunk_markdown

SCHEMA_SQL = ROOT / "infra" / "db" / "rag" / "01_rag_schema.sql"


@dataclass
class IngestReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    chunks_written: int = 0
    usage: Usage = field(default_factory=Usage)


def ensure_schema(conn) -> None:
    conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))


def ingest_folder(folder: Path | None = None, force: bool = False, embed_fn=embed) -> IngestReport:
    folder = folder or settings.runbooks_dir
    report = IngestReport()
    files = sorted(folder.glob("*.md"))
    if not files:
        raise FileNotFoundError(f"No .md files in {folder}")

    with connect(autocommit=True) as conn:
        ensure_schema(conn)
        known = dict(conn.execute("SELECT doc_id, content_hash FROM rag.documents").fetchall())

        for path in files:
            text = path.read_text(encoding="utf-8")
            doc_id = path.name
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            if not force and known.get(doc_id) == digest:
                report.unchanged.append(doc_id)
                continue

            title, chunks = chunk_markdown(text, doc_id)
            vectors, usage = embed_fn([c.embed_text for c in chunks])
            report.usage = report.usage + usage

            with conn.transaction():  # replace the document atomically
                conn.execute("DELETE FROM rag.documents WHERE doc_id = %s", (doc_id,))
                conn.execute(
                    "INSERT INTO rag.documents (doc_id, title, source_path, content_hash) VALUES (%s, %s, %s, %s)",
                    (doc_id, title, str(path.relative_to(ROOT)).replace("\\", "/"), digest))
                with conn.cursor() as cur:
                    cur.executemany(
                        """INSERT INTO rag.chunks (chunk_id, doc_id, chunk_index, section, content,
                                                   token_estimate, embedding)
                           VALUES (%s, %s, %s, %s, %s, %s, %s::vector)""",
                        [(c.chunk_id, c.doc_id, c.chunk_index, c.section, c.content,
                          c.token_estimate, to_pgvector(v)) for c, v in zip(chunks, vectors)])
            report.chunks_written += len(chunks)
            (report.updated if doc_id in known else report.added).append(doc_id)

        current = {p.name for p in files}
        for doc_id in sorted(set(known) - current):
            conn.execute("DELETE FROM rag.documents WHERE doc_id = %s", (doc_id,))
            report.removed.append(doc_id)
    return report
