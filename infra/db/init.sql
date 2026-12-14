-- Runs once, on first container start (empty volume).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA IF NOT EXISTS bronze;  -- raw landed data
CREATE SCHEMA IF NOT EXISTS silver;  -- cleaned / conformed
CREATE SCHEMA IF NOT EXISTS gold;    -- business-ready marts the SQL agent queries
CREATE SCHEMA IF NOT EXISTS rag;     -- document chunks + embeddings
CREATE SCHEMA IF NOT EXISTS ops;     -- agent checkpoints, tickets, audit log

-- Read-only role the SQL Analyst agent will use (guardrail from day one).
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_reader') THEN
    CREATE ROLE agent_reader LOGIN PASSWORD 'agent_reader_local';
  END IF;
END $$;
GRANT USAGE ON SCHEMA gold TO agent_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA gold GRANT SELECT ON TABLES TO agent_reader;
