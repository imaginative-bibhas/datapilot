-- RAG store for the Knowledge agent. Created if missing, never dropped: ingestion is incremental.
-- The vector size (1536) must match EMBEDDING_DIM / the embedding model in .env.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS rag.documents (
    doc_id        text PRIMARY KEY,              -- file name, e.g. 03-spark-out-of-memory.md
    title         text NOT NULL,                 -- first "# " heading
    source_path   text NOT NULL,
    content_hash  text NOT NULL,                 -- sha256 of the file; unchanged files are skipped
    ingested_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS rag.chunks (
    chunk_id       text PRIMARY KEY,             -- <doc_id>#<n>
    doc_id         text NOT NULL REFERENCES rag.documents (doc_id) ON DELETE CASCADE,
    chunk_index    int  NOT NULL,
    section        text NOT NULL,                -- heading path: "Doc title > Section"
    content        text NOT NULL,                -- the text given to the LLM
    token_estimate int  NOT NULL,
    embedding      vector(1536) NOT NULL,
    -- Keyword search column, maintained by Postgres automatically. Dots, underscores, slashes,
    -- colons and backticks become spaces so identifiers like
    -- org.apache.iceberg.exceptions.CommitFailedException are searchable word by word.
    tsv            tsvector GENERATED ALWAYS AS (
                       to_tsvector('english', regexp_replace(section || ' ' || content, '[._/:`=]', ' ', 'g'))
                   ) STORED
);

-- HNSW = approximate nearest-neighbour index for fast vector search (cosine distance)
CREATE INDEX IF NOT EXISTS ix_chunks_embedding ON rag.chunks USING hnsw (embedding vector_cosine_ops);
-- GIN = inverted index for full-text keyword search
CREATE INDEX IF NOT EXISTS ix_chunks_tsv ON rag.chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS ix_chunks_doc ON rag.chunks (doc_id);
