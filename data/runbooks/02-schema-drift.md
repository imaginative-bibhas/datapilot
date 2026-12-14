# Runbook: Source Schema Drift

## Symptoms
- Glue job fails with `AnalysisException` and `[UNRESOLVED_COLUMN.WITH_SUGGESTION]` — a column the job
  selects no longer exists. The suggestion list usually shows the new name.
- Log line from `contracts.SchemaCheck` such as
  `Source schema differs from contract ... missing=[...] added=[...]`.
- Downstream jobs may still succeed, but the affected channel or table has **no rows** for that date.
  This is silent data loss — treat as P1 if it reaches gold.

## Typical causes
- A source team or external partner renamed, removed or added columns without notice.
- A new version of the export tool changed column names or types.

## Diagnosis
1. Open the failed run's log and note the `missing=` and `added=` lists.
2. Compare with the registered contract in `s3://shopnova-config/contracts/<source>/`.
3. Confirm with the source owner whether the change is permanent.
4. Check gold for the impacted dates: count orders by channel for the run_date.

## Fix
1. Create a new column mapping version in `s3://shopnova-config/mappings/` that maps the new column to the
   contract name (for example `order_timestamp -> order_ts`). Never edit an existing mapping version.
2. If new columns are useful, raise a contract change; Iceberg supports adding columns with
   `ALTER TABLE ... ADD COLUMN` without rewriting data.
3. Rerun the failed ingest for the same run_date, then rerun silver_orders and gold_fact_sales for that date.

## Backfill is mandatory
Fixing the mapping only fixes **future** runs. The business date that failed stays empty until it is
re-ingested. Check `ops.pipeline_runs`: if there is no SUCCEEDED attempt for the failed run_date, the
backfill has not been done.

## Prevention
- Data contracts with the partner, with 2 weeks' notice for breaking changes.
- Schema check runs before the select step and fails fast with a clear message.
- Completeness alert: zero rows for any channel for a day raises a P1.

## Owner
Data Ingestion team (#data-ingestion). Marketplace partner contact via the Vendor Management team.
