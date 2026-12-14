# Runbook: Missing or Late Source Files

## Symptoms
- `AnalysisException: [PATH_NOT_FOUND] Path does not exist: s3://shopnova-landing/<source>/dt=<date>`.
- The log shows the last partition that did arrive.

## Expected arrival times (IST)
| Source | Expected by | Delivery |
|---|---|---|
| Products (vendor catalogue) | 01:30 | Vendor SFTP, synced to S3 |
| Customers (CRM export) | 01:45 | CRM scheduled export |
| Marketplace orders | 01:50 | Partner SFTP |
| Web / App orders | continuous | Order service hourly export |

## Diagnosis
1. Check whether the file has arrived since the failure: list the `dt=` prefix in S3.
2. Check the SFTP sync log for the vendor.
3. If nothing arrived by 05:00 IST, contact the source owner.

## Fix
- **File arrived late:** rerun the failed job for the same run_date, then downstream jobs.
- **File not coming today:** products and customers change slowly, so gold may run on yesterday's
  snapshot. Record this in the ticket and tell #finance-data. Orders sources can never be skipped.

## Prevention
Add an S3 arrival sensor before the ingest step, waiting up to 2 hours, instead of failing at the
scheduled time.

## Owner
Data Ingestion team (#data-ingestion); vendor contact via Vendor Management.
