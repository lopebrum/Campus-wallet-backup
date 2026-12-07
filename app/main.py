"""HTTP API for upload, catalogue lookup, download and restore.

Routes and status codes match the lab's Part C reference:
    GET  /health                                200 / 503
    POST /files                                 201 / 401 / 413 / 422
    GET  /files                                 200
    GET  /files/{file_id}                       200 / 404
    GET  /files/{file_id}/download/{copy_kind}  200 / 404 / 422
    POST /files/{file_id}/restore               200 / 401 / 404 / 409 / 500
"""
import logging
import time
import uuid
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import PurePosixPath

from botocore.exceptions import ClientError
from fastapi import FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse

from . import db, storage
from .config import settings
from .integrity import CHUNK_SIZE, digests_match, sha256_stream
from .jsonlog import elapsed_ms, get_logger, log_event

MAX_FILE_BYTES = 5 * 1024 * 1024  # 5 MiB
COPY_KINDS = {"original", "backup", "restored"}

log = get_logger("api")


@asynccontextmanager
async def lifespan(_app):
    db.init_db()
    storage.ensure_private_bucket()
    log_event(log, "api.started", run_id=settings.run_id, bucket=settings.s3_bucket)
    yield


app = FastAPI(title="Campus Wallet File Backup and Recovery", lifespan=lifespan)


# --- helpers -----------------------------------------------------------------

def require_admin(x_admin_token: str | None) -> None:
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=401, detail="Valid X-Admin-Token is required")


def safe_filename(raw: str | None) -> str:
    """Keep only the last path component so a name like '../../x' cannot
    escape the file's own S3 prefix."""
    name = PurePosixPath((raw or "").replace("\\", "/")).name.strip()
    if not name or name in {".", ".."}:
        raise HTTPException(422, "A file name is required")
    return name[:200]


def public_file(row: dict) -> dict:
    """The catalogue fields a client may see (S3 keys stay internal)."""
    return {
        "file_id": str(row["file_id"]),
        "run_id": row["run_id"],
        "owner_name": row["owner_name"],
        "original_name": row["original_name"],
        "sha256": row["sha256"],
        "size_bytes": row["size_bytes"],
        "status": row["status"],
    }


# --- routes ------------------------------------------------------------------

@app.get("/health")
def health():
    try:
        db.ping()
        storage.s3.head_bucket(Bucket=settings.s3_bucket)
        return {"status": "ok", "run_id": settings.run_id}
    except Exception as exc:
        raise HTTPException(503, f"Dependency unavailable: {type(exc).__name__}")


@app.post("/files", status_code=201)
async def upload_file(
    file: UploadFile = File(...),
    owner_name: str = Query(default="student", min_length=1, max_length=60),
    x_admin_token: str | None = Header(default=None),
):
    require_admin(x_admin_token)
    started = time.perf_counter()
    filename = safe_filename(file.filename)

    # Read at most limit+1 bytes: enough to detect an oversize file
    # without ever holding more than 5 MiB + 1 byte in memory.
    data = await file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, "Maximum file size is 5 MiB")
    if not data:
        raise HTTPException(422, "Empty files are not allowed")

    file_id = uuid.uuid4()
    digest = sha256_stream(BytesIO(data))
    key = storage.object_key("originals", settings.run_id, file_id, filename)

    # Object first, then catalogue. If the catalogue insert fails we delete
    # the object, so MinIO never holds a file the catalogue does not know.
    storage.put_bytes(key, data, digest)
    try:
        db.insert_upload(file_id, owner_name, filename, key, digest, len(data))
    except Exception:
        storage.delete_object(key)
        raise

    log_event(log, "file.uploaded", file_id=file_id, sha256=digest,
              size_bytes=len(data), duration_ms=elapsed_ms(started))
    return {"file_id": str(file_id), "sha256": digest, "status": "UPLOADED",
            "run_id": settings.run_id}


@app.get("/files")
def list_files():
    return [public_file(row) for row in db.list_files()]


@app.get("/files/{file_id}")
def file_details(file_id: uuid.UUID):
    row = db.get_file(file_id)
    if not row:
        raise HTTPException(404, "File not found")
    return {"file": public_file(row), "backup_job": db.get_backup_job(file_id)}


@app.get("/files/{file_id}/download/{copy_kind}")
def download_file(file_id: uuid.UUID, copy_kind: str):
    if copy_kind not in COPY_KINDS:
        raise HTTPException(422, "copy_kind must be original, backup, or restored")
    row = db.get_file(file_id)
    if not row:
        raise HTTPException(404, "File not found")
    key = row[f"{copy_kind}_key"]
    if not key:
        raise HTTPException(404, f"No {copy_kind} copy is available")
    try:
        body = storage.open_object(key)
    except storage.ObjectMissing:
        raise HTTPException(404, f"The {copy_kind} object is missing from storage")
    return StreamingResponse(
        body.iter_chunks(chunk_size=CHUNK_SIZE),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{row["original_name"]}"'},
    )


@app.post("/files/{file_id}/restore")
def restore_file(file_id: uuid.UUID, x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    started = time.perf_counter()
    row = db.get_file_with_job(file_id)
    if not row:
        raise HTTPException(404, "File or backup job not found")
    if row["job_status"] != "VERIFIED" or not row["backup_key"]:
        raise HTTPException(409, "A verified backup is required")

    restored_key = storage.object_key("restored", settings.run_id, file_id,
                                      row["original_name"])
    try:
        storage.copy_object(row["backup_key"], restored_key)
    except ClientError:
        raise HTTPException(409, "The verified backup object is missing from storage")

    # Never trust the copy: download it and compare with the catalogue hash.
    restored_sha = storage.stream_sha256(restored_key)
    if not digests_match(restored_sha, row["sha256"]):
        storage.delete_object(restored_key)  # do not leave corrupt bytes behind
        log_event(log, "file.restore_checksum_mismatch", logging.ERROR, file_id=file_id,
                  sha256=restored_sha, expected_sha256=row["sha256"],
                  duration_ms=elapsed_ms(started))
        raise HTTPException(500, "Restored checksum does not match catalogue")

    db.mark_restored(file_id, restored_key)
    log_event(log, "file.restored", file_id=file_id, sha256=restored_sha,
              restored_key=restored_key, duration_ms=elapsed_ms(started))
    return {"file_id": str(file_id), "status": "RESTORED", "restored_key": restored_key,
            "sha256": row["sha256"]}
