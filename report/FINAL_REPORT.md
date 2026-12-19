# Final Report — Campus Wallet: Transfers, Receipts, Backup and Distributed Recovery

**Course:** CSS4004 Distributed and Cloud Computing · **Student:** Nur · **RUN_ID:** `nur-endterm-01`
**Tag:** `final-release` (`git rev-parse --short final-release`; the tagged commit adds only this report, the slides and the evidence on top of the deployed and tested code at `bfd70de`)
**Run date:** 2026-12-19, 15:56–16:28 local time (UTC+05:00) · **Host:** Windows 11 Home, Intel Core i7-11800H (16 logical CPUs), 15.8 GB RAM (7.6 GiB available to Docker Desktop), Docker 29.9.3, Compose v5.7.1

> Every measured value below comes from the files in `evidence/` from the
> run on 2026-12-19 and matches `evidence/run_manifest.txt` (lab Part D1).
> Times in the evidence files are UTC unless marked otherwise.

## 1. Problem and scope

The Campus Wallet moves simulated student credits between accounts and
keeps a receipt for every transfer. Two things must never go wrong: money
must not be created, lost or spent twice, and a stored file (an upload or a
receipt) must be recoverable byte-for-byte after its original is lost.

The endterm built the file half on one node: upload → catalogue → verified
backup → simulated loss → verified restore. The final adds:

- atomic transfers with a double-entry ledger, idempotency keys and
  protection against a last-balance race;
- deterministic JSON receipts that enter the same backup pipeline;
- a three-node YugabyteDB cluster (replication factor 3) and a second
  backup worker with lease-based recovery;
- failure experiments (one and two DB nodes down), reconciliation, load
  tests at 1/5/10 clients, and a local Docker Compose deployment.

Everything runs on one machine with Docker Compose: three YugabyteDB
2026.1.3.2-b1 containers, one MinIO server (`RELEASE.2025-10-15T17-29-55Z`),
the FastAPI service and two workers (Python 3.12).

## 2. Architecture

```mermaid
flowchart LR
  C[curl / pytest / load script] -->|HTTP :8000| API[FastAPI api]
  subgraph YB[YugabyteDB RF3 — Raft group per tablet]
    Y1[(yb1)]
    Y2[(yb2)]
    Y3[(yb3)]
  end
  API -->|YSQL, multi-host URL| YB
  API -->|S3 :9000| S3[(MinIO private bucket)]
  W1[backup-worker-1] --> YB
  W2[backup-worker-2] --> YB
  W1 --> S3
  W2 --> S3
```

| Module | Responsibility |
|---|---|
| `app/main.py` | Routes, input validation, HTTP status codes, 503 on database failure |
| `app/wallet.py` | Accounts; the transfer transaction; ledger reads; reconciliation |
| `app/receipts.py` | Builds deterministic receipt JSON and uploads it |
| `app/db.py` | Connections (multi-host, connect/statement timeouts), retry of conflicting transactions, catalogue and backup-job SQL |
| `app/storage.py` | MinIO: private bucket, S3 keys, `x-amz-meta-sha256` metadata, streaming reads |
| `app/integrity.py` | SHA-256 over 64 KiB chunks; constant-time digest comparison |
| `app/worker.py` | Loop: generate one missing receipt, else claim and verify one backup job |

**Data model.** `accounts(balance CHECK ≥ 0, UNIQUE(run_id, owner_name))`,
`transfers(UNIQUE(run_id, idempotency_key), status RECEIPT_PENDING →
RECEIPT_READY)`, `ledger_entries(direction DEBIT|CREDIT)`, `files(file_kind
UPLOAD|RECEIPT, transfer_id UNIQUE when set)`, `backup_jobs(file_id UNIQUE,
lease_until, attempts)`. The endterm tables are upgraded in place by
`schema.sql` (`ADD COLUMN IF NOT EXISTS`, and the status CHECK gains
`PENDING`), so the endterm data survived the move to the cluster.

