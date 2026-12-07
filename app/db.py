"""YugabyteDB (YSQL) access: connection, schema setup and the file catalogue.

This is the repository layer. The API and the worker call these functions
and never write SQL themselves. Each function opens a short connection,
runs one transaction and commits it.
"""
import time
import uuid
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .config import settings

FILE_COLUMNS = "file_id, run_id, owner_name, original_name, sha256, size_bytes, status"
MAX_ATTEMPTS = 3


def connect():
    return psycopg.connect(settings.database_url, row_factory=dict_row)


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
            "INSERT INTO files(file_id,run_id,owner_name,original_name,"
            "original_key,sha256,size_bytes,status) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,'UPLOADED')",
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
