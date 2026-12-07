"""Extra integration tests: bad input, silent corruption, full recovery.

    docker compose exec api pytest -q tests/test_edge_cases.py
"""
import hashlib
import os
import time
import uuid
from pathlib import Path

import boto3
import httpx
import pytest

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
RUN_ID = os.environ["RUN_ID"]
BUCKET = os.environ["S3_BUCKET"]
HEADERS = {"X-Admin-Token": TOKEN}
FIXTURES = Path(__file__).with_name("fixtures")

client = httpx.Client(base_url=BASE, timeout=30)
s3 = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000")


def upload(name: str, content: bytes, headers=HEADERS):
    return client.post("/files?owner_name=edge-tests", files={"file": (name, content)},
                       headers=headers)


def wait_backed_up(file_id: str, seconds: int = 45) -> dict:
    deadline = time.time() + seconds
    while time.time() < deadline:
        body = client.get(f"/files/{file_id}").json()
        if body["file"]["status"] == "BACKED_UP" and body["backup_job"]["status"] == "VERIFIED":
            return body
        time.sleep(1)
    pytest.fail(f"File {file_id} was not BACKED_UP/VERIFIED within {seconds}s")


def key_for(prefix: str, file_id: str, name: str) -> str:
    return f"{prefix}/{RUN_ID}/{file_id}/{name}"


# 1. Invalid requests fail with clear 4xx errors -------------------------------

def test_empty_upload_is_rejected():
    response = upload("empty.txt", b"")
    assert response.status_code == 422
    assert response.json()["detail"] == "Empty files are not allowed"


def test_upload_without_token_is_rejected():
    response = upload("note.txt", b"hello", headers={})
    assert response.status_code == 401
    wrong = upload("note.txt", b"hello", headers={"X-Admin-Token": "wrong-token"})
    assert wrong.status_code == 401


def test_oversize_upload_is_rejected():
    response = upload("big.bin", b"\0" * (5 * 1024 * 1024 + 1))
    assert response.status_code == 413


def test_missing_file_field_is_rejected():
    response = client.post("/files", headers=HEADERS)
    assert response.status_code == 422


def test_unknown_ids_and_bad_copy_kind():
    unknown = uuid.uuid4()
    assert client.get(f"/files/{unknown}").status_code == 404
    assert client.get("/files/not-a-uuid").status_code == 422
    assert client.get(f"/files/{unknown}/download/everything").status_code == 422
    assert client.post(f"/files/{unknown}/restore", headers=HEADERS).status_code == 404


def test_path_traversal_name_stays_inside_prefix():
    response = upload("../../etc/passwd.txt", b"traversal attempt")
    assert response.status_code == 201, response.text
    file_id = response.json()["file_id"]
    listing = s3.list_objects_v2(Bucket=BUCKET, Prefix=f"originals/{RUN_ID}/{file_id}/")
    assert [o["Key"] for o in listing["Contents"]] == [key_for("originals", file_id, "passwd.txt")]


# 2. Silent corruption of the backup is detected -------------------------------

def test_corrupted_backup_is_detected_on_restore():
    content = f"bit-rot test for {RUN_ID} {uuid.uuid4()}".encode()
    response = upload("bitrot.txt", content)
    assert response.status_code == 201, response.text
    file_id, expected = response.json()["file_id"], response.json()["sha256"]
    wait_backed_up(file_id)

    # Overwrite the backup with different bytes but keep the old metadata,
    # the way a silent disk error would: only re-hashing can notice.
    backup_key = key_for("backups", file_id, "bitrot.txt")
    tampered = content[:-1] + bytes([content[-1] ^ 0x01])  # flip one bit
    s3.put_object(Bucket=BUCKET, Key=backup_key, Body=tampered,
                  Metadata={"sha256": expected})
    assert hashlib.sha256(tampered).hexdigest() != expected

    restored = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert restored.status_code == 500
    assert "checksum does not match" in restored.json()["detail"]

    # Nothing corrupt was published and the catalogue did not move on.
    details = client.get(f"/files/{file_id}").json()
    assert details["file"]["status"] == "BACKED_UP"
    assert client.get(f"/files/{file_id}/download/restored").status_code == 404
    leftovers = s3.list_objects_v2(Bucket=BUCKET, Prefix=f"restored/{RUN_ID}/{file_id}/")
    assert leftovers.get("KeyCount", 0) == 0


# 3. End-to-end recovery of real receipt files ---------------------------------

@pytest.mark.parametrize("fixture", ["receipt_almaty_cafe.pdf",
                                     "university_bookstore_invoice.png"])
def test_receipt_recovers_byte_identical(fixture):
    content = (FIXTURES / fixture).read_bytes()
    local_sha = hashlib.sha256(content).hexdigest()

    response = upload(fixture, content)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["sha256"] == local_sha and body["run_id"] == RUN_ID
    file_id = body["file_id"]

    details = wait_backed_up(file_id)
    assert details["file"]["size_bytes"] == len(content)

    # Both objects carry the catalogue hash as x-amz-meta-sha256.
    original_key = key_for("originals", file_id, fixture)
    backup_key = key_for("backups", file_id, fixture)
    for key in (original_key, backup_key):
        assert s3.head_object(Bucket=BUCKET, Key=key)["Metadata"]["sha256"] == local_sha

    # Lose the original; the API must report it missing, not crash.
    s3.delete_object(Bucket=BUCKET, Key=original_key)
    assert client.get(f"/files/{file_id}/download/original").status_code == 404

    restored = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "RESTORED"

    downloaded = client.get(f"/files/{file_id}/download/restored")
    assert downloaded.status_code == 200
    assert downloaded.content == content
    assert hashlib.sha256(downloaded.content).hexdigest() == local_sha
    assert client.get(f"/files/{file_id}").json()["file"]["status"] == "RESTORED"
