-- SILVER: typed, deduplicated, standardised. Bad rows go to silver.dq_rejects with a reason
-- instead of being silently dropped.

DROP TABLE IF EXISTS silver.order_items, silver.orders, silver.products,
                     silver.customers, silver.dq_rejects;

CREATE TABLE silver.dq_rejects (
    source_table text NOT NULL,
    record_id    text,
    rule         text NOT NULL,
    raw_record   jsonb NOT NULL,
    rejected_at  timestamptz NOT NULL DEFAULT now()
);

------------------------------------------------------------------ customers
INSERT INTO silver.dq_rejects (source_table, record_id, rule, raw_record)
SELECT 'bronze.customers_raw', NULL, 'null_primary_key', to_jsonb(c)
FROM bronze.customers_raw c
WHERE NULLIF(trim(customer_id), '') IS NULL;

CREATE TABLE silver.customers AS
WITH city_region AS (            -- fills a missing region from the customer's city
    SELECT trim(city) AS city, max(NULLIF(trim(region), '')) AS region
    FROM bronze.customers_raw GROUP BY trim(city)
),
latest AS (                      -- keeps the most recently ingested version of each customer
    SELECT c.*, row_number() OVER (PARTITION BY trim(customer_id)
                                   ORDER BY _ingest_ts::timestamp DESC) AS rn
    FROM bronze.customers_raw c
    WHERE NULLIF(trim(customer_id), '') IS NOT NULL
)
SELECT trim(l.customer_id)                           AS customer_id,
       trim(l.first_name)                            AS first_name,
       trim(l.last_name)                             AS last_name,
       lower(trim(l.email))                          AS email,
       trim(l.phone)                                 AS phone,
       trim(l.city)                                  AS city,
       trim(l.state)                                 AS state,
       COALESCE(NULLIF(trim(l.region), ''), cr.region) AS region,
       trim(l.segment)                               AS segment,
       CASE WHEN l.signup_date ~ '^\d{4}-\d{2}-\d{2}$' THEN l.signup_date::date
            WHEN l.signup_date ~ '^\d{2}/\d{2}/\d{4}$' THEN to_date(l.signup_date, 'DD/MM/YYYY')
       END                                           AS signup_date,
       l._ingest_ts::timestamp                       AS ingested_at
FROM latest l
LEFT JOIN city_region cr ON cr.city = trim(l.city)
WHERE l.rn = 1;
ALTER TABLE silver.customers ADD PRIMARY KEY (customer_id);

------------------------------------------------------------------ products
CREATE TABLE silver.products AS
SELECT trim(product_id)                                            AS product_id,
       trim(product_name)                                          AS product_name,
       initcap(trim(category))                                     AS category,
       trim(sub_category)                                          AS sub_category,
       trim(brand)                                                 AS brand,
       regexp_replace(unit_price, '[^0-9.]', '', 'g')::numeric(12,2) AS unit_price,
       unit_cost::numeric(12,2)                                    AS unit_cost,
       (trim(is_active) = 'Y')                                     AS is_active
FROM bronze.products_raw;
ALTER TABLE silver.products ADD PRIMARY KEY (product_id);

------------------------------------------------------------------ orders
INSERT INTO silver.dq_rejects (source_table, record_id, rule, raw_record)
SELECT 'bronze.orders_raw', o.order_id,
       CASE WHEN NULLIF(trim(o.customer_id), '') IS NULL THEN 'null_customer_id'
            ELSE 'unknown_customer_id' END,
       to_jsonb(o)
FROM bronze.orders_raw o
LEFT JOIN silver.customers c ON c.customer_id = trim(o.customer_id)
WHERE c.customer_id IS NULL;

CREATE TABLE silver.orders AS
WITH latest AS (
    SELECT o.*, row_number() OVER (PARTITION BY trim(order_id)
                                   ORDER BY _ingest_ts::timestamp DESC) AS rn
    FROM bronze.orders_raw o
)
SELECT trim(l.order_id)                                   AS order_id,
       trim(l.customer_id)                                AS customer_id,
       CASE WHEN l.order_ts ~ '^\d{4}/' THEN to_timestamp(l.order_ts, 'YYYY/MM/DD HH24:MI')::timestamp
            ELSE l.order_ts::timestamp END                AS order_ts,
       trim(l.channel)                                    AS channel,
       upper(trim(l.status))                              AS status,
       trim(l.payment_method)                             AS payment_method,
       l._ingest_ts::timestamp                            AS ingested_at
FROM latest l
JOIN silver.customers c ON c.customer_id = trim(l.customer_id)
WHERE l.rn = 1;
ALTER TABLE silver.orders ADD PRIMARY KEY (order_id);
ALTER TABLE silver.orders ADD COLUMN order_date date;
UPDATE silver.orders SET order_date = order_ts::date;

------------------------------------------------------------------ order items
INSERT INTO silver.dq_rejects (source_table, record_id, rule, raw_record)
SELECT 'bronze.order_items_raw', i.order_item_id,
       CASE WHEN o.order_id IS NULL THEN 'parent_order_rejected'
            WHEN p.product_id IS NULL THEN 'unknown_product_id'
            ELSE 'non_positive_quantity' END,
       to_jsonb(i)
FROM bronze.order_items_raw i
LEFT JOIN silver.orders   o ON o.order_id = trim(i.order_id)
LEFT JOIN silver.products p ON p.product_id = trim(i.product_id)
WHERE o.order_id IS NULL OR p.product_id IS NULL OR i.quantity::int <= 0;

CREATE TABLE silver.order_items AS
SELECT trim(i.order_item_id)              AS order_item_id,
       trim(i.order_id)                   AS order_id,
       trim(i.product_id)                 AS product_id,
       i.quantity::int                    AS quantity,
       i.unit_price::numeric(12,2)        AS unit_price,
       i.discount_pct::numeric(5,2)       AS discount_pct
FROM bronze.order_items_raw i
JOIN silver.orders   o ON o.order_id = trim(i.order_id)
JOIN silver.products p ON p.product_id = trim(i.product_id)
WHERE i.quantity::int > 0;
ALTER TABLE silver.order_items ADD PRIMARY KEY (order_item_id);
