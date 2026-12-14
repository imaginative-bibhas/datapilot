"""Generate AWS Glue-style job logs and run history for the Ops Triage agent.

Writes:  data/logs/*.log            (failed runs, their reruns, and two normal runs)
Inserts: ops.pipeline_runs          (every job, every day, 2026-10-15 .. 2026-12-13)

Incidents built in (each one has a matching runbook in data/runbooks):
  2026-11-18 ingest_orders_marketplace  schema drift           not backfilled (open)
  2026-11-25 gold_fact_sales            executor out of memory rerun on bigger workers
  2026-12-02 silver_customers           DQ gate: null keys     rerun after source fix
  2026-12-05 ingest_orders_web          S3 access denied (IAM) rerun after policy fix
  2026-12-09 silver_orders              Iceberg commit conflict auto-retry succeeded
  2026-12-11 ingest_products            source file late       rerun when file arrived
  2026-12-13 gold_fact_sales            out of memory again    still FAILED (open)
"""
from __future__ import annotations

import hashlib
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
FIRST_DAY, LAST_DAY = date(2026, 10, 15), date(2026, 12, 13)

# job name, layer, start hour, start minute, worker type, workers, typical records
JOBS = [
    ("ingest_customers", "bronze", 2, 0, "G.1X", 2, 48_000),
    ("ingest_products", "bronze", 2, 5, "G.1X", 2, 12_000),
    ("ingest_orders_web", "bronze", 2, 10, "G.1X", 4, 1_400_000),
    ("ingest_orders_app", "bronze", 2, 10, "G.1X", 4, 1_650_000),
    ("ingest_orders_marketplace", "bronze", 2, 15, "G.1X", 3, 720_000),
    ("silver_customers", "silver", 3, 0, "G.1X", 2, 48_000),
    ("silver_orders", "silver", 3, 20, "G.1X", 6, 3_800_000),
    ("gold_fact_sales", "gold", 4, 30, "G.1X", 5, 9_200_000),
]
JOB = {j[0]: j for j in JOBS}

# (job, date) -> scenario name, and what happened afterwards
INCIDENTS = {
    ("ingest_orders_marketplace", date(2026, 11, 18)): ("schema_drift", None),
    ("gold_fact_sales", date(2026, 11, 25)): ("oom", ("rerun_bigger", 9, 40)),
    ("silver_customers", date(2026, 12, 2)): ("dq_null_pk", ("rerun", 11, 40)),
    ("ingest_orders_web", date(2026, 12, 5)): ("access_denied", ("rerun", 9, 15)),
    ("silver_orders", date(2026, 12, 9)): ("iceberg_commit", ("auto_retry", 3, 34)),
    ("ingest_products", date(2026, 12, 11)): ("missing_source", ("rerun", 8, 30)),
    ("gold_fact_sales", date(2026, 12, 13)): ("oom", None),
}
SAMPLE_SUCCESS_LOGS = {("ingest_orders_marketplace", date(2026, 11, 19)),
                       ("gold_fact_sales", date(2026, 12, 12))}


def run_id(job: str, day: date, attempt: int) -> str:
    return "jr_" + hashlib.sha1(f"{job}{day}{attempt}".encode()).hexdigest()[:24]


class Log:
    """Builds log lines with a moving clock, like a real Glue/Spark driver log."""

    def __init__(self, start: datetime):
        self.t, self.lines = start, []

    def __call__(self, level: str, logger: str, msg: str, wait: float = 2.0):
        self.t += timedelta(seconds=wait)
        stamp = self.t.strftime("%Y-%m-%d %H:%M:%S,") + f"{self.t.microsecond // 1000:03d}"
        self.lines.append(f"{stamp} {level:<5} [main] {logger}: {msg}")

    def raw(self, text: str):
        self.lines.extend(text.strip("\n").splitlines())


def header(log: Log, job: str, day: date, attempt: int, wt: str, n: int):
    log("INFO", "glue.GlueContext", f"GlueContext created. JobName={job} JobRunId={run_id(job, day, attempt)} Attempt={attempt}", 0)
    log("INFO", "glue.ProcessLauncher", f"Launching job. GlueVersion=4.0 WorkerType={wt} NumberOfWorkers={n}", 1)
    log("INFO", "spark.SparkContext", "Running Spark version 3.3.0-amzn-1", 3)
    log("INFO", f"job.{job}", f"Business date (run_date) = {day.isoformat()}", 1)


