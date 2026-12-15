-- OPS: pipeline run history the Ops Triage agent will query (filled by scripts/loggen.py).
DROP TABLE IF EXISTS ops.pipeline_runs;

CREATE TABLE ops.pipeline_runs (
    run_id          text PRIMARY KEY,
    job_name        text NOT NULL,
    layer           text NOT NULL,          -- bronze / silver / gold
    run_date        date NOT NULL,          -- business date being processed
    attempt         int  NOT NULL,
    started_at      timestamptz NOT NULL,
    ended_at        timestamptz NOT NULL,
    status          text NOT NULL,          -- SUCCEEDED / FAILED
    worker_type     text,
    num_workers     int,
    records_read    bigint,
    records_written bigint,
    error_class     text,
    error_message   text,
    log_file        text                    -- path under data/logs, NULL if not exported
);
CREATE INDEX ix_pipeline_runs_date ON ops.pipeline_runs (run_date, job_name);

-- Phase 4: read access for the Ops tools (fixed, parameterised queries only)
GRANT USAGE ON SCHEMA ops TO agent_reader;
GRANT SELECT ON ops.pipeline_runs TO agent_reader;

COMMENT ON TABLE ops.pipeline_runs IS
'AWS Glue job run history for the ShopNova data platform. One row per attempt. Times are IST.';
