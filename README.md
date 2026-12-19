# Campus Wallet — Transfers, Receipts, Backup and Recovery

CSS4004 Distributed and Cloud Computing. One repository, two assessments:

- **Endterm (40 pts, tags `endterm`, `endterm-pre-defense`):** upload a file,
  catalogue it with its SHA-256, back it up with a verifying worker, lose the
  original, restore it byte-identical. Walkthrough: [RUNBOOK.md](RUNBOOK.md).
- **Final (100 pts, tag `final-release`):** atomic wallet transfers with a
  double-entry ledger and idempotency keys, deterministic JSON receipts that
  go through the same backup pipeline, a three-node YugabyteDB (RF3) cluster,
  two backup workers with lease recovery, Raft failure experiments, load
  tests and a local Compose deployment. Walkthrough: [RUNBOOK_FINAL.md](RUNBOOK_FINAL.md).

```
client ──► FastAPI ──► YugabyteDB yb1 · yb2 · yb3 (RF3, Raft per tablet)
              │          accounts · transfers · ledger_entries · files · backup_jobs
              │
              └──► MinIO (one private bucket)
                    originals/<RUN_ID>/<file_id>/<name>        uploads
                    originals/<RUN_ID>/receipts/<transfer_id>.json   receipts
                        │  backup-worker-1 / -2: receipt ► claim ► hash ► copy ► hash ► VERIFIED
                        ▼
                    backups/<RUN_ID>/<file_id>/<name>
                        │  POST /restore: copy ► hash ► RESTORED
                        ▼
                    restored/<RUN_ID>/<file_id>/<name>
```

A transfer and its PENDING receipt row commit together in YugabyteDB; the
receipt object is written to MinIO afterwards by a worker. YugabyteDB and
MinIO do **not** commit atomically: the receipt is deterministic so a retry
rewrites the same bytes, and it never moves money.

## Prerequisites

- Docker Desktop (or Docker Engine + Compose v2)
- `curl`, and `sha256sum` (Linux/WSL) or `shasum -a 256` (macOS)
- AWS CLI v2 for the A1/A3/A4 S3 commands (or the Docker fallback in [RUNBOOK.md](RUNBOOK.md))
- For the three-node cluster: about 2 GB free RAM for Docker (the rehearsal
  used ~1.3 GB); the lab recommends 8 GB free on the machine

## Quick start

```bash
cp .env.example .env          # then edit ADMIN_TOKEN and AWS_SECRET_ACCESS_KEY
set -a; source .env; set +a   # load .env into this shell BEFORE docker compose
docker compose --profile cluster up --build -d   # 7 services (drop the profile for the endterm 4)
curl http://localhost:8000/health   # {"status":"ok","run_id":"nur-endterm-01"}
./scripts/demo.sh                   # upload -> backup -> loss -> restore
docker compose exec api pytest -q tests/                 # 27 tests
docker compose exec api python scripts/race_last_balance.py
bash scripts/defense_demo.sh        # the 7-step live defense
```

Before submitting, work through [SUBMISSION_CHECKLIST.md](SUBMISSION_CHECKLIST.md)
(maps the 2026-12-19 rubric to files). A1–A5 with expected output: [RUNBOOK.md](RUNBOOK.md). B1–B9, failure
experiments, load tests and the 10-minute demo: [RUNBOOK_FINAL.md](RUNBOOK_FINAL.md).

## Layout

| Path | Role |
|---|---|
| `app/config.py` | Settings from environment variables |
| `app/schema.sql` | `files`, `backup_jobs`, `accounts`, `transfers`, `ledger_entries` (+ in-place upgrade of endterm tables) |
| `app/db.py` | Connection (multi-host, timeouts), `run_in_transaction` retry, catalogue and job SQL |
| `app/wallet.py` | Accounts, atomic transfer (row locks, idempotency, ledger, receipt row), reconciliation |
| `app/receipts.py` | Deterministic receipt JSON and its upload |
| `app/storage.py` | MinIO client: private bucket, S3 keys, `x-amz-meta-sha256` |
| `app/integrity.py` | Streaming SHA-256 (64 KiB chunks), constant-time compare |
| `app/jsonlog.py` | One-line JSON logs (`event`, `file_id`, `sha256`, `duration_ms`) |
| `app/main.py` | FastAPI routes |
| `app/worker.py` | Worker loop: receipts first, then leased backup jobs |
| `scripts/simulate_loss.py` | Deletes one `originals/` object (refuses anything else) |
| `scripts/demo.sh` | Rehearsal of A3 + A4, writes `evidence/` |
| `scripts/collect_manifest.sh` | Writes `evidence/run_manifest.txt` |
| `scripts/race_last_balance.py` | B3: two 80.00 transfers race for the last 100.00 |
| `scripts/defense_demo.sh` | The live defense in the spec's order, one pause per step |
| `scripts/lease_demo.sh` | B5: worker-1 stopped mid-job, worker-2 reclaims the lease |
| `scripts/probe_writes.py` | B6: one transfer per second with timestamp, status and latency |
| `scripts/load_transfers.py` | B9: N transfers with C concurrent clients, JSON summary |
| `scripts/cluster_status.sh` | yb_servers(), RF, tablet servers, leader/followers per table |
| `scripts/reconcile.sh` | B7: total balance and broken-ledger query |
| `scripts/init_git_history.sh` | Endterm history: 9 commits + endterm tags |
| `scripts/final_git_commits.sh` | Final history: 8 commits on top + `final-release` |
| `tests/test_integration.py` | The six Part C tests |
| `tests/test_edge_cases.py` | Bad input, silent corruption, PDF/PNG recovery |
| `tests/test_wallet.py` | Atomicity, races, idempotency misuse, receipts, reconciliation |
| `tests/test_lease.py` | A stale worker cannot complete or fail a job it lost |
| `report/` | Endterm `REPORT.md`, final `FINAL_REPORT.md`, `WORK_LOG.md`, both slide outlines |

## API

| Method | Route | Codes |
|---|---|---|
| GET | `/health` | 200, 503 |
| POST | `/accounts` (JSON `owner_name`, `initial_balance`) | 201, 401, 409, 422 |
| GET | `/accounts` | 200 |
| POST | `/transfers` (JSON + `Idempotency-Key` header) | 201 new, 200 replay, 401, 404, 409, 422 |
| GET | `/transfers/{transfer_id}` | 200, 404 |
| GET | `/ledger/{transfer_id}` | 200, 404 |
| GET | `/reconcile` | 200 |
| POST | `/files?owner_name=…` (multipart `file`) | 201, 401, 413, 422 |
| GET | `/files` | 200 |
| GET | `/files/{file_id}` | 200, 404, 422 |
| GET | `/files/{file_id}/download/{original\|backup\|restored}` | 200, 404, 422 |
| POST | `/files/{file_id}/restore` | 200, 401, 404, 409, 500 |

Mutating routes require the `X-Admin-Token` header. Any route answers 503
when YugabyteDB cannot serve it (for example without a Raft majority).

## Security

- `.env` is git-ignored; only `.env.example` with placeholders is committed.
- The bucket has no anonymous policy (the app removes any at startup), so an
  unsigned GET returns `403 AccessDenied`.
- Every published port binds to `127.0.0.1`, so nothing is reachable from the
  network; yb2 and yb3 publish no ports at all.
- MinIO is pinned to `RELEASE.2025-10-15T17-29-55Z`, YugabyteDB to `2026.1.3.2-b1`.