**S3 keys.** Uploads `originals/<RUN_ID>/<file_id>/<name>`, receipts
`originals/<RUN_ID>/receipts/<transfer_id>.json`, then
`backups/<RUN_ID>/<file_id>/<name>` and `restored/<RUN_ID>/<file_id>/<name>`.

## 3. The wallet transaction

`POST /transfers` runs one transaction (`wallet.create_transfer`):

1. Look up the `Idempotency-Key`. If it exists, return that transfer with
   HTTP 200 (or 409 if the key was used for a different body).
2. `SELECT … FROM accounts WHERE account_id IN (a, b) ORDER BY account_id
   FOR UPDATE` — lock both rows, always in the same order, so two opposite
   transfers cannot deadlock.
3. Check the sender's balance while holding the lock; 409 if too low.
4. Debit, credit, insert the transfer (`RECEIPT_PENDING`), insert one DEBIT
   and one CREDIT ledger entry, insert the receipt's `files` row (`PENDING`).
5. Commit. Any exception rolls back all of it.

Two safety nets sit under this: the `balance >= 0` CHECK in the schema, and
`UNIQUE(run_id, idempotency_key)`. If two requests with the same new key
race, the loser's INSERT fails with a unique violation, its transaction
rolls back completely, and it returns the winner's transfer.

YugabyteDB may abort one of two transactions that lock the same row with a
serialization error (SQLSTATE 40001). `db.run_in_transaction` retries the
whole transaction up to five times with a short back-off; on the retry it
sees the committed balance. After the last retry, or on a lost connection
or statement timeout, the API answers 503: it never reports a transfer that
did not commit.

**Results** (`evidence/b2_*`, `b3_*`):

| Check | Result |
|---|---|
| Alice 1000.00 → Bob 100.00, transfer 25.00 | HTTP 201, `RECEIPT_PENDING`; balances 975.00 / 125.00 (`b2_transfer.json`, `b2_balances.json`) |
| Ledger for that transfer | exactly two entries: DEBIT Alice 25.00, CREDIT Bob 25.00 (`b2_ledger.json`) |
| Same `Idempotency-Key` again | HTTP 200, same `transfer_id` `0d3858ef…`, balances still 975.00 / 125.00, still two ledger entries; same key with 30.00 → HTTP 409 (`b3_replay.json`) |
| Two 80.00 transfers from a 100.00 account at once | request B 201, request A 409 `Insufficient balance`; sender final 20.00, receivers 0.00 / 80.00 → `PASS: exactly one transfer posted` (`b3_race.json`) |

## 4. Receipts and backup

After the transfer commits, a worker finds the receipt row with no object,
loads the transfer and its two ledger entries, and writes JSON with sorted
keys and no timestamps: `run_id`, `transfer_id`, `idempotency_key`, sender,
receiver, amount and the ledger. The same transfer always produces the same
bytes at the same key, so a worker that crashes between the upload and the
catalogue update simply rewrites identical bytes on the next attempt, and a
receipt can never trigger a second financial transaction. The update is
`… WHERE file_id=%s AND original_key IS NULL`, so if both workers race, only
one records it, and `ON CONFLICT (file_id) DO NOTHING` keeps one backup job.

From there the receipt is an ordinary file: a worker claims the job,
re-hashes the original, copies it to `backups/`, re-hashes the copy and
marks it VERIFIED only on a match. Restore re-hashes again before it
reports RESTORED (endterm evidence still applies; the corruption test
proves a flipped bit in a backup is refused with 500).

| Check | Result (`evidence/b4_*`) |
|---|---|
| Receipt catalogue | `file_kind` RECEIPT, status BACKED_UP, job VERIFIED by worker-2 on attempt 1, 541 bytes |
| `sha256sum receipt-original.json receipt-backup.json` | both `788040a851f1926b5a07e87357dd4ecd99ad577c3a244322fdac6e68aec9da0a` = catalogue `sha256` |
| Receipt content | `nur-endterm-01`, transfer `0d3858ef-0c55-4324-86c5-f46860125458`, Alice → Bob, 25.00, key `pay-nur-endterm-01-001`, one CREDIT + one DEBIT; object `originals/nur-endterm-01/receipts/0d3858ef-….json`, backup `backups/nur-endterm-01/4841998b-…/receipt-0d3858ef-….json` (`b4_receipt_objects.txt`) |

