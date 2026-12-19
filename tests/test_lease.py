"""B5 guard: a worker that lost its lease cannot complete or fail the job.

Runs inside the api container (which imports app.* with WORKER_ID unset,
i.e. as 'worker-1'). It creates a job held by another worker with a lease
far in the future, so the real workers leave it alone, then cleans up.

    docker compose exec api pytest -q tests/test_lease.py
"""
import uuid

from app import db
from app.config import settings


def make_job_owned_by(worker_id: str) -> tuple[uuid.UUID, uuid.UUID]:
    file_id, job_id = uuid.uuid4(), uuid.uuid4()
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO files(file_id,run_id,owner_name,original_name,file_kind,status) "
            "VALUES (%s,%s,'lease-test','lease-guard.txt','UPLOAD','UPLOADED')",
            (file_id, settings.run_id),
        )
        cur.execute(
            "INSERT INTO backup_jobs(job_id,file_id,status,worker_id,attempts,lease_until) "
            "VALUES (%s,%s,'RUNNING',%s,2,now()+interval '10 minutes')",
            (job_id, file_id, worker_id),
        )
        conn.commit()
    return job_id, file_id


def cleanup(job_id, file_id) -> None:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM backup_jobs WHERE job_id=%s", (job_id,))
        cur.execute("DELETE FROM files WHERE file_id=%s", (file_id,))
        conn.commit()


def test_stale_worker_cannot_overwrite_newer_owner():
    assert settings.worker_id == "worker-1"
    job_id, file_id = make_job_owned_by("worker-2")
    try:
        # worker-1 lost the lease; worker-2 now owns the job.
        assert db.mark_verified(job_id, file_id, "backups/stale") is False
        db.fail_job(job_id, "stale failure")
        job = db.get_backup_job(file_id)
        assert job["status"] == "RUNNING" and job["worker_id"] == "worker-2"
        assert job["last_error"] is None
        assert db.get_file(file_id)["backup_key"] is None
    finally:
        cleanup(job_id, file_id)


def test_live_lease_is_not_claimable():
    job_id, file_id = make_job_owned_by("worker-2")
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM backup_jobs WHERE job_id=%s AND "
                "(status='PENDING' OR (status='RUNNING' AND lease_until < now()))",
                (job_id,),
            )
            assert cur.fetchone()["n"] == 0  # exactly claim_job()'s condition
    finally:
        cleanup(job_id, file_id)
