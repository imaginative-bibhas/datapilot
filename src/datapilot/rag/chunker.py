"""Heading-aware markdown chunker.

Why not fixed-size chunks? Runbooks are organised by headings ("Symptoms", "Fix", ...). Splitting on
headings keeps each answer-sized idea together. Each chunk also carries its document title and
section name ("contextual chunk header"), so a chunk that just says "Rerun with bigger workers"
still says *which* runbook it belongs to - for the embedding and for the LLM.

Rules:
  * "# " is the document title; "## " and "### " start new sections.
  * A section longer than max_chars is split on blank lines (paragraphs, lists, tables stay whole),
    with the last block repeated at the start of the next chunk (overlap).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

HEADING = re.compile(r"^(#{1,3})\s+(.*\S)\s*$")


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    chunk_index: int
    title: str
    section: str
    content: str

    @property
    def embed_text(self) -> str:
        """What gets embedded: header + body."""
        return f"Document: {self.title}\nSection: {self.section}\n\n{self.content}"

    @property
    def token_estimate(self) -> int:
        return max(1, len(self.embed_text) // 4)  # ~4 characters per token for English


def _blocks(text: str) -> list[str]:
    return [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]


def _split_long(body: str, max_chars: int) -> list[str]:
    if len(body) <= max_chars:
        return [body]
    parts, current = [], []
    for block in _blocks(body):
        if current and len("\n\n".join(current + [block])) > max_chars:
            parts.append("\n\n".join(current))
            overlap = current[-1] if len(current[-1]) < max_chars // 3 else None
            current = [overlap] if overlap else []
        current.append(block)
    if current:
        parts.append("\n\n".join(current))
    return parts


def chunk_markdown(text: str, doc_id: str, max_chars: int = 1500) -> tuple[str, list[Chunk]]:
    """Split one markdown document. Returns (title, chunks)."""
    title = doc_id
    sections: list[tuple[str, list[str]]] = []
    current_h2: str | None = None
    current_name = ""
    lines: list[str] = []

    def flush():
        if any(line.strip() for line in lines):
            sections.append((current_name, list(lines)))

    for line in text.splitlines():
        m = HEADING.match(line)
        if not m:
            lines.append(line)
            continue
        level, heading = len(m.group(1)), m.group(2)
        if level == 1:
            flush()
            title, current_name, current_h2, lines = heading, "", None, []
            continue
        flush()
        lines = []
        if level == 2:
            current_h2 = heading
            current_name = heading
        else:
            current_name = f"{current_h2} > {heading}" if current_h2 else heading
    flush()

    chunks: list[Chunk] = []
    for name, body_lines in sections:
        section = f"{title} > {name}" if name else title
        for part in _split_long("\n".join(body_lines).strip(), max_chars):
            idx = len(chunks)
            chunks.append(Chunk(f"{doc_id}#{idx}", doc_id, idx, title, section, part))
    return title, chunks
