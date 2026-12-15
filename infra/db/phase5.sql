-- Phase 5: mock ticketing system + audit trail, and a least-privilege WRITE role for the agent.
-- Safe to re-run.

CREATE TABLE IF NOT EXISTS ops.incident_tickets (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ticket_key      text GENERATED ALWAYS AS ('DATAOPS-' || (1000 + id)) STORED UNIQUE,
    dedup_key       text NOT NULL UNIQUE,        -- job|run_date|error_class: one ticket per incident
    title           text NOT NULL,
    severity        text NOT NULL CHECK (severity IN ('P1', 'P2', 'P3', 'P4')),
    job_name        text NOT NULL,
    run_id          text NOT NULL,
    run_date        date NOT NULL,
    owner_team      text,
    status          text NOT NULL DEFAULT 'OPEN',
    body            jsonb NOT NULL,              -- the full approved ticket
    drafted_by      text NOT NULL,               -- which agent/model drafted it
    approved_by     text NOT NULL,               -- the human who approved it
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ops.agent_actions (    -- append-only audit log of agent decisions
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    thread_id       text NOT NULL,
    action          text NOT NULL,               -- ticket_created / ticket_duplicate / ticket_rejected
    actor           text NOT NULL,
    payload         jsonb NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- agent_writer: can ONLY add tickets and audit rows. No UPDATE/DELETE, no access to gold/silver/bronze.
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'agent_writer') THEN
    CREATE ROLE agent_writer LOGIN PASSWORD 'agent_writer_local';
  END IF;
END $$;
GRANT USAGE ON SCHEMA ops TO agent_writer;
GRANT SELECT, INSERT ON ops.incident_tickets, ops.agent_actions TO agent_writer;

-- agent_reader may see tickets (to report "a ticket already exists") but not change them.
GRANT SELECT ON ops.incident_tickets TO agent_reader;