## 5. Two workers and lease recovery

`claim_job` is one `UPDATE … RETURNING` that takes the oldest PENDING job
or a RUNNING job whose `lease_until` has passed, sets `worker_id`, a 15 s
lease and `attempts + 1`. Completion is
`UPDATE backup_jobs SET status='VERIFIED' WHERE job_id=%s AND worker_id=%s
AND status='RUNNING'`; if it matches no row, the worker rolls back and logs
`backup.completion_ignored`. So a worker that lost its lease cannot
overwrite the newer owner's result (`tests/test_lease.py`).

Experiment (`scripts/lease_demo.sh`, `WORKER_DELAY_SECONDS=10`,
`LEASE_SECONDS=15`, `evidence/b5_lease_recovery.txt`, times UTC): worker-1
claimed the job at 11:00:52 with `lease_until` 11:01:05.74 (attempts 1);
worker-1 was stopped at 11:00:55 and the job stayed RUNNING/worker-1;
worker-2 claimed it at 11:01:07.45, after the lease expired (attempts 2),
and logged `backup.verified` at 11:01:17.59 (duration 10141 ms). Final
state: VERIFIED by worker-2, attempts 2, file BACKED_UP.

## 6. Three nodes, Raft and failure experiments

With three nodes `yugabyted` raises the replication factor to 3. Every
tablet is its own Raft group with one leader and two followers, and leaders
are spread over the nodes: there is no single database leader
(`evidence/b1_cluster.txt`: yb3 led `accounts` and `transfers`, yb2 led
`ledger_entries`, yb1 led `files` and `backup_jobs`, each with two
followers). Tables created while only yb1
existed get their extra replicas from the load balancer within a minute or
two; all experiments started only after every table had three replicas.

The API connects with
`postgresql://…@yb1:5433,yb2:5433,yb3:5433/yugabyte?target_session_attrs=any`,
so libpq moves to the next node when one does not answer. A 15 s
`statement_timeout` turns a write that cannot reach a majority into an
error rather than a hang.

| Test | Action | Observation | Evidence |
|---|---|---|---|
| One DB node down | stop yb2 during 1 write/s | yb2 stopped 11:01:59–11:02:00 UTC; 1 of 70 requests failed: 503 `QueryCanceled` after the 15 s statement timeout (finished 11:02:15); the other 69 returned 201. The `ledger_entries` leader moved from yb2 to yb1; the other tablets kept their leaders | `b6_probe_one_node.txt`, `b6_before.txt`, `b6_one_down.txt` |
| Two DB nodes down | stop yb2 and yb3 | yb2+yb3 stopped 11:22:34–36 UTC; every write failed with 503 from 11:22:35 until 11:23:31 (8 requests, the first after the 15 s timeout); `/health` 503 at 11:23:21; nodes started 11:23:29–30, first 201 again at 11:23:32. Summary 82 × 201, 8 × 503, no false success | `b6_probe_two_nodes.txt` |
| Recovery | start both, wait | 3 tablet servers ALIVE, every tablet has a leader and two followers; total balance 1200.00 before and after; broken-ledger query 0 rows | `b6_recovered.txt`, `b6_reconcile_before/after.txt` |

Interpretation: RF3 needs two of three replicas to commit, so losing one
node costs at most a leader election (a few seconds for tablets whose
leader was on that node); losing two removes the majority for every
tablet, and the correct behaviour is to fail. A client timeout during the
outage is not proof of failure or success; reconciliation shows whether it
committed: 2 transfers before + 69 (one node) + 69 (first two-node attempt,
see below) + 82 (two nodes) successes = 222 transfers after, so none of
the 15 failed requests committed.

**Unplanned observation.** The first two-node attempt
(`b6_probe_two_nodes_attempt1.txt`) was started in the wrong order (the
probe began only during the outage), so it was rerun. During that attempt
yb1's `yugabyted` supervisor crashed with a Python `TypeError` while the
other two nodes were down, and yb1's YSQL stayed "Not Ready" after yb2/yb3
returned; the API kept working through yb2/yb3 thanks to the multi-host
URL. `docker compose restart yb1` brought it back, and the clean rerun is
the one in the table.

