"""HTTP API: wallet transfers, file upload, catalogue, download and restore.

Routes and status codes match the lab's Part C reference:
    GET  /health                                200 / 503
    POST /accounts                              201 / 401 / 409 / 422
    GET  /accounts                              200
    POST /transfers                             201 new / 200 replay /
                                                401 / 404 / 409 / 422
    GET  /transfers/{transfer_id}               200 / 404
    GET  /ledger/{transfer_id}                  200 / 404
    GET  /reconcile                             200
    POST /files                                 201 / 401 / 413 / 422
    GET  /files                                 200
    GET  /files/{file_id}                       200 / 404
    GET  /files/{file_id}/download/{copy_kind}  200 / 404 / 422
    POST /files/{file_id}/restore               200 / 401 / 404 / 409 / 500
Any route returns 503 when YugabyteDB cannot serve the request (for
example after losing the Raft majority): it fails, it never fakes success.
"""
import logging
import time
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal
from io import BytesIO
from pathlib import PurePosixPath

import psycopg
from botocore.exceptions import ClientError
from fastapi import FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import db, storage, wallet
from .config import settings
from .db import money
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


app = FastAPI(title="Campus Wallet, Receipt Backup and Recovery", lifespan=lifespan)


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request: Request, exc: psycopg.OperationalError):
    """Connection lost, timeout, or a conflict that survived every retry.
    The transaction was rolled back, so report an honest 503."""
    log_event(log, "db.unavailable", logging.ERROR, path=request.url.path,
              error=f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")
    return JSONResponse(status_code=503,
                        content={"detail": f"Database unavailable: {type(exc).__name__}"})


class AccountIn(BaseModel):
    owner_name: str = Field(min_length=1, max_length=60)
    initial_balance: Decimal = Field(ge=0, le=999999, decimal_places=2)


class TransferIn(BaseModel):
    from_account: uuid.UUID
    to_account: uuid.UUID
    amount: Decimal = Field(gt=0, le=100000, decimal_places=2)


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
        "file_kind": row["file_kind"],
        "transfer_id": str(row["transfer_id"]) if row["transfer_id"] else None,
        "sha256": row["sha256"],
        "size_bytes": row["size_bytes"],
        "status": row["status"],
    }


def public_transfer(row: dict, receipt: dict | None) -> dict:
    return {
        "transfer_id": str(row["transfer_id"]),
        "run_id": row["run_id"],
        "idempotency_key": row["idempotency_key"],
        "from_account": str(row["from_account"]),
        "to_account": str(row["to_account"]),
        "amount": money(row["amount"]),
        "status": row["status"],
        "receipt": public_file(receipt) if receipt else None,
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


@app.post("/accounts", status_code=201)
def create_account(body: AccountIn, x_admin_token: str | None = Header(default=None)):
    require_admin(x_admin_token)
    try:
        account_id = wallet.create_account(body.owner_name, body.initial_balance)
    except wallet.DuplicateOwner:
        raise HTTPException(409, "This owner_name already exists in this run")
    log_event(log, "account.created", account_id=account_id, owner_name=body.owner_name,
              balance=money(body.initial_balance))
    return {"account_id": str(account_id), "owner_name": body.owner_name,
            "balance": money(body.initial_balance), "run_id": settings.run_id}


@app.get("/accounts")
def list_accounts():
    return [{"account_id": str(r["account_id"]), "owner_name": r["owner_name"],
             "balance": money(r["balance"])} for r in wallet.list_accounts()]


@app.post("/transfers", status_code=201)
def create_transfer(
    body: TransferIn,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    x_admin_token: str | None = Header(default=None),
):
    require_admin(x_admin_token)
    if body.from_account == body.to_account:
        raise HTTPException(422, "Sender and receiver must be different")
    if not 3 <= len(idempotency_key) <= 100:
        raise HTTPException(422, "Idempotency-Key must contain 3-100 characters")
    started = time.perf_counter()
    try:
        result = wallet.create_transfer(body.from_account, body.to_account, body.amount,
                                        idempotency_key)
    except wallet.AccountNotFound:
        raise HTTPException(404, "Sender or receiver account not found")
    except wallet.InsufficientBalance:
        raise HTTPException(409, "Insufficient balance")
    except wallet.IdempotencyConflict:
        raise HTTPException(409, "Idempotency-Key was already used for a different transfer")

    payload = public_transfer(result.transfer, result.receipt)
    log_event(log, "transfer.posted" if result.created else "transfer.replayed",
              transfer_id=payload["transfer_id"], amount=payload["amount"],
              idempotency_key=idempotency_key, duration_ms=elapsed_ms(started))
    # 201 for a new transfer, 200 when the same key returns the first one.
    return JSONResponse(status_code=201 if result.created else 200, content=payload)


@app.get("/transfers/{transfer_id}")
def read_transfer(transfer_id: uuid.UUID):
    transfer, receipt = wallet.get_transfer(transfer_id)
    if not transfer:
        raise HTTPException(404, "Transfer not found")
    return public_transfer(transfer, receipt)


@app.get("/ledger/{transfer_id}")
def read_ledger(transfer_id: uuid.UUID):
    rows = wallet.ledger_for(transfer_id)
    if not rows:
        raise HTTPException(404, "No ledger entries found")
    return [{"entry_id": str(r["entry_id"]), "account_id": str(r["account_id"]),
             "direction": r["direction"], "amount": money(r["amount"])} for r in rows]


@app.get("/reconcile")
def reconcile():
    """B7 in one call: total balance and any transfer whose ledger is broken."""
    result = wallet.reconcile()
    return {"run_id": settings.run_id, "accounts": result["accounts"],
            "transfers": result["transfers"],
            "total_balance": money(result["total_balance"]),
            "unbalanced_transfers": [str(r["transfer_id"])
                                     for r in result["unbalanced_transfers"]]}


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
