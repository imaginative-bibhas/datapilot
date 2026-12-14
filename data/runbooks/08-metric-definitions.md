# Business Metric Definitions (Gold Layer)

These definitions are agreed with Finance. Dashboards, reports and anyone answering a business question
must use them.

| Metric | Definition | SQL |
|---|---|---|
| Revenue (net revenue) | Sales after discount for orders that were delivered or are in transit | `SUM(net_amount) WHERE is_revenue` |
| Gross sales | Sales before discount, same status filter | `SUM(gross_amount) WHERE is_revenue` |
| Discount | Value of discounts given | `SUM(discount_amount) WHERE is_revenue` |
| Margin | Revenue minus cost of goods | `SUM(margin_amount) WHERE is_revenue` |
| Margin % | Margin as a share of revenue | `SUM(margin_amount) / SUM(net_amount)`, both `WHERE is_revenue` |
| Orders | Count of distinct orders, all statuses | `COUNT(DISTINCT order_id)` |
| Units | Items sold | `SUM(quantity) WHERE is_revenue` |
| Average order value (AOV) | Revenue per revenue-order | `SUM(net_amount) / COUNT(DISTINCT order_id)`, both `WHERE is_revenue` |
| Return rate | Share of orders returned | returned orders / all orders that were delivered or returned |
| Cancellation rate | Share of orders cancelled | cancelled orders / all orders |
| Active customers | Customers with at least one revenue order in the period | `COUNT(DISTINCT customer_id) WHERE is_revenue` |

## Rules
- `is_revenue` is TRUE only for status DELIVERED or SHIPPED. Cancelled and returned orders are never revenue.
- All amounts are in Indian Rupees (INR). Report large values in lakh (1 lakh = 100,000) or crore
  (1 crore = 10,000,000) when talking to the business.
- Dates are order dates in IST. "Last quarter" means the last completed calendar quarter.
- The festive season is October and November. Compare festive performance year-on-year, not
  month-on-month.
- `fact_sales` is at order-line grain: never `COUNT(*)` to count orders.
- Before reporting a sharp drop for one channel or region on one day, check `ops.pipeline_runs` for a
  failed ingest that day (see `01-sla-and-severity.md`).
