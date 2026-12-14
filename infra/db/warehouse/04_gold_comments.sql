-- Business descriptions stored in the database catalog.
-- In Phase 3 the SQL Analyst agent reads these (schema RAG) to pick the right tables and
-- columns. Good comments = better SQL. This is the "metadata matters" lesson.

COMMENT ON TABLE gold.fact_sales IS
'Sales at order-line grain (one row per product in an order). Main table for revenue, margin, units, discounts, returns and cancellations. Revenue = SUM(net_amount) WHERE is_revenue.';
COMMENT ON COLUMN gold.fact_sales.order_item_id  IS 'Unique order line id';
COMMENT ON COLUMN gold.fact_sales.order_id       IS 'Order id; one order can have several lines. Use COUNT(DISTINCT order_id) for order counts';
COMMENT ON COLUMN gold.fact_sales.order_date     IS 'Date the order was placed (IST). Join to dim_date.date_key';
COMMENT ON COLUMN gold.fact_sales.order_ts       IS 'Timestamp the order was placed (IST)';
COMMENT ON COLUMN gold.fact_sales.customer_id    IS 'Customer id; join to dim_customer';
COMMENT ON COLUMN gold.fact_sales.product_id     IS 'Product id; join to dim_product';
COMMENT ON COLUMN gold.fact_sales.region         IS 'Customer sales region: North, South, East, West';
COMMENT ON COLUMN gold.fact_sales.channel        IS 'Sales channel: Web, Mobile App, Marketplace, Store';
COMMENT ON COLUMN gold.fact_sales.payment_method IS 'UPI, Card, COD, NetBanking, Wallet';
COMMENT ON COLUMN gold.fact_sales.status         IS 'Order status: DELIVERED, SHIPPED, CANCELLED, RETURNED';
COMMENT ON COLUMN gold.fact_sales.is_revenue     IS 'TRUE when status is DELIVERED or SHIPPED. Always filter on this for revenue and margin';
COMMENT ON COLUMN gold.fact_sales.quantity       IS 'Units sold on this line';
COMMENT ON COLUMN gold.fact_sales.unit_price     IS 'Price per unit in INR before discount';
COMMENT ON COLUMN gold.fact_sales.discount_pct   IS 'Discount percentage applied to the line (0-25)';
COMMENT ON COLUMN gold.fact_sales.gross_amount   IS 'quantity * unit_price, INR, before discount';
COMMENT ON COLUMN gold.fact_sales.discount_amount IS 'Discount given, INR';
COMMENT ON COLUMN gold.fact_sales.net_amount     IS 'Amount after discount, INR. This is the revenue measure';
COMMENT ON COLUMN gold.fact_sales.cost_amount    IS 'Cost of goods sold, INR';
COMMENT ON COLUMN gold.fact_sales.margin_amount  IS 'net_amount - cost_amount, INR';

COMMENT ON TABLE gold.dim_customer IS 'One row per customer. Contact details (email, phone) are intentionally excluded.';
COMMENT ON COLUMN gold.dim_customer.customer_name IS 'Customer full name';
COMMENT ON COLUMN gold.dim_customer.city    IS 'Customer city';
COMMENT ON COLUMN gold.dim_customer.state   IS 'Indian state';
COMMENT ON COLUMN gold.dim_customer.region  IS 'Sales region: North, South, East, West';
COMMENT ON COLUMN gold.dim_customer.segment IS 'Customer segment: Regular, Premium, Corporate';
COMMENT ON COLUMN gold.dim_customer.signup_date IS 'Date the customer registered';

COMMENT ON TABLE gold.dim_product IS 'One row per product in the catalogue.';
COMMENT ON COLUMN gold.dim_product.product_name IS 'Product display name';
COMMENT ON COLUMN gold.dim_product.category     IS 'Electronics, Fashion, Home & Kitchen, Beauty, Grocery, Sports';
COMMENT ON COLUMN gold.dim_product.sub_category IS 'Sub-category within category, e.g. Mobiles, Footwear';
COMMENT ON COLUMN gold.dim_product.brand        IS 'Brand name';
COMMENT ON COLUMN gold.dim_product.list_price   IS 'Current catalogue price per unit, INR';
COMMENT ON COLUMN gold.dim_product.unit_cost    IS 'Cost per unit, INR';
COMMENT ON COLUMN gold.dim_product.is_active    IS 'FALSE if the product is discontinued';

COMMENT ON TABLE gold.dim_date IS 'Calendar 2025-2026. Use for year/quarter/month/weekday grouping and festive-season analysis.';
COMMENT ON COLUMN gold.dim_date.date_key          IS 'Calendar date; join to fact_sales.order_date';
COMMENT ON COLUMN gold.dim_date.year_month        IS 'YYYY-MM, convenient for monthly trends';
COMMENT ON COLUMN gold.dim_date.day_of_week       IS 'ISO day number, 1 = Monday, 7 = Sunday';
COMMENT ON COLUMN gold.dim_date.is_festive_season IS 'TRUE for October and November (Diwali season)';

COMMENT ON TABLE gold.agg_daily_sales IS
'Pre-aggregated daily sales by region, channel and product category. Prefer this for daily/monthly trend questions; use fact_sales for customer- or product-level detail.';
COMMENT ON COLUMN gold.agg_daily_sales.orders      IS 'Distinct orders (all statuses)';
COMMENT ON COLUMN gold.agg_daily_sales.units       IS 'Units (all statuses)';
COMMENT ON COLUMN gold.agg_daily_sales.net_revenue IS 'Revenue in INR (DELIVERED and SHIPPED only)';
COMMENT ON COLUMN gold.agg_daily_sales.margin      IS 'Margin in INR (DELIVERED and SHIPPED only)';
