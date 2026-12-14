"""Phase 1: build the ShopNova warehouse (bronze -> silver -> gold) and the ops run history.

Run:  uv run python scripts/build_phase1.py
Safe to re-run: every step drops and rebuilds its own tables.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import sql

import datagen
import loggen

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
LOGS = ROOT / "data" / "logs"
SQL_DIR = ROOT / "infra" / "db" / "warehouse"
BRONZE_FILES = {
    "customers_raw": "customers.csv",
    "products_raw": "products.csv",
    "orders_raw": "orders.csv",
    "order_items_raw": "order_items.csv",
}


def step(title: str):
    print(f"\n== {title}")
    return time.perf_counter()


def run_sql_file(conn: psycopg.Connection, name: str):
    t = time.perf_counter()
    conn.execute((SQL_DIR / name).read_text(encoding="utf-8"))
    print(f"  {name:<24} {time.perf_counter() - t:5.1f}s")


def load_bronze(conn: psycopg.Connection):
    for table, filename in BRONZE_FILES.items():
        path = RAW / filename
        with path.open(encoding="utf-8") as f:
            columns = f.readline().strip().split(",")
            f.seek(0)
            copy_sql = sql.SQL("COPY bronze.{} ({}) FROM STDIN WITH (FORMAT csv, HEADER true)").format(
                sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)))
            with conn.cursor().copy(copy_sql) as copy:
                while chunk := f.read(1 << 20):
                    copy.write(chunk)
        n = conn.execute(sql.SQL("SELECT count(*) FROM bronze.{}").format(sql.Identifier(table))).fetchone()[0]
        print(f"  bronze.{table:<18} {n:>8,} rows")


def summary(conn: psycopg.Connection):
    print("\n== Row counts")
    for schema, table in [("silver", "customers"), ("silver", "products"), ("silver", "orders"),
                          ("silver", "order_items"), ("silver", "dq_rejects"), ("gold", "dim_customer"),
                          ("gold", "dim_product"), ("gold", "dim_date"), ("gold", "fact_sales"),
                          ("gold", "agg_daily_sales"), ("ops", "pipeline_runs")]:
        n = conn.execute(sql.SQL("SELECT count(*) FROM {}.{}").format(
            sql.Identifier(schema), sql.Identifier(table))).fetchone()[0]
        print(f"  {schema + '.' + table:<24} {n:>8,}")

    print("\n== Data-quality rejects (silver.dq_rejects)")
    for rule, n in conn.execute("SELECT rule, count(*) FROM silver.dq_rejects GROUP BY rule ORDER BY 2 DESC"):
        print(f"  {rule:<24} {n:>6,}")

    print("\n== Story check: Marketplace revenue around 2026-11-18 (should be 0 on the 18th)")
    for d, rev in conn.execute("""
        SELECT d::date, COALESCE(sum(net_revenue), 0)
        FROM generate_series('2026-11-16'::date, '2026-11-20'::date, interval '1 day') d
        LEFT JOIN gold.agg_daily_sales s ON s.order_date = d::date AND s.channel = 'Marketplace'
        GROUP BY d ORDER BY d"""):
        print(f"  {d}  INR {rev:>12,.0f}")

    print("\n== Failed pipeline runs (ops.pipeline_runs)")
    for row in conn.execute("""
        SELECT run_date, job_name, error_class FROM ops.pipeline_runs
        WHERE status = 'FAILED' ORDER BY run_date"""):
        print(f"  {row[0]}  {row[1]:<27} {row[2]}")

    runbooks = sorted(p.name for p in (ROOT / "data" / "runbooks").glob("*.md"))
    print(f"\n== Runbooks: {len(runbooks)} files in data/runbooks")
    print(f"== Logs:     {len(list(LOGS.glob('*.log')))} files in data/logs")


def main():
    load_dotenv(ROOT / ".env")
    url = os.getenv("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL missing - did you create .env?")
    t0 = time.perf_counter()

    step("1/5 Generating synthetic data -> data/raw")
    for name, n in datagen.generate(RAW).items():
        print(f"  {name:<24} {n:>8,} rows")

    with psycopg.connect(url, autocommit=True) as conn:
        step("2/5 Loading bronze (raw, untouched)")
        run_sql_file(conn, "01_bronze.sql")
        load_bronze(conn)

        step("3/5 Building silver (clean, typed, deduplicated)")
        run_sql_file(conn, "02_silver.sql")

        step("4/5 Building gold (star schema + catalog comments)")
        run_sql_file(conn, "03_gold.sql")
        run_sql_file(conn, "04_gold_comments.sql")

        step("5/5 Generating pipeline logs and run history")
        run_sql_file(conn, "05_ops.sql")
        print(f"  ops.pipeline_runs        {loggen.generate(conn, LOGS):>8,} runs")

        summary(conn)
    print(f"\nPhase 1 build finished in {time.perf_counter() - t0:.0f}s")


if __name__ == "__main__":
    main()
