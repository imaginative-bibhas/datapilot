-- Phase 4 database setup. Safe to re-run.

-- Conversation memory: LangGraph checkpoint tables live in their own schema.
CREATE SCHEMA IF NOT EXISTS memory;

-- The Ops tools read pipeline history through FIXED, parameterised queries (not LLM-written SQL),
-- so agent_reader may read this one table. It still cannot read silver/bronze or write anything.
GRANT USAGE ON SCHEMA ops TO agent_reader;
GRANT SELECT ON ops.pipeline_runs TO agent_reader;
