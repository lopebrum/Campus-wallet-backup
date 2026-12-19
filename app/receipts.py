"""Deterministic wallet receipts (run by the backup workers).

A transfer commits with a receipt row in status PENDING and no object. A
worker later builds the receipt JSON, uploads it to
    originals/<RUN_ID>/receipts/<transfer_id>.json
and queues a normal backup job for it.

Determinism is what makes this safe to retry: the key and the bytes depend
only on committed data (no timestamps, no random values, sorted keys). If a
worker crashes after the upload but before its UPDATE commits, the next
attempt writes the same bytes to the same key, and no money moves again
because receipts never touch accounts.
"""
import json
import uuid

from .config import settings
from .db import connect, money
from .integrity import sha256_bytes
from . import storage


def receipt_key(run_id: str, transfer_id) -> str:
    return f"originals/{run_id}/receipts/{transfer_id}.json"


def build_receipt(transfer: dict, entries: list[dict]) -> bytes:
    """Same transfer + same ledger -> byte-identical JSON, every time."""
    receipt = {
        "run_id": transfer["run_id"],
        "transfer_id": str(transfer["transfer_id"]),
        "idempotency_key": transfer["idempotency_key"],
        "from_account": str(transfer["from_account"]),
        "to_account": str(transfer["to_account"]),
        "amount": money(transfer["amount"]),
        "ledger": [
            {"account_id": str(e["account_id"]), "direction": e["direction"],
             "amount": money(e["amount"])}
            for e in sorted(entries, key=lambda e: e["direction"])
        ],
    }
    return (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()


def generate_one_receipt() -> dict | None:
    """Create the oldest missing receipt of this run. Returns what was done,
    or None when there is nothing to do."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT f.file_id, t.* FROM files f "
            "JOIN transfers t ON t.transfer_id=f.transfer_id "
            "WHERE f.file_kind='RECEIPT' AND f.original_key IS NULL AND f.run_id=%s "
            "ORDER BY f.created_at LIMIT 1",
            (settings.run_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cur.execute(
            "SELECT account_id, direction, amount FROM ledger_entries WHERE transfer_id=%s",
            (row["transfer_id"],),
        )
        data = build_receipt(row, cur.fetchall())
        digest = sha256_bytes(data)
        key = receipt_key(row["run_id"], row["transfer_id"])

        # Object first (idempotent: same key, same bytes), then the catalogue.
        storage.put_bytes(key, data, digest)

        # `original_key IS NULL` means only the first worker to get here
        # updates the row; a second worker that raced us changes nothing.
        cur.execute(
            "UPDATE files SET original_key=%s, sha256=%s, size_bytes=%s, "
            "status='UPLOADED', updated_at=now() "
            "WHERE file_id=%s AND original_key IS NULL",
            (key, digest, len(data), row["file_id"]),
        )
        won = cur.rowcount == 1
        if won:
            cur.execute(
                "INSERT INTO backup_jobs(job_id,file_id,status) VALUES (%s,%s,'PENDING') "
                "ON CONFLICT (file_id) DO NOTHING",
                (uuid.uuid4(), row["file_id"]),
            )
            cur.execute(
                "UPDATE transfers SET status='RECEIPT_READY' WHERE transfer_id=%s",
                (row["transfer_id"],),
            )
        conn.commit()
    return {"file_id": row["file_id"], "transfer_id": row["transfer_id"],
            "sha256": digest, "key": key, "won": won}
