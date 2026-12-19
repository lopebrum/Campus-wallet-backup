"""YugabyteDB (YSQL) access: connection, schema setup and the file catalogue.

This is the repository layer for files and backup jobs. The API and the
worker call these functions and never write SQL themselves. Each function
opens a short connection, runs one transaction and commits it. Wallet SQL
lives in wallet.py and receipt SQL in receipts.py, both built on connect()
and run_in_transaction() from here.
"""
import random
import time
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .config import settings

FILE_COLUMNS = ("file_id, run_id, owner_name, original_name, file_kind, transfer_id,"
                " sha256, size_bytes, status")
MAX_ATTEMPTS = 3
TX_RETRIES = 5


def connect():
    """Open a connection. With the multi-host DATABASE_URL, libpq tries
    yb1, yb2, yb3 in order, so one stopped node does not block connecting.
    statement_timeout makes a write that cannot reach a Raft majority fail
    with an error instead of hanging."""
    return psycopg.connect(
        settings.database_url,
        row_factory=dict_row,
        connect_timeout=settings.db_connect_timeout_seconds,
        options=f"-c statement_timeout={settings.db_statement_timeout_ms}",
    )


def run_in_transaction(work):
    """Run work(conn) in one transaction, retrying on a conflict.

    Two transfers that lock the same account can make YugabyteDB abort one
    of them with a serialization error (SQLSTATE 40001) or a deadlock
    (40P01). Nothing was committed, so it is safe to run the whole
    transaction again; on the retry it sees the other one's result.
    """
    for attempt in range(1, TX_RETRIES + 1):
        try:
            with connect() as conn:
                result = work(conn)
                conn.commit()
                return result
        except (psycopg.errors.SerializationFailure, psycopg.errors.DeadlockDetected):
            if attempt == TX_RETRIES:
                raise
            time.sleep(0.05 * attempt + random.uniform(0, 0.05))


def money(value: Decimal) -> str:
    """Format NUMERIC(14,2) values the same way everywhere: '25.00'."""
    return f"{value:.2f}"


def init_db(timeout_seconds: int = 120) -> None:
    """Create the tables, retrying while YugabyteDB is still starting.

    The API and the worker both call this at startup; CREATE TABLE IF NOT
    EXISTS makes the second call a no-op, and the retry covers the short
    window where YSQL accepts connections but DDL can still conflict.
    """
    schema = Path(__file__).with_name("schema.sql").read_text()
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            with connect() as conn, conn.cursor() as cur:
                cur.execute(schema)
                conn.commit()
            return
        except psycopg.Error:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)


def ping() -> None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 AS ok")
        cur.fetchone()


# --- catalogue writes (API) --------------------------------------------------

def insert_upload(file_id, owner_name, original_name, key, sha256, size_bytes) -> None:
    """Record a new upload and its PENDING backup job in one transaction."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO files(file_id,run_id,owner_name,original_name,file_kind,"
            "original_key,sha256,size_bytes,status) "
            "VALUES (%s,%s,%s,%s,'UPLOAD',%s,%s,%s,'UPLOADED')",
            (file_id, settings.run_id, owner_name, original_name, key, sha256, size_bytes),
        )
        cur.execute(
            "INSERT INTO backup_jobs(job_id,file_id,status) VALUES (%s,%s,'PENDING')",
            (uuid.uuid4(), file_id),
        )
        conn.commit()


def mark_restored(file_id, restored_key) -> None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE files SET restored_key=%s,status='RESTORED',updated_at=now() "
            "WHERE file_id=%s",
            (restored_key, file_id),
        )
        conn.commit()


# --- catalogue reads (API) ---------------------------------------------------

def list_files() -> list[dict]:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT {FILE_COLUMNS} FROM files WHERE run_id=%s ORDER BY created_at DESC",
            (settings.run_id,),
        )
        return cur.fetchall()


def get_file(file_id) -> dict | None:
    """The full catalogue row (including S3 keys) for this RUN_ID."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM files WHERE file_id=%s AND run_id=%s",
            (file_id, settings.run_id),
        )
        return cur.fetchone()


def get_backup_job(file_id) -> dict | None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT status,worker_id,attempts,last_error FROM backup_jobs WHERE file_id=%s",
            (file_id,),
        )
        return cur.fetchone()


def get_file_with_job(file_id) -> dict | None:
    """Catalogue row joined with its backup job status (used by restore)."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT f.*, j.status AS job_status FROM files f "
            "JOIN backup_jobs j ON j.file_id=f.file_id "
            "WHERE f.file_id=%s AND f.run_id=%s",
            (file_id, settings.run_id),
        )
        return cur.fetchone()


# --- backup jobs (worker) ----------------------------------------------------

def claim_job() -> dict | None:
    """Atomically claim the oldest PENDING job, or a RUNNING job whose lease
    expired (its worker crashed). The claim sets a lease so a stuck job is
    picked up again later instead of being lost."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "WITH candidate AS ("
            " SELECT job_id FROM backup_jobs WHERE status='PENDING'"
            " OR (status='RUNNING' AND lease_until < now()) ORDER BY created_at LIMIT 1"
            ") UPDATE backup_jobs j SET status='RUNNING', worker_id=%s,"
            " lease_until=now()+(%s || ' seconds')::interval,"
            " attempts=j.attempts+1, updated_at=now()"
            " FROM candidate c WHERE j.job_id=c.job_id"
            " AND (j.status='PENDING' OR (j.status='RUNNING' AND j.lease_until<now()))"
            " RETURNING j.job_id, j.file_id, j.attempts",
            (settings.worker_id, settings.lease_seconds),
        )
        row = cur.fetchone()
        conn.commit()
        return row


def get_file_for_job(file_id) -> dict | None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM files WHERE file_id=%s", (file_id,))
        return cur.fetchone()


def mark_verified(job_id, file_id, backup_key) -> bool:
    """Set job VERIFIED and file BACKED_UP together. Returns False (and
    changes nothing) if this worker no longer owns the job."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE backup_jobs SET status='VERIFIED', last_error=NULL,"
            " lease_until=NULL, updated_at=now()"
            " WHERE job_id=%s AND worker_id=%s AND status='RUNNING'",
            (job_id, settings.worker_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            return False
        cur.execute(
            "UPDATE files SET backup_key=%s, status='BACKED_UP', updated_at=now() "
            "WHERE file_id=%s",
            (backup_key, file_id),
        )
        conn.commit()
        return True


def fail_job(job_id, message: str) -> None:
    """Return the job to PENDING for a retry, or FAILED after 3 attempts."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE backup_jobs SET"
            " status=CASE WHEN attempts < %s THEN 'PENDING' ELSE 'FAILED' END,"
            " last_error=%s, worker_id=NULL, lease_until=NULL, updated_at=now()"
            " WHERE job_id=%s AND worker_id=%s AND status='RUNNING'",
            (MAX_ATTEMPTS, message[:1000], job_id, settings.worker_id),
        )
        conn.commit()
