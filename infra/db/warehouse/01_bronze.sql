-- BRONZE: raw data exactly as it landed. Every column is text, nothing is cleaned.
-- Rebuilt from scratch on every run (idempotent).

DROP TABLE IF EXISTS bronze.customers_raw, bronze.products_raw,
                     bronze.orders_raw, bronze.order_items_raw;

CREATE TABLE bronze.customers_raw (
    customer_id  text, first_name text, last_name text, email text, phone text,
    city text, state text, region text, segment text, signup_date text,
    _ingest_ts text, _source_file text
);

CREATE TABLE bronze.products_raw (
    product_id text, product_name text, category text, sub_category text, brand text,
    unit_price text, unit_cost text, is_active text,
    _ingest_ts text, _source_file text
);

CREATE TABLE bronze.orders_raw (
    order_id text, customer_id text, order_ts text, channel text, status text,
    payment_method text, _ingest_ts text, _source_file text
);

CREATE TABLE bronze.order_items_raw (
    order_item_id text, order_id text, product_id text, quantity text,
    unit_price text, discount_pct text, _ingest_ts text, _source_file text
);
