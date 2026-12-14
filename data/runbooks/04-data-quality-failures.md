# Runbook: Data Quality (DQ) Gate Failures

## How the DQ gate works
Each silver job runs a ruleset before publishing. Rules are **blocking** or **warning**.
If a blocking rule fails above its threshold, the job stops and does not publish, so silver and gold keep
yesterday's data. Failed rows are always written to `silver.dq_rejects` with the rule name and the raw record.

## Core rules and thresholds
| Table | Rule | Type | Threshold |
|---|---|---|---|
| customers | not_null(customer_id) | blocking | 0.50% |
| customers | unique(customer_id) | blocking | 0% |
| customers | valid_email_format | warning | 1.00% |
| orders | not_null(customer_id) | blocking | 1.00% |
| orders | customer exists in customers | warning | 0.50% |
| order_items | quantity > 0 | warning | 0.50% |
| order_items | product exists in products | warning | 0.50% |

Rows below the threshold are quarantined and the job continues.

## Symptoms
- `DataQualityException` in `ops.pipeline_runs`.
- Log lines from `dq.RulesetRunner` with `-> FAIL (blocking)` and from `dq.Gate`.

## Diagnosis
1. Find which rule failed and its percentage in the log.
2. Query the rejects:
   `SELECT rule, count(*) FROM silver.dq_rejects WHERE source_table = '<table>' GROUP BY rule;`
3. Look at a sample of `raw_record` to find the pattern (one source file, one lead source, one channel).

## Fix
- **Source problem** (for example the CRM export leaving IDs blank for one lead source): ask the source owner
  to re-send a corrected file, then rerun the silver job.
- **Rule too strict** for a known, accepted business change: change the threshold only with approval from
  the data owner, and record the decision in the ticket.
- Never disable a blocking rule to make a job pass.

## Owner
Data Platform (#data-platform). CRM data owner: CRM Operations team.