## 7. Reconciliation, tests and load

`scripts/reconcile.sh` runs the lab's two queries: total balance per run,
and every transfer whose ledger is not exactly one DEBIT and one CREDIT
netting to zero. `GET /reconcile` returns the same for this RUN_ID.

| Check | Result |
|---|---|
| Total balance before / after all failure tests | 1200.00 / 1200.00 (5 accounts) |
| Broken-ledger query | 0 rows; `GET /reconcile` → `"unbalanced_transfers":[]` |
| `pytest tests/test_integration.py` (Part C, 6 tests) | 6 passed in 6.25s |
| `pytest tests/` (27 tests) | 27 passed in 22.42s |

The 27 tests cover the six Part C tests, the endterm edge cases (bad input,
path traversal, one-bit corruption, PDF/PNG recovery), transfer atomicity,
invalid transfers, duplicate owners, idempotency misuse, five concurrent
requests with one key (exactly one 201), the last-balance race,
deterministic receipt bytes, receipt restore, balance conservation and the
lease guard.

Load (`scripts/load_transfers.py`, 50 transfers of 1.00 per level, same
sender and receiver, `evidence/b9_load.jsonl`):

| Clients | Requests/s | Median ms | p95 ms | Errors |
|---|---|---|---|---|
| 1 | 4.77 | 207.5 | 238.0 | 0 |
| 5 | 15.23 | 309.9 | 402.2 | 0 |
| 10 | 14.94 | 565.2 | 1119.0 | 0 |

```mermaid
xychart-beta
  title "Transfers per second by concurrent clients"
  x-axis [1, 5, 10]
  y-axis "requests/s"
  bar [4.77, 15.23, 14.94]
```

Every request locks the same two account rows, so transfers serialise on
those locks; above a few clients, extra concurrency mostly adds waiting and
conflict retries, so latency rises faster than throughput. Spreading load
over many accounts would scale differently; this test measures the worst
case for one hot account pair.

## 8. Local deployment

The deployment is a clean clone of the repository (commit `bfd70de`, the
code tagged `final-release`), a `.env` filled from `.env.example`, and `docker compose --profile cluster up -d
--build` (7 services). All host ports bind to 127.0.0.1; yb2/yb3 publish
none. Named volumes `yb1-data`, `yb2-data`, `yb3-data`, `minio-data` keep
state: after `down` and `up` (without `-v`) `/reconcile` was identical
(`evidence/b8_before/after_redeploy.json`: 31 accounts, 240 transfers,
total 5631.00, no unbalanced transfers, both times; the endterm
`sample.txt` row was still there). The smoke test (`b8_smoke_demo.txt`)
printed `RESTORE TEST PASSED`, and one transfer returned 201.

The clean clone also exposed a Windows-only bug: with Git's
`core.autocrlf=true` the clone rewrote line endings in the PDF fixture
(its SHA-256 changed) and in the shell scripts. A `.gitattributes` file
(binary fixtures, LF for scripts and code) fixed it before deployment.

Building the deployment
exposed one bug that the single-node setup never hit: yb2/yb3 waited for
yb1 to be *healthy*, but after a full stop yb1 cannot answer SQL until a
majority of masters is back, so the stack deadlocked. They now wait only
for yb1 to be *started*.

A volume is not a backup: it survives container replacement, not deleting
the volume or losing the disk. The MinIO backup and the restore procedure
are separate recovery mechanisms.

## 9. Limitations

- **One host.** Three DB containers demonstrate process and container
  failure and Raft, not machine, disk or site failure.
- **One MinIO server, one bucket.** Originals and backups share a disk;
  a real system would replicate to another bucket on other hardware.
- **No DB–S3 atomicity.** The transfer and the receipt row commit together;
  the receipt object is written later. Deterministic receipts make retries
  safe, but a receipt can lag behind its transfer. An upload's object is
  written before its catalogue row, so a crash between them can leave an
  orphan object.
