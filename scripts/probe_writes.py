"""B6 failure probe: one small transfer per second, one line per attempt.

    docker compose exec -e SENDER_ID -e RECEIVER_ID api python scripts/probe_writes.py

Run it while you stop yb2 (or yb2 + yb3). Each line has a timestamp, the
HTTP status (or the client error) and the latency, which is the "error
responses and timestamps" evidence the failure table asks for. Ctrl-C stops
it and prints a summary; PROBE_COUNT=N stops after N requests.
"""
import os
import time
import uuid
from collections import Counter
from datetime import datetime

import httpx

BASE = os.getenv("API_URL", "http://localhost:8000")
HEADERS = {"X-Admin-Token": os.environ["ADMIN_TOKEN"]}
BODY = {"from_account": os.environ["SENDER_ID"], "to_account": os.environ["RECEIVER_ID"],
        "amount": os.getenv("AMOUNT", "1.00")}
INTERVAL = float(os.getenv("PROBE_INTERVAL", "1"))
COUNT = int(os.getenv("PROBE_COUNT", "0"))  # 0 = run until Ctrl-C


def main() -> None:
    seen: Counter = Counter()
    with httpx.Client(base_url=BASE, timeout=30) as client:
        try:
            while COUNT == 0 or sum(seen.values()) < COUNT:
                started = time.perf_counter()
                try:
                    response = client.post("/transfers", json=BODY, headers={
                        **HEADERS, "Idempotency-Key": f"probe-{uuid.uuid4()}"})
                    outcome = str(response.status_code)
                    detail = "" if response.status_code == 201 else response.text[:120]
                except httpx.HTTPError as exc:
                    outcome, detail = type(exc).__name__, str(exc)[:120]
                ms = (time.perf_counter() - started) * 1000
                seen[outcome] += 1
                stamp = datetime.now().astimezone().isoformat(timespec="seconds")
                print(f"{stamp} {outcome:>4} {ms:8.1f} ms {detail}", flush=True)
                time.sleep(max(0.0, INTERVAL - ms / 1000))
        except KeyboardInterrupt:
            pass
    print(f"\nsummary: {dict(seen)}")


if __name__ == "__main__":
    main()
