"""B6/B9 load test: REQUEST_COUNT transfers of 1.00 with CONCURRENCY clients.

    docker compose exec -e SENDER_ID -e RECEIVER_ID -e REQUEST_COUNT -e CONCURRENCY \
        api python scripts/load_transfers.py

Every request uses a fresh Idempotency-Key, so each one is a real transfer.
Prints one JSON line (also appended to LOAD_OUTPUT if set) so results from
1, 5 and 10 clients can be compared side by side.
"""
import json
import os
import statistics
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx

BASE = os.getenv("API_URL", "http://localhost:8000")
TOKEN = os.environ["ADMIN_TOKEN"]
SENDER = os.environ["SENDER_ID"]
RECEIVER = os.environ["RECEIVER_ID"]
COUNT = int(os.getenv("REQUEST_COUNT", "50"))
CONCURRENCY = int(os.getenv("CONCURRENCY", "5"))
AMOUNT = os.getenv("AMOUNT", "1.00")


def one_request(client: httpx.Client, _index: int) -> tuple[str, float]:
    started = time.perf_counter()
    try:
        response = client.post(
            "/transfers",
            json={"from_account": SENDER, "to_account": RECEIVER, "amount": AMOUNT},
            headers={"X-Admin-Token": TOKEN, "Idempotency-Key": f"load-{uuid.uuid4()}"},
        )
        outcome = str(response.status_code)
    except httpx.HTTPError as exc:  # timeout, connection refused, ...
        outcome = type(exc).__name__
    return outcome, (time.perf_counter() - started) * 1000


def main() -> None:
    started_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    with httpx.Client(base_url=BASE, timeout=30) as client, \
            ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
        started = time.perf_counter()
        results = list(pool.map(lambda i: one_request(client, i), range(COUNT)))
        elapsed = time.perf_counter() - started

    latencies = sorted(ms for _, ms in results)
    outcomes = Counter(code for code, _ in results)
    p95_index = min(len(latencies) - 1, int(0.95 * len(latencies)))
    summary = {
        "started_at": started_at,
        "requests": COUNT,
        "concurrency": CONCURRENCY,
        "seconds": round(elapsed, 2),
        "requests_per_second": round(COUNT / elapsed, 2),
        "median_ms": round(statistics.median(latencies), 2),
        "p95_ms": round(latencies[p95_index], 2),
        "max_ms": round(latencies[-1], 2),
        "status_counts": dict(sorted(outcomes.items())),
        "errors": sum(n for code, n in outcomes.items() if code != "201"),
    }
    line = json.dumps(summary)
    print(line)
    if os.getenv("LOAD_OUTPUT"):
        with open(os.environ["LOAD_OUTPUT"], "a") as out:
            out.write(line + "\n")


if __name__ == "__main__":
    main()
