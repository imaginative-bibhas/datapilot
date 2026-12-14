-- GOLD: business-ready star schema. This is the ONLY layer the SQL Analyst agent can read.
-- Contact PII (email, phone) is deliberately left out of gold.

DROP TABLE IF EXISTS gold.agg_daily_sales, gold.fact_sales, gold.dim_customer,
                     gold.dim_product, gold.dim_date;

CREATE TABLE gold.dim_date AS
SELECT d::date                               AS date_key,
       extract(year FROM d)::int             AS year,
       extract(quarter FROM d)::int          AS quarter,
       'Q' || extract(quarter FROM d)        AS quarter_name,
       extract(month FROM d)::int            AS month,
       to_char(d, 'Mon')                     AS month_name,
       to_char(d, 'YYYY-MM')                 AS year_month,
       extract(isodow FROM d)::int           AS day_of_week,
       to_char(d, 'Dy')                      AS day_name,
       extract(isodow FROM d) IN (6, 7)      AS is_weekend,
       extract(month FROM d) IN (10, 11)     AS is_festive_season
FROM generate_series('2025-01-01'::date, '2026-12-31'::date, interval '1 day') AS d;
ALTER TABLE gold.dim_date ADD PRIMARY KEY (date_key);

CREATE TABLE gold.dim_customer AS
SELECT customer_id,
       first_name || ' ' || last_name AS customer_name,
       city, state, region, segment, signup_date
FROM silver.customers;
ALTER TABLE gold.dim_customer ADD PRIMARY KEY (customer_id);

CREATE TABLE gold.dim_product AS
SELECT product_id, product_name, category, sub_category, brand,
       unit_price AS list_price, unit_cost, is_active
FROM silver.products;
ALTER TABLE gold.dim_product ADD PRIMARY KEY (product_id);

CREATE TABLE gold.fact_sales AS
SELECT i.order_item_id,
       o.order_id,
       o.order_date,
       o.order_ts,
       o.customer_id,
       i.product_id,
       c.region,
       o.channel,
       o.payment_method,
       o.status,
       o.status IN ('DELIVERED', 'SHIPPED')                                   AS is_revenue,
       i.quantity,
       i.unit_price,
       i.discount_pct,
       round(i.quantity * i.unit_price, 2)                                     AS gross_amount,
       round(i.quantity * i.unit_price * i.discount_pct / 100, 2)              AS discount_amount,
       round(i.quantity * i.unit_price * (1 - i.discount_pct / 100), 2)        AS net_amount,
       round(i.quantity * p.unit_cost, 2)                                      AS cost_amount,
       round(i.quantity * i.unit_price * (1 - i.discount_pct / 100)
             - i.quantity * p.unit_cost, 2)                                    AS margin_amount
FROM silver.order_items i
JOIN silver.orders    o ON o.order_id = i.order_id
JOIN silver.customers c ON c.customer_id = o.customer_id
JOIN silver.products  p ON p.product_id = i.product_id;
ALTER TABLE gold.fact_sales ADD PRIMARY KEY (order_item_id);
CREATE INDEX ix_fact_sales_date ON gold.fact_sales (order_date);
CREATE INDEX ix_fact_sales_customer ON gold.fact_sales (customer_id);
CREATE INDEX ix_fact_sales_product ON gold.fact_sales (product_id);

CREATE TABLE gold.agg_daily_sales AS
SELECT f.order_date,
       f.region,
       f.channel,
       p.category,
       count(DISTINCT f.order_id)                                     AS orders,
       sum(f.quantity)                                                AS units,
       sum(f.net_amount) FILTER (WHERE f.is_revenue)                  AS net_revenue,
       sum(f.margin_amount) FILTER (WHERE f.is_revenue)               AS margin,
       count(DISTINCT f.order_id) FILTER (WHERE f.status = 'RETURNED')  AS returned_orders,
       count(DISTINCT f.order_id) FILTER (WHERE f.status = 'CANCELLED') AS cancelled_orders
FROM gold.fact_sales f
JOIN gold.dim_product p ON p.product_id = f.product_id
GROUP BY f.order_date, f.region, f.channel, p.category;
CREATE INDEX ix_agg_daily_sales_date ON gold.agg_daily_sales (order_date);

GRANT USAGE ON SCHEMA gold TO agent_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA gold TO agent_reader;
