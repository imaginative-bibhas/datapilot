# Runbook: Iceberg Commit Conflict

## Symptoms
- `org.apache.iceberg.exceptions.CommitFailedException: Cannot commit ... because base metadata location
  ... is not same as the current Glue location`.
- Log warning about a concurrent operation, often the compaction job `iceberg_compaction_silver`.

## Why it happens
Iceberg uses optimistic concurrency. Two writers start from the same table snapshot; the first to commit
wins and the second must retry against the new snapshot. With `commit.retry.num-retries=0` the second
writer fails immediately instead of retrying.

## Impact
Usually low. The Step Functions workflow retries the job once automatically. If the retry succeeds, the
incident is P3 and needs a ticket only to remove the root cause.

## Fix
1. If the automatic retry succeeded, no rerun is needed. Confirm a SUCCEEDED attempt in `ops.pipeline_runs`.
2. If it did not, rerun the job after the compaction job finishes.

## Permanent fix
- Set table properties so writers retry:
  `ALTER TABLE glue_catalog.silver.orders SET TBLPROPERTIES ('commit.retry.num-retries'='5', 'commit.retry.min-wait-ms'='1000');`
- Move `iceberg_compaction_silver` out of the silver write window (for example to 06:30 IST, after gold).

## Owner
Data Platform (#data-platform).
