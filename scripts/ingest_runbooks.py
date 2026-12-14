"""Phase 2: load the runbooks into the RAG store (rag.documents + rag.chunks).

Run:  uv run python scripts/ingest_runbooks.py           # only new or changed files
      uv run python scripts/ingest_runbooks.py --force   # re-embed everything
      uv run python scripts/ingest_runbooks.py --preview # show chunks, no API calls
"""
from __future__ import annotations

import argparse

from datapilot.config import settings
from datapilot.rag.chunker import chunk_markdown
from datapilot.rag.ingest import ingest_folder


def preview() -> None:
    total = 0
    for path in sorted(settings.runbooks_dir.glob("*.md")):
        _title, chunks = chunk_markdown(path.read_text(encoding="utf-8"), path.name)
        total += len(chunks)
        print(f"\n{path.name}  ({len(chunks)} chunks)")
        for c in chunks:
            print(f"  #{c.chunk_index:<2} ~{c.token_estimate:>4} tokens  {c.section}")
    print(f"\nTotal: {total} chunks")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true", help="re-embed every file")
    parser.add_argument("--preview", action="store_true", help="print chunks without embedding")
    args = parser.parse_args()

    if args.preview:
        preview()
        return

    print(f"Ingesting {settings.runbooks_dir} with {settings.embedding_model} ...")
    r = ingest_folder(force=args.force)
    print(f"  added     : {len(r.added):>3}  {', '.join(r.added)}")
    print(f"  updated   : {len(r.updated):>3}  {', '.join(r.updated)}")
    print(f"  unchanged : {len(r.unchanged):>3}")
    print(f"  removed   : {len(r.removed):>3}  {', '.join(r.removed)}")
    print(f"  chunks written: {r.chunks_written}")
    print(f"  embedding cost: {r.usage}")


if __name__ == "__main__":
    main()
