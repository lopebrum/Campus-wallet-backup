"""Backup worker: write wallet receipts, then back up and verify objects.

Each loop iteration does one unit of work:
  1. if a transfer's receipt is still PENDING, generate it (receipts.py);
  2. otherwise claim a backup job -> hash the original -> server-side copy
     -> hash the backup -> mark VERIFIED only if both hashes equal the
     catalogue SHA-256.
Any mismatch or error returns the job to PENDING (retry) or FAILED.
Two workers (worker-1, worker-2) run the same code; the lease in
db.claim_job() and the worker_id check in db.mark_verified() keep them
from finishing the same job twice.
"""
import logging
import time

from . import db, receipts, storage
from .config import settings
from .integrity import digests_match
from .jsonlog import elapsed_ms, get_logger, log_event

IDLE_SLEEP_SECONDS = 2
ERROR_SLEEP_SECONDS = 3

log = get_logger("backup-worker")


class ChecksumMismatch(Exception):
    pass


def verify(key: str, expected: str, label: str) -> str:
    """Stream `key`, compare its SHA-256 with `expected`, return the hash."""
    actual = storage.stream_sha256(key)
    if not digests_match(actual, expected):
        raise ChecksumMismatch(f"{label} checksum {actual} differs from catalogue {expected}")
    return actual


def process_job(job: dict) -> None:
    started = time.perf_counter()
    file_id = job["file_id"]
    try:
        row = db.get_file_for_job(file_id)
        if not row or not row["original_key"]:
            raise ValueError("Original object is not ready")

        # 1. The original must still match what the API recorded at upload.
        verify(row["original_key"], row["sha256"], "Original")

        if settings.worker_delay_seconds:  # lets you watch RUNNING in a demo
            time.sleep(settings.worker_delay_seconds)

        # 2. Copy inside MinIO (bytes and x-amz-meta-sha256 metadata).
        backup_key = storage.object_key("backups", row["run_id"], row["file_id"],
                                        row["original_name"])
        storage.copy_object(row["original_key"], backup_key)

        # 3. Read the backup back and hash it; only an exact match counts.
        backup_sha = verify(backup_key, row["sha256"], "Backup")

        if db.mark_verified(job["job_id"], file_id, backup_key):
            log_event(log, "backup.verified", file_id=file_id, sha256=backup_sha,
                      backup_key=backup_key, attempts=job["attempts"],
                      duration_ms=elapsed_ms(started))
        else:
            log_event(log, "backup.completion_ignored", logging.WARNING, file_id=file_id,
                      reason="job no longer owned by this worker")
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        db.fail_job(job["job_id"], message)
        log_event(log, "backup.failed", logging.ERROR, file_id=file_id,
                  attempts=job["attempts"], error=message, duration_ms=elapsed_ms(started))


def run() -> None:
    db.init_db()
    storage.ensure_private_bucket()
    log_event(log, "worker.started", worker_id=settings.worker_id, run_id=settings.run_id)
    while True:
        try:
            receipt = receipts.generate_one_receipt()
            if receipt:
                log_event(log, "receipt.generated", file_id=receipt["file_id"],
                          transfer_id=receipt["transfer_id"], sha256=receipt["sha256"],
                          key=receipt["key"], first_writer=receipt["won"])
                continue
            job = db.claim_job()
            if job:
                log_event(log, "backup.claimed", file_id=job["file_id"],
                          job_id=job["job_id"], attempts=job["attempts"])
                process_job(job)
            else:
                time.sleep(IDLE_SLEEP_SECONDS)
        except Exception as exc:
            log_event(log, "worker.loop_error", logging.ERROR,
                      error=f"{type(exc).__name__}: {exc}")
            time.sleep(ERROR_SLEEP_SECONDS)


if __name__ == "__main__":
    run()
