# Campus Wallet — File Backup and Recovery (Endterm)

CSS4004 Distributed and Cloud Computing, endterm pre-defense (Part A, single node).

The service accepts a file upload, stores the original in MinIO (a local
S3-compatible object store), records it in a YugabyteDB catalogue with its
SHA-256, and a background worker copies it to a backup key and verifies the
copy byte-for-byte by hash. If the original is lost, a verified backup is
restored and checked again before it is served.

```
client ──► FastAPI ──► YugabyteDB (files, backup_jobs)
              │
              └──► MinIO  originals/<RUN_ID>/<file_id>/<name>
                              │  backup worker: hash ► copy ► hash ► VERIFIED
                              ▼
                     backups/<RUN_ID>/<file_id>/<name>
                              │  POST /restore: copy ► hash ► RESTORED
                              ▼
                     restored/<RUN_ID>/<file_id>/<name>
```

Out of scope for the endterm (final project only): wallet transfers, ledger,
receipt generation, extra DB nodes, a second worker and Raft experiments.

## Prerequisites

- Docker Desktop (or Docker Engine + Compose v2)
- `curl`, and `sha256sum` (Linux/WSL) or `shasum -a 256` (macOS)
- AWS CLI v2 for the A1/A3/A4 S3 commands (or the Docker fallback in [RUNBOOK.md](RUNBOOK.md))

## Quick start

```bash
cp .env.example .env          # then edit ADMIN_TOKEN and AWS_SECRET_ACCESS_KEY
set -a; source .env; set +a   # load .env into this shell BEFORE docker compose
docker compose up --build -d
curl http://localhost:8000/health   # {"status":"ok","run_id":"nur-endterm-01"}
./scripts/demo.sh                   # upload -> backup -> loss -> restore
docker compose exec api pytest -q tests/
```

The full A1–A5 walkthrough with expected output is in [RUNBOOK.md](RUNBOOK.md).

## Layout

| Path | Role |
|---|---|
| `app/config.py` | Settings from environment variables |
| `app/schema.sql` | `files` and `backup_jobs` tables |
| `app/db.py` | Catalogue repository: every SQL statement lives here |
| `app/storage.py` | MinIO client: private bucket, S3 keys, `x-amz-meta-sha256` |
| `app/integrity.py` | Streaming SHA-256 (64 KiB chunks), constant-time compare |
| `app/jsonlog.py` | One-line JSON logs (`event`, `file_id`, `sha256`, `duration_ms`) |
| `app/main.py` | FastAPI routes |
| `app/worker.py` | Backup worker loop |
| `scripts/simulate_loss.py` | Deletes one `originals/` object (refuses anything else) |
| `scripts/demo.sh` | Rehearsal of A3 + A4, writes `evidence/` |
| `scripts/collect_manifest.sh` | Writes `evidence/run_manifest.txt` |
| `tests/test_integration.py` | Part C endterm tests |
| `tests/test_edge_cases.py` | Bad input, silent corruption, receipt recovery |
| `report/` | `REPORT.md` and `slides/SLIDES_OUTLINE.md` |

## API

| Method | Route | Codes |
|---|---|---|
| GET | `/health` | 200, 503 |
| POST | `/files?owner_name=…` (multipart `file`) | 201, 401, 413, 422 |
| GET | `/files` | 200 |
| GET | `/files/{file_id}` | 200, 404, 422 |
| GET | `/files/{file_id}/download/{original\|backup\|restored}` | 200, 404, 422 |
| POST | `/files/{file_id}/restore` | 200, 401, 404, 409, 500 |

Mutating routes require the `X-Admin-Token` header.

## Security

- `.env` is git-ignored; only `.env.example` with placeholders is committed.
- The bucket has no anonymous policy (the app removes any at startup), so an
  unsigned GET returns `403 AccessDenied`.
- Every published port binds to `127.0.0.1`, so nothing is reachable from the network.
- MinIO is pinned to `RELEASE.2025-10-15T17-29-55Z`, YugabyteDB to `2026.1.3.2-b1`.