def footer(log: Log, status: str, read: int, written: int, error_class: str | None = None):
    if error_class:
        log("ERROR", "glue.ProcessLauncher", f"Job failed. ErrorClass={error_class}", 1)
    log("INFO", "job.metrics", f"records_read={read} records_written={written}", 1)
    log("INFO", "glue.ProcessLauncher", f"JobRun state: {status}", 1)


def body_success(log: Log, job: str, day: date, read: int):
    layer = JOB[job][1]
    if layer == "bronze":
        src = job.replace("ingest_", "").replace("_", "/", 1)
        log("INFO", f"job.{job}", f"Reading s3://shopnova-landing/{src}/dt={day}/ (4 files)", 5)
        log("INFO", f"job.{job}", "Source schema matches registered contract", 3)
        if job == "ingest_orders_marketplace" and day >= date(2026, 11, 19):
            log("INFO", f"job.{job}", "Using column mapping s3://shopnova-config/mappings/marketplace_orders_v4.json (order_timestamp -> order_ts)", 1)
    else:
        log("INFO", f"job.{job}", "Reading upstream Iceberg tables from glue_catalog", 6)
        log("INFO", "spark.sql.adaptive", "AQE enabled: spark.sql.adaptive.enabled=true", 1)
    log("INFO", "org.apache.iceberg.SnapshotProducer", f"Committed snapshot to glue_catalog.{layer}.{job.split('_', 1)[1]}", 240)


def body_schema_drift(log: Log, job: str, day: date, read: int):
    log("INFO", f"job.{job}", f"Reading s3://shopnova-landing/marketplace/orders/dt={day}/ (3 files, 412.6 MB)", 6)
    log("INFO", f"job.{job}", "Inferred source schema: order_id:string, customer_id:string, order_timestamp:string, "
        "channel:string, status:string, payment_method:string, seller_id:string", 8)
    log("WARN", "contracts.SchemaCheck", "Source schema differs from contract marketplace_orders v3: "
        "missing=[order_ts] added=[order_timestamp, seller_id]", 1)
    log("INFO", f"job.{job}", "Applying column mapping s3://shopnova-config/mappings/marketplace_orders_v3.json", 1)
    log("ERROR", "glue.ProcessLauncher", "Error from Python:Traceback (most recent call last):", 2)
    log.raw(f"""
  File "/tmp/{job}.py", line 87, in <module>
    df = raw.select(*CONTRACT_COLUMNS)
  File "/opt/amazon/spark/python/lib/pyspark.zip/pyspark/sql/dataframe.py", line 2023, in select
    jdf = self._jdf.select(self._jcols(*cols))
pyspark.sql.utils.AnalysisException: [UNRESOLVED_COLUMN.WITH_SUGGESTION] A column or function parameter with name `order_ts` cannot be resolved. Did you mean one of the following? [`order_timestamp`, `order_id`, `status`, `seller_id`, `channel`].
""")
    log("WARN", f"job.{job}", "0 records written to glue_catalog.bronze.orders_marketplace for this run_date", 1)
    return "AnalysisException", "[UNRESOLVED_COLUMN] column `order_ts` cannot be resolved; source now sends `order_timestamp`", read, 0


def body_oom(log: Log, job: str, day: date, read: int):
    log("INFO", f"job.{job}", "Reading glue_catalog.silver.orders, silver.order_items, silver.customers, silver.products", 6)
    log("INFO", "spark.sql.adaptive", "AQE enabled: spark.sql.adaptive.enabled=false", 1)
    log("INFO", "spark.sql.execution", "Join strategy: SortMergeJoin on order_items.order_id = orders.order_id, orders.customer_id = customers.customer_id", 3)
    log("INFO", "scheduler.DAGScheduler", "Submitting 400 missing tasks from ShuffleMapStage 14", 20)
    log("WARN", "scheduler.TaskSetManager", "Stage 14.0 task 187 running 18.4x longer than median "
        "(shuffle read 6.8 GiB vs median 210.3 MiB) - possible data skew on key customer_id", 300)
    for attempt in range(4):
        log("WARN", "yarn.YarnAllocator", f"Container killed by YARN for exceeding memory limits. 10.4 GB of 10 GB physical "
            f"memory used. Consider boosting spark.executor.memoryOverhead. (executor {4 + attempt})", 60)
        log("ERROR", "scheduler.TaskSetManager", f"Lost task 187.{attempt} in stage 14.0: ExecutorLostFailure "
            f"(executor {4 + attempt} exited caused by one of the running tasks) Reason: Container killed by YARN for exceeding memory limits", 1)
    log("ERROR", "scheduler.DAGScheduler", "Job aborted due to stage failure: Task 187 in stage 14.0 failed 4 times, "
        "most recent failure: ExecutorLostFailure (executor 7 exited caused by one of the running tasks)", 1)
    return "SparkException", "ExecutorLostFailure: container killed for exceeding memory limits (stage 14, skewed task 187)", read, 0