- **Hot-row contention.** Transfers on one account serialise; heavy use of
  one account limits throughput and causes retries.
- **Ambiguous timeouts.** A client that times out does not know whether its
  transfer committed; resending with the same `Idempotency-Key` is the
  correct, safe answer.
- **Integrity checked on backup and restore only;** there is no periodic
  scrub of stored backups.
- **One shared admin token;** reads are open on localhost.
- **Slow writes with one node stopped, seen in the defense rehearsal.** In
  `evidence/defense_6_db_node.txt` every write still returned 201 with yb2
  stopped, but each took about 8 s (one 503 at the start). The cause is
  name resolution: the API opens a new connection per transaction, psycopg
  resolves all three host names first, and Docker's DNS needs about 4 s to
  fail for a stopped container (`getaddrinfo('yb2')` → `gaierror` after
  3950 ms, measured in the api container). B6's one-node run did not show
  it. Fixed IP addresses or a connection pool would remove the delay.

## 10. Contributions and AI-assistance disclosure

I (Nur) chose the scope and design rules and ran the endterm steps A1–A5
on my own machine. I used
Claude (Anthropic) to draft the wallet, receipt and cluster code from the
lab's Part C reference, the tests, the helper scripts, this report outline,
the slides outline and the runbooks. Claude also rehearsed the full run in
a sandbox, which found the cluster restart deadlock described in §8. I
reviewed every file, can explain each transaction, lock, lease condition,
S3 key and checksum comparison, and all results above come from the run on
my own machine on 2026-12-19. Claude assisted with running the final-project
experiments (B1–B9, in Docker on my machine) and with making the
final-project commits, each one right after its step passed.

Changes against the Part C reference, each covered by a test: a replayed
`Idempotency-Key` returns HTTP 200 (the reference returned 201, which its
own test rejects); a reused key with a different body returns 409;
conflicting transactions are retried; database failures return 503;
statement and connect timeouts; endterm tables upgraded in place; yb2/yb3
start-order fix; health-checked services bound to 127.0.0.1.

**What I learned.** A copy is not a backup until it has been re-read and
hashed. Idempotency needs a database constraint, not only a lookup. Lock
order matters as much as locking. Raft tolerates one failure out of three
per tablet, and the honest response to a lost majority is an error. A
client timeout is ambiguous, and only reconciliation answers it. Restart
order is part of a distributed system's correctness (the deadlock in §8).

**Sources**
1. Campus Wallet, Receipt Backup and Recovery — Full Lab Tutorial (CSS4004), Parts A–D.
2. YugabyteDB, "Quick start: Docker" — https://docs.yugabyte.com/stable/quick-start/docker/
3. YugabyteDB, "Scaling with YugabyteDB" tutorial — https://docs.yugabyte.com/stable/develop/tutorials/build-and-learn/chapter2-scaling-with-yugabytedb/
4. YugabyteDB, `yugabyted` reference — https://docs.yugabyte.com/stable/reference/configuration/yugabyted/
5. YugabyteDB, `yb-admin` reference — https://docs.yugabyte.com/stable/admin/yb-admin/
6. YugabyteDB, "Replication" (Raft, per-tablet leaders) — https://docs.yugabyte.com/stable/architecture/docdb-replication/replication/
7. MinIO documentation — https://docs.min.io/
8. psycopg 3 documentation (errors, multi-host connection strings) — https://www.psycopg.org/psycopg3/docs/
9. FastAPI documentation — https://fastapi.tiangolo.com/

## Appendix A: contribution record

Commit history: `git log --oneline --decorate endterm..final-release` (9
commits after the endterm tag, 18 in total, all on 2026-12-19 between
15:59 and the tag, each made right after the step it belongs to passed;
the extra commit is the `.gitattributes` fix found during B8). Day-by-day work log:
`report/WORK_LOG.md`.

## Appendix B: run manifest

`evidence/run_manifest.txt` is generated by `scripts/collect_manifest.sh`
after the `final-release` tag (it records the final commit hash, so it is
submitted next to this report rather than committed).
