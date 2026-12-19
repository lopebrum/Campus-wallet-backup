"""B3 race: two different transfers compete for the last 100.00 credits.

    docker compose exec api python scripts/race_last_balance.py

Creates a 'poor' account with 100.00 and two receivers, then fires two
80.00 transfers (different Idempotency-Keys) at the same moment from two
threads. Correct result: one 201, one 409 Insufficient balance, final
balance 20.00 (never -60.00) and exactly one transfer from the poor account.
"""
import json
import os
import sys
import threading
import uuid

import httpx

BASE = os.getenv("API_URL", "http://localhost:8000")
RUN_ID = os.environ["RUN_ID"]
HEADERS = {"X-Admin-Token": os.environ["ADMIN_TOKEN"]}
client = httpx.Client(base_url=BASE, timeout=30)


def account(label: str, balance: str) -> str:
    name = f"{label}-{RUN_ID}-{uuid.uuid4().hex[:6]}"
    response = client.post("/accounts", json={"owner_name": name, "initial_balance": balance},
                           headers=HEADERS)
    response.raise_for_status()
    return response.json()["account_id"]


def main() -> int:
    poor = account("poor", "100.00")
    receivers = [account("receiver-1", "0.00"), account("receiver-2", "0.00")]
    tag = uuid.uuid4().hex[:6]
    barrier = threading.Barrier(2)
    results: dict[str, httpx.Response] = {}

    def send(label: str, receiver: str) -> None:
        key = f"race-{label}-{RUN_ID}-{tag}"
        body = {"from_account": poor, "to_account": receiver, "amount": "80.00"}
        barrier.wait()  # both threads leave this line together
        results[label] = client.post("/transfers", json=body,
                                     headers={**HEADERS, "Idempotency-Key": key})

    threads = [threading.Thread(target=send, args=(label, receiver))
               for label, receiver in zip("AB", receivers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    balances = {a["account_id"]: a["balance"] for a in client.get("/accounts").json()}
    codes = sorted(r.status_code for r in results.values())
    report = {
        "request_A": [results["A"].status_code, results["A"].json().get("detail", "posted")],
        "request_B": [results["B"].status_code, results["B"].json().get("detail", "posted")],
        "poor_final_balance": balances[poor],
        "receiver_balances": [balances[r] for r in receivers],
    }
    ok = codes == [201, 409] and balances[poor] == "20.00"
    report["result"] = "PASS: exactly one transfer posted" if ok else "FAIL"
    print(json.dumps(report, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
