# Runbook: Spark Executor Out of Memory (OOM)

## Symptoms
- `ExecutorLostFailure ... Container killed by YARN for exceeding memory limits`
- `Job aborted due to stage failure: Task N in stage M failed 4 times`
- A warning that one task is running many times longer than the median with a much larger shuffle read.
  That is **data skew**: one key holds far more rows than others.

## Common causes on this platform
1. **Skewed join keys** in `gold_fact_sales` — a few customer_ids (bulk corporate buyers, marketplace guest
   accounts) carry huge volumes.
2. **AQE disabled** (`spark.sql.adaptive.enabled=false`), so Spark cannot split skewed partitions.
3. **Festive season volume** (October–November) — data volume can be 1.5–2x normal.
4. Workers too small: G.1X has 16 GB memory per worker, G.2X has 32 GB.

## Immediate fix (to meet today's SLA)
Rerun the job with bigger workers: `--worker-type G.2X --number-of-workers 10`.
This is a **temporary** fix. If only the rerun is changed, the next scheduled run uses the default
G.1X x 5 again and the failure comes back.

## Permanent fix
1. Enable AQE and skew-join handling in the job configuration:
   - `spark.sql.adaptive.enabled=true`
   - `spark.sql.adaptive.skewJoin.enabled=true`
2. Broadcast small dimensions (`customers`, `products`) instead of sort-merge joins.
3. If skew remains, salt the hot keys before the join.
4. Update the default worker settings in the job definition (infrastructure code), not just the rerun.
5. Add a pre-festive capacity review to the October checklist.

## How to confirm it is recurring
Query `ops.pipeline_runs` for the job with `error_class = 'SparkException'`. Two or more OOM failures in
30 days means the permanent fix is overdue — raise priority by one level.

## Owner
Analytics Engineering (#analytics-eng) for gold jobs; Data Platform (#data-platform) for silver jobs.
