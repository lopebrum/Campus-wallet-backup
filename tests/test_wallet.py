"""Final-project tests beyond the six Part C tests: atomicity, races,
idempotency misuse, deterministic receipts and reconciliation.

    docker compose exec api pytest -q tests/test_wallet.py
"""
import hashlib
import json
import os
import threading
import time
import uuid
from decimal import Decimal

import boto3
import httpx
import pytest

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
RUN_ID = os.environ["RUN_ID"]
BUCKET = os.environ["S3_BUCKET"]
HEADERS = {"X-Admin-Token": TOKEN}
client = httpx.Client(base_url=BASE, timeout=30)
s3 = boto3.client("s3", endpoint_url=os.getenv("S3_ENDPOINT_URL") or "http://localhost:9000")


def account(name: str, balance: str) -> str:
    response = client.post("/accounts", json={"owner_name": f"{name}-{uuid.uuid4()}",
                                              "initial_balance": balance}, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()["account_id"]


def transfer(sender, receiver, amount, key=None, headers=HEADERS):
    return client.post("/transfers", json={"from_account": sender, "to_account": receiver,
                                           "amount": str(amount)},
                       headers={**headers, "Idempotency-Key": key or f"t-{uuid.uuid4()}"})


def balances() -> dict[str, Decimal]:
    return {a["account_id"]: Decimal(a["balance"]) for a in client.get("/accounts").json()}


def wait_receipt_backed_up(transfer_id: str, seconds: int = 60) -> dict:
    deadline = time.time() + seconds
    while time.time() < deadline:
        body = client.get(f"/transfers/{transfer_id}").json()
        receipt = body["receipt"]
        if body["status"] == "RECEIPT_READY" and receipt and receipt["status"] == "BACKED_UP":
            return body
        time.sleep(1)
    pytest.fail(f"Receipt for {transfer_id} was not BACKED_UP within {seconds}s")


# --- atomic transfer and ledger ----------------------------------------------

def test_transfer_moves_exact_amount_and_balances_ledger():
    sender, receiver = account("alice", "1000.00"), account("bob", "100.00")
    response = transfer(sender, receiver, "25.00")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["run_id"] == RUN_ID and body["amount"] == "25.00"
    assert body["status"] in {"RECEIPT_PENDING", "RECEIPT_READY"}
    assert body["receipt"]["file_kind"] == "RECEIPT"

    after = balances()
    assert after[sender] == Decimal("975.00") and after[receiver] == Decimal("125.00")

    entries = client.get(f"/ledger/{body['transfer_id']}").json()
    by_direction = {e["direction"]: e for e in entries}
    assert len(entries) == 2
    assert by_direction["DEBIT"]["account_id"] == sender
    assert by_direction["CREDIT"]["account_id"] == receiver
    assert by_direction["DEBIT"]["amount"] == by_direction["CREDIT"]["amount"] == "25.00"


def test_rejected_transfer_changes_nothing():
    sender, receiver = account("small", "10.00"), account("rcv", "0.00")
    before = balances()
    assert transfer(sender, receiver, "10.01").status_code == 409
    after = balances()
    assert after[sender] == before[sender] and after[receiver] == before[receiver]


def test_invalid_transfer_requests():
    sender, receiver = account("v-sender", "50.00"), account("v-receiver", "0.00")
    assert transfer(sender, sender, "1.00").status_code == 422           # same account
    assert transfer(sender, receiver, "0").status_code == 422            # amount > 0
    assert transfer(sender, receiver, "1.001").status_code == 422        # 2 decimals
    assert transfer(sender, receiver, "1.00", key="ab").status_code == 422  # key too short
    assert transfer(sender, str(uuid.uuid4()), "1.00").status_code == 404   # unknown account
    assert transfer(sender, receiver, "1.00", headers={}).status_code == 401
    missing_key = client.post("/transfers", headers=HEADERS, json={
        "from_account": sender, "to_account": receiver, "amount": "1.00"})
    assert missing_key.status_code == 422
    assert client.get(f"/transfers/{uuid.uuid4()}").status_code == 404
    assert client.get(f"/ledger/{uuid.uuid4()}").status_code == 404


def test_duplicate_owner_name_is_rejected():
    name = f"dup-{uuid.uuid4()}"
    body = {"owner_name": name, "initial_balance": "1.00"}
    assert client.post("/accounts", json=body, headers=HEADERS).status_code == 201
    assert client.post("/accounts", json=body, headers=HEADERS).status_code == 409


# --- idempotency and concurrency ----------------------------------------------

def test_same_key_different_body_is_rejected():
    sender, receiver = account("idem", "100.00"), account("idem-r", "0.00")
    key = f"idem-{uuid.uuid4()}"
    assert transfer(sender, receiver, "5.00", key).status_code == 201
    reused = transfer(sender, receiver, "6.00", key)
    assert reused.status_code == 409
    assert balances()[sender] == Decimal("95.00")


def test_concurrent_requests_with_same_key_post_once():
    sender, receiver = account("burst", "100.00"), account("burst-r", "0.00")
    key = f"burst-{uuid.uuid4()}"
    barrier, responses = threading.Barrier(5), []

    def send():
        barrier.wait()
        responses.append(transfer(sender, receiver, "10.00", key))

    threads = [threading.Thread(target=send) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(r.status_code for r in responses) == [200, 200, 200, 200, 201]
    assert len({r.json()["transfer_id"] for r in responses}) == 1
    assert balances()[sender] == Decimal("90.00")


def test_last_balance_race_cannot_overdraw():
    poor = account("poor", "100.00")
    receivers = [account("race-r1", "0.00"), account("race-r2", "0.00")]
    barrier, responses = threading.Barrier(2), []

    def send(receiver):
        barrier.wait()
        responses.append(transfer(poor, receiver, "80.00"))

    threads = [threading.Thread(target=send, args=(r,)) for r in receivers]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(r.status_code for r in responses) == [201, 409], [r.text for r in responses]
    assert [r.json()["detail"] for r in responses if r.status_code == 409] == \
        ["Insufficient balance"]
    after = balances()
    assert after[poor] == Decimal("20.00")
    assert sum(after[r] for r in receivers) == Decimal("80.00")


# --- deterministic receipt ----------------------------------------------------

def test_receipt_is_deterministic_and_backed_up():
    sender, receiver = account("rcpt-s", "200.00"), account("rcpt-r", "0.00")
    key = f"rcpt-{uuid.uuid4()}"
    body = transfer(sender, receiver, "12.34", key).json()
    transfer_id = body["transfer_id"]
    details = wait_receipt_backed_up(transfer_id)
    file_id = details["receipt"]["file_id"]

    original = client.get(f"/files/{file_id}/download/original").content
    backup = client.get(f"/files/{file_id}/download/backup").content
    assert original == backup
    assert hashlib.sha256(original).hexdigest() == details["receipt"]["sha256"]

    receipt = json.loads(original)
    assert receipt["run_id"] == RUN_ID and receipt["transfer_id"] == transfer_id
    assert receipt["from_account"] == sender and receipt["to_account"] == receiver
    assert receipt["amount"] == "12.34" and receipt["idempotency_key"] == key
    assert [e["direction"] for e in receipt["ledger"]] == ["CREDIT", "DEBIT"]
    assert {e["amount"] for e in receipt["ledger"]} == {"12.34"}

    # Rebuilding the receipt from the same data gives the same bytes.
    from app.receipts import build_receipt
    rebuilt = build_receipt(
        {"run_id": RUN_ID, "transfer_id": transfer_id, "idempotency_key": key,
         "from_account": sender, "to_account": receiver, "amount": Decimal("12.34")},
        [{"account_id": e["account_id"], "direction": e["direction"],
          "amount": Decimal(e["amount"])}
         for e in client.get(f"/ledger/{transfer_id}").json()],
    )
    assert rebuilt == original

    key_s3 = f"originals/{RUN_ID}/receipts/{transfer_id}.json"
    assert s3.head_object(Bucket=BUCKET, Key=key_s3)["Metadata"]["sha256"] == \
        details["receipt"]["sha256"]


def test_lost_receipt_restores_from_backup():
    sender, receiver = account("lost-s", "50.00"), account("lost-r", "0.00")
    transfer_id = transfer(sender, receiver, "7.00").json()["transfer_id"]
    details = wait_receipt_backed_up(transfer_id)
    file_id, digest = details["receipt"]["file_id"], details["receipt"]["sha256"]

    s3.delete_object(Bucket=BUCKET, Key=f"originals/{RUN_ID}/receipts/{transfer_id}.json")
    assert client.get(f"/files/{file_id}/download/original").status_code == 404
    restored = client.post(f"/files/{file_id}/restore", headers=HEADERS)
    assert restored.status_code == 200, restored.text
    content = client.get(f"/files/{file_id}/download/restored").content
    assert hashlib.sha256(content).hexdigest() == digest


# --- reconciliation -------------------------------------------------------------

def test_transfers_conserve_total_balance_and_ledger_is_balanced():
    before = client.get("/reconcile").json()
    a, b = account("rec-a", "300.00"), account("rec-b", "300.00")
    for amount in ("1.00", "2.50", "3.75"):
        assert transfer(a, b, amount).status_code == 201
        assert transfer(b, a, amount).status_code == 201
    after = client.get("/reconcile").json()
    # Only the two new accounts' opening balances were added; transfers moved value only.
    assert Decimal(after["total_balance"]) - Decimal(before["total_balance"]) == Decimal("600.00")
    assert after["unbalanced_transfers"] == []