def body_dq_null_pk(log: Log, job: str, day: date, read: int):
    log("INFO", f"job.{job}", f"Loaded glue_catalog.bronze.customers_raw partition dt={day}: {read:,} rows", 8)
    log("INFO", "dq.RulesetRunner", "Running DQ ruleset customers_v2 (5 rules)", 2)
    log("INFO", "dq.RulesetRunner", "Rule not_null(customer_id): failed_rows=1,012 (2.10%) threshold=0.50% -> FAIL (blocking)", 9)
    log("INFO", "dq.RulesetRunner", "Rule unique(customer_id): PASS", 3)
    log("INFO", "dq.RulesetRunner", "Rule valid_email_format: failed_rows=144 (0.30%) threshold=1.00% -> PASS", 3)
    log("INFO", "dq.RulesetRunner", "Rule accepted_values(segment): PASS", 2)
    log("INFO", "dq.RulesetRunner", "Rule not_null(signup_date): PASS", 2)
    log("INFO", "dq.Quarantine", "1,012 rows written to silver.dq_rejects (rule=null_primary_key). Sample source: crm/customers_export.csv, "
        "all failed rows have lead_source='partner_portal'", 4)
    log("ERROR", "dq.Gate", "DQ gate failed: 1 blocking rule breached. Publish to glue_catalog.silver.customers aborted.", 1)
    return "DataQualityException", "Blocking rule not_null(customer_id) failed: 2.10% > 0.50% threshold", read, 0


def body_access_denied(log: Log, job: str, day: date, read: int):
    log("INFO", "aws.STS", "Assumed role arn:aws:iam::123456789012:role/shopnova-glue-ingest-role", 3)
    log("INFO", "aws.IAM", "Attached policy shopnova-glue-ingest-policy default version v7 (updated 2026-12-04 18:22 IST)", 1)
    log("INFO", f"job.{job}", f"Listing s3://shopnova-landing/web/orders/dt={day}/", 2)
    log("ERROR", "glue.ProcessLauncher", "Error from Python:Traceback (most recent call last):", 3)
    log.raw(f"""
  File "/tmp/{job}.py", line 41, in <module>
    raw = spark.read.json(SOURCE_PATH)
py4j.protocol.Py4JJavaError: An error occurred while calling o112.json.
: java.nio.file.AccessDeniedException: s3://shopnova-landing/web/orders/dt={day}: getFileStatus on s3://shopnova-landing/web/orders/dt={day}: com.amazonaws.services.s3.model.AmazonS3Exception: Access Denied (Service: Amazon S3; Status Code: 403; Error Code: AccessDenied; Request ID: 7K2Q9XW1B4M3RZ8T)
""")
    return "AccessDeniedException", "S3 403 AccessDenied on s3://shopnova-landing/web/orders/ for role shopnova-glue-ingest-role", 0, 0


def body_iceberg_commit(log: Log, job: str, day: date, read: int):
    log("INFO", f"job.{job}", "Merging 3 bronze order sources into glue_catalog.silver.orders (MERGE INTO)", 8)
    log("INFO", "org.apache.iceberg.BaseTransaction", "Table property commit.retry.num-retries=0", 180)
    log("WARN", "org.apache.iceberg.BaseMetastoreTableOperations", "Concurrent operation detected on silver.orders: "
        "rewrite_data_files started 03:30 IST by job iceberg_compaction_silver", 2)
    log("ERROR", "glue.ProcessLauncher", "Error from Python:Traceback (most recent call last):", 1)
    log.raw("""
  File "/tmp/silver_orders.py", line 133, in <module>
    spark.sql(MERGE_SQL)
org.apache.iceberg.exceptions.CommitFailedException: Cannot commit glue_catalog.silver.orders because base metadata location 's3://shopnova-lake/silver/orders/metadata/00412-1f9c.metadata.json' is not same as the current Glue location 's3://shopnova-lake/silver/orders/metadata/00413-8ad2.metadata.json'
""")
    return "CommitFailedException", "Iceberg commit conflict on silver.orders with concurrent compaction (commit.retry.num-retries=0)", read, 0


