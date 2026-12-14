# ShopNova Data Platform – Overview

## Purpose
The ShopNova data platform collects orders, customers and products from all sales channels and publishes
analytics-ready tables for Finance, Marketing and Category teams. Daily dashboards and the CFO revenue pack
are built from the gold layer.

## Architecture
- **Landing:** source systems drop files into `s3://shopnova-landing/` partitioned by business date (`dt=YYYY-MM-DD`).
- **Bronze:** AWS Glue ingest jobs copy landing files as-is into Apache Iceberg tables (`glue_catalog.bronze.*`).
  Every column is stored as string. Nothing is cleaned.
- **Silver:** Glue jobs type, deduplicate and validate the data. Rows that break a data-quality rule are
  written to `silver.dq_rejects` with the rule name.
- **Gold:** star schema for analytics: `fact_sales`, `dim_customer`, `dim_product`, `dim_date` and the
  pre-aggregated `agg_daily_sales`. Contact details (email, phone) never reach gold.
- **Catalog:** AWS Glue Data Catalog. Tables are Iceberg format v2 on `s3://shopnova-lake/`.
- **Orchestration:** AWS Step Functions state machine `shopnova-daily` starts at 02:00 IST.

## Daily jobs
| Job | Layer | Starts (IST) | Default workers | Owner team |
|---|---|---|---|---|
| ingest_customers | bronze | 02:00 | 2 x G.1X | Data Ingestion |
| ingest_products | bronze | 02:05 | 2 x G.1X | Data Ingestion |
| ingest_orders_web | bronze | 02:10 | 4 x G.1X | Data Ingestion |
| ingest_orders_app | bronze | 02:10 | 4 x G.1X | Data Ingestion |
| ingest_orders_marketplace | bronze | 02:15 | 3 x G.1X | Data Ingestion |
| silver_customers | silver | 03:00 | 2 x G.1X | Data Platform |
| silver_orders | silver | 03:20 | 6 x G.1X | Data Platform |
| gold_fact_sales | gold | 04:30 | 5 x G.1X | Analytics Engineering |

Maintenance job `iceberg_compaction_silver` (rewrite_data_files) runs at 03:30 IST on silver tables.

## Sources
- Web and Mobile App orders: order service events exported hourly to landing.
- Marketplace orders: daily file from the marketplace partner. Schema is owned by the partner and governed
  by the data contract `marketplace_orders` (current version tracked in `s3://shopnova-config/contracts/`).
- Customers: nightly CRM export (`crm/customers_export.csv`).
- Products: vendor catalogue file over SFTP, expected by 01:30 IST.

## Where to look when something breaks
1. Step Functions execution for the date, then the failed Glue job run.
2. Job run history: `ops.pipeline_runs` (one row per attempt, includes error_class and log_file).
3. Driver logs in CloudWatch (`/aws-glue/jobs/error`), exported to `data/logs` for failed runs.
4. Match the error to a runbook in this folder, then follow `09-oncall-and-escalation.md`.
