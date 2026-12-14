# SLAs, Data Freshness and Incident Severity

## Freshness SLAs (IST)
| Layer | Ready by | Consumers |
|---|---|---|
| Bronze | 03:00 | Data Platform jobs only |
| Silver | 04:15 | Data science, ad-hoc analysis |
| Gold | 06:00 | Finance dashboards, CFO revenue pack (sent 08:00), Marketing |

Gold is "ready" when `gold_fact_sales` has a SUCCEEDED attempt for the previous business date.
A gold table refreshed on time but missing a source (for example one channel) is **not** meeting SLA:
completeness counts as much as timeliness.

## Severity levels
| Severity | Definition | Response |
|---|---|---|
| P1 | Gold not ready by 06:00, or revenue in gold wrong or incomplete for any channel or region | Page on-call immediately, update #data-incidents every 30 min |
| P2 | Silver late or failed but gold SLA still achievable; DQ gate failure on a core table | On-call fixes within business hours same day |
| P3 | A non-core table delayed; a failed job that succeeded on automatic retry | Ticket, fix within 3 working days |
| P4 | Cosmetic, documentation, improvement ideas | Backlog |

## Completeness rules
- Every sales channel (Web, Mobile App, Marketplace, Store) should have orders every day. A channel with zero
  orders for a full day almost always means a failed or partial ingest, not real business behaviour.
- A day-on-day revenue drop of more than 40% for one channel or region must be checked against
  `ops.pipeline_runs` before it is reported to the business.

## Backfill policy
Any business date that was published incomplete must be backfilled within 2 working days and the Finance
team informed via #finance-data with the corrected figures.
