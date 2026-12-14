# On-Call and Escalation

## On-call
- One Data Platform engineer is on call each week (Monday 10:00 IST to Monday 10:00 IST).
- Pager alerts come from failed Step Functions executions and freshness checks.
- The on-call engineer owns triage for every failed job, then hands the fix to the owning team.

## Escalation path
| Problem area | Team | Channel |
|---|---|---|
| Ingest jobs, source files, partner schemas | Data Ingestion | #data-ingestion |
| Silver jobs, DQ rules, Iceberg maintenance | Data Platform | #data-platform |
| Gold jobs and metric logic | Analytics Engineering | #analytics-eng |
| IAM, S3 bucket policies, KMS, networking | Cloud Platform | #cloud-platform |
| External vendors and partners | Vendor Management | #vendor-mgmt |
| Business communication for P1 | Data Platform Lead → Finance BI Lead | #finance-data |

P1: page the owning team's on-call and post in #data-incidents within 15 minutes.

## Incident ticket template
Every failed job gets a ticket in the DATAOPS project with these fields:

- **Title:** `[P<severity>] <job_name> failed for <run_date>: <short cause>`
- **Severity:** P1–P4 (see `01-sla-and-severity.md`)
- **Job / Run ID / Run date / Attempt**
- **Symptom:** the error class and the key error line from the log
- **Suspected root cause:** one or two sentences
- **Evidence:** log lines, query results, recent changes
- **Business impact:** which tables, channels, regions or dashboards are affected, and whether gold is
  incomplete
- **Fix applied / proposed:** immediate fix and permanent fix separately
- **Backfill needed:** Yes / No, with the dates
- **Owner team**
- **Related tickets:** earlier incidents with the same cause

## Rules
- A ticket is required even when an automatic retry succeeded.
- Do not close a ticket until the permanent fix is done or a follow-up ticket exists.
- Messages to business stakeholders must be approved by the Data Platform Lead.
