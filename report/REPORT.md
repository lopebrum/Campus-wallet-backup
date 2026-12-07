# Endterm Report — Campus Wallet File Backup and Recovery

**Course:** CSS4004 Distributed and Cloud Computing · **Student:** Nur · **RUN_ID:** `nur-endterm-01`
**Tag:** `endterm` / `endterm-pre-defense` · **Commit:** 16a20af

## 1. Goal and scope

Store an uploaded file, keep a verified backup copy, survive the loss of the
original, and prove that the restored bytes are identical. Endterm scope is
one YugabyteDB node, one MinIO server and one backup worker, all on Docker
Compose on one laptop. Wallet transfers, receipts, a 3-node cluster and a
second worker belong to the final project and are not implemented.

## 2. Architecture

```mermaid
flowchart LR
  C[curl / pytest] -->|HTTP :8000| API[FastAPI api]
  API -->|YSQL :5433| DB[(YugabyteDB yb1<br/>files, backup_jobs)]
  API -->|S3 :9000| S3[(MinIO bucket<br/>nur-endterm-01-files)]
  W[backup-worker-1] -->|claim job / mark VERIFIED| DB
  W -->|hash, copy, hash| S3
```

| Component | Responsibility |
|---|---|
| `app/main.py` | HTTP routes; validates input; writes object first, then catalogue |
| `app/db.py` | Catalogue repository: all SQL, one short transaction per function |
| `app/storage.py` | MinIO access; private bucket; `x-amz-meta-sha256` on every object |
| `app/integrity.py` | SHA-256 over 64 KiB chunks; `hmac.compare_digest` for comparisons |
| `app/worker.py` | Leased job loop: verify original → copy → verify backup → VERIFIED |

**S3 keys** (one private bucket): `originals/<RUN_ID>/<file_id>/<name>`,
`backups/<RUN_ID>/<file_id>/<name>`, `restored/<RUN_ID>/<file_id>/<name>`.
The UUID `file_id` keeps two uploads with the same name apart, and the
RUN_ID prefix ties every object to this run.

**State machines.** File: `UPLOADED → BACKED_UP → RESTORED`.
Backup job: `PENDING → RUNNING → VERIFIED`; an error sends it back to
`PENDING`, and after 3 attempts to `FAILED`.

## 3. Workflow: upload → catalogue → backup → loss → restore

```mermaid
sequenceDiagram
  participant U as Client
  participant A as API
  participant D as YugabyteDB
  participant S as MinIO
  participant W as Worker
  U->>A: POST /files (sample.txt)
  A->>S: PUT originals/... (meta sha256)
  A->>D: INSERT files UPLOADED + backup_jobs PENDING (one txn)
  A-->>U: 201 {file_id, sha256}
  W->>D: claim job (RUNNING, lease 15 s)
  W->>S: GET original, hash = catalogue?
  W->>S: COPY to backups/...
  W->>S: GET backup, hash = catalogue?
  W->>D: job VERIFIED + file BACKED_UP (one txn)
  Note over S: original deleted (simulate_loss.py)
  U->>A: POST /files/{id}/restore
  A->>S: COPY backups/... to restored/...
  A->>S: GET restored, hash = catalogue?
  A->>D: file RESTORED
  A-->>U: 200 {status: RESTORED, sha256}
```

1. **Upload.** The API rejects a missing token (401), an empty file (422)
   and anything over 5 MiB (413). It hashes the bytes, stores the object
   with the hash as metadata, then inserts the catalogue row and a PENDING
   job in one transaction. If the insert fails the object is deleted.
2. **Backup.** The worker claims the oldest PENDING job (or a RUNNING job
   whose lease expired) with a single `UPDATE … RETURNING`. It re-hashes the
   original, copies it server-side, downloads the copy and hashes it again.
   Only when both hashes equal the catalogue value does it set the job to
   VERIFIED and the file to BACKED_UP, in one transaction that also checks
   it still owns the job.
3. **Loss.** `scripts/simulate_loss.py` deletes only an `originals/` key; it
   refuses any other prefix.
4. **Restore.** Requires a VERIFIED job. The API copies the backup to
   `restored/`, hashes the result and only then marks the file RESTORED.
   On a mismatch it deletes the bad copy and returns 500.