def body_missing_source(log: Log, job: str, day: date, read: int):
    log("INFO", f"job.{job}", f"Reading s3://shopnova-landing/vendor/products/dt={day}/", 4)
    log("ERROR", "glue.ProcessLauncher", "Error from Python:Traceback (most recent call last):", 2)
    log.raw(f"""
  File "/tmp/{job}.py", line 29, in <module>
    raw = spark.read.option("header", True).csv(SOURCE_PATH)
pyspark.sql.utils.AnalysisException: [PATH_NOT_FOUND] Path does not exist: s3://shopnova-landing/vendor/products/dt={day}.
""")
    log("INFO", f"job.{job}", f"Last available partition: dt={day - timedelta(days=1)} (arrived 01:12 IST). "
        "Vendor SFTP drop is expected by 01:30 IST.", 1)
    return "AnalysisException", f"[PATH_NOT_FOUND] s3://shopnova-landing/vendor/products/dt={day} does not exist", 0, 0


SCENARIOS = {
    "schema_drift": body_schema_drift, "oom": body_oom, "dq_null_pk": body_dq_null_pk,
    "access_denied": body_access_denied, "iceberg_commit": body_iceberg_commit,
    "missing_source": body_missing_source,
}


def build(log_dir: Path) -> list[dict]:
    rng = random.Random(7)
    log_dir.mkdir(parents=True, exist_ok=True)
    runs: list[dict] = []

    def add_run(job, day, attempt, start, end, status, wt, n, read, written, err=None, msg=None, log=None):
        log_file = None
        if log is not None:
            log_file = f"data/logs/{job}_{day}_attempt{attempt}.log"
            (log_dir / Path(log_file).name).write_text("\n".join(log.lines) + "\n", encoding="utf-8")
        runs.append(dict(run_id=run_id(job, day, attempt), job_name=job, layer=JOB[job][1], run_date=day,
                         attempt=attempt, started_at=start, ended_at=end, status=status, worker_type=wt,
                         num_workers=n, records_read=read, records_written=written, error_class=err,
                         error_message=msg, log_file=log_file))

    def success(job, day, attempt, start, wt, n, write_log):
        read = int(JOB[job][6] * rng.uniform(0.85, 1.2) * (1.5 if day.month == 11 else 1.0))
        log = Log(start)
        header(log, job, day, attempt, wt, n)
        body_success(log, job, day, read)
        footer(log, "SUCCEEDED", read, read)
        end = log.t + timedelta(seconds=rng.randint(30, 400))
        add_run(job, day, attempt, start, end, "SUCCEEDED", wt, n, read, read, log=log if write_log else None)

    day = FIRST_DAY
    while day <= LAST_DAY:
        for job, _layer, hh, mm, wt, n, typical in JOBS:
            start = datetime(day.year, day.month, day.day, hh, mm, rng.randint(0, 59), tzinfo=IST) + timedelta(days=1)
            incident = INCIDENTS.get((job, day))
            if not incident:
                success(job, day, 1, start, wt, n, (job, day) in SAMPLE_SUCCESS_LOGS)
                continue
            scenario, follow_up = incident
            log = Log(start)
            header(log, job, day, 1, wt, n)
            err, msg, read, written = SCENARIOS[scenario](log, job, day, int(typical * rng.uniform(0.9, 1.1)))
            footer(log, "FAILED", read, written, err)
            add_run(job, day, 1, start, log.t, "FAILED", wt, n, read, written, err, msg, log)
            if follow_up:
                kind, h, m = follow_up
                retry_start = start.replace(hour=h, minute=m)
                if kind == "rerun_bigger":
                    success(job, day, 2, retry_start, "G.2X", 10, True)
                else:
                    success(job, day, 2, retry_start, wt, n, True)
        day += timedelta(days=1)
    return runs


INSERT_SQL = """
INSERT INTO ops.pipeline_runs (run_id, job_name, layer, run_date, attempt, started_at, ended_at, status,
    worker_type, num_workers, records_read, records_written, error_class, error_message, log_file)
VALUES (%(run_id)s, %(job_name)s, %(layer)s, %(run_date)s, %(attempt)s, %(started_at)s, %(ended_at)s, %(status)s,
    %(worker_type)s, %(num_workers)s, %(records_read)s, %(records_written)s, %(error_class)s, %(error_message)s,
    %(log_file)s)
"""


def generate(conn, log_dir: Path) -> int:
    for old in log_dir.glob("*.log"):
        old.unlink()
    runs = build(log_dir)
    with conn.cursor() as cur:
        cur.executemany(INSERT_SQL, runs)
    return len(runs)