## 4. Results (2026-12-07, 21:15, UTC+05:00 Asia/Almaty)

| Check | Result |
|---|---|
| `/health` | `{"status":"ok","run_id":"nur-endterm-01"}` |
| `sha256sum sample.txt` (44 bytes) | `bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88` |
| Catalogue after backup | file `BACKED_UP`, job `VERIFIED`, attempts 1 |
| Backup object hash / metadata | same digest / `{"sha256": "bcbc4796…fc88"}` |
| `head-object` on original after loss | `404 Not Found` |
| Restored copy | same digest; `cmp` → `RESTORE TEST PASSED` |
| Anonymous `GET` on the bucket | `403 AccessDenied` |
| `pytest …::test_upload_backup_loss_and_restore` | 1 passed in 1.92s |
| `pytest tests/` (11 tests) | 11 passed in 10.92s |

The three extra tests in `tests/test_edge_cases.py` cover: (1) invalid
requests (empty, oversize, no token, no file, bad IDs, path-traversal names)
fail with clear 4xx codes; (2) flipping one bit of a backup object, while
keeping its metadata, is caught on restore (500, nothing published, status
unchanged); (3) a PDF and a PNG receipt are restored byte-identical after
their originals are deleted.

Raw output is in `evidence/` and the run manifest is in the appendix.

## 5. Limitations of the single-node endterm

- **One host, one disk.** Originals and backups live in the same MinIO
  bucket on the same Docker volume. This protects against losing an object,
  not against losing the disk or the laptop. A real system would back up to
  a second bucket on separate hardware or another site.
- **Single points of failure.** One YugabyteDB node, one MinIO server and one
  worker: if any stops, uploads or backups stop until it is restarted. The
  final project adds nodes and a second worker.
- **No atomicity across DB and S3.** The object is written before the
  catalogue row; a crash between the two can leave an orphan object (the API
  deletes it on a normal error, but not on a process crash).
- **Checks happen at backup and restore time only.** Corruption that occurs
  later is caught when someone restores, not proactively; there is no
  periodic scrub.
- **Whole-file reads in the API.** Uploads up to 5 MiB are held in memory;
  the worker and restore paths stream in 64 KiB chunks.
- **Admin token, not user accounts.** One shared token protects writes; reads
  are open on localhost.

## 6. Contributions and AI-assistance disclosure

I used Claude (Anthropic) to help generate the project code, tests, runbook and
a draft of this report, based on the lab's Part C reference. I then set up and
ran the full stack on my own machine on 7 December 2026 (UTC+05:00), executed
steps A1 to A5 from the runbook, produced the evidence in `evidence/`, and made
the git commits. I studied the code in order to explain the upload, catalogue,
checksum, backup and restore flow in the defense. All results in this report
come from my own run.

## Appendix: run manifest

```
============================= test session starts ==============================
platform linux -- Python 3.12.16, pytest-8.3.5, pluggy-1.7.0 -- /usr/local/bin/python3.12
cachedir: .pytest_cache
rootdir: /service
plugins: anyio-4.16.0
collecting ... collected 11 items

tests/test_edge_cases.py::test_empty_upload_is_rejected PASSED           [  9%]
tests/test_edge_cases.py::test_upload_without_token_is_rejected PASSED   [ 18%]
tests/test_edge_cases.py::test_oversize_upload_is_rejected PASSED        [ 27%]
tests/test_edge_cases.py::test_missing_file_field_is_rejected PASSED     [ 36%]
tests/test_edge_cases.py::test_unknown_ids_and_bad_copy_kind PASSED      [ 45%]
tests/test_edge_cases.py::test_path_traversal_name_stays_inside_prefix PASSED [ 54%]
tests/test_edge_cases.py::test_corrupted_backup_is_detected_on_restore PASSED [ 63%]
tests/test_edge_cases.py::test_receipt_recovers_byte_identical[receipt_almaty_cafe.pdf] PASSED [ 72%]
tests/test_edge_cases.py::test_receipt_recovers_byte_identical[university_bookstore_invoice.png] PASSED [ 81%]
tests/test_integration.py::test_health PASSED                            [ 90%]
tests/test_integration.py::test_upload_backup_loss_and_restore PASSED    [100%]

============================= 11 passed in 10.92s ==============================

```
