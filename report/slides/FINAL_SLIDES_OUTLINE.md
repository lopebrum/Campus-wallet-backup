# Final project — 12 slides (10-minute demo + viva)

12 slides in the lab's required order, which also covers every item of
the final spec's list. Put screenshots from your own `evidence/` where it
says so; every screenshot must show your RUN_ID.

| Final spec item | Slide(s) here |
|---|---|
| (1) Problem | 1 |
| (2) Architecture | 2 (+ 3: endterm subsystem inside it) |
| (3) Wallet + double-entry ledger | 4 |
| (4) Idempotency & concurrency | 5 |
| (5) Receipts & backup | 6 |
| (6) Worker lease recovery | 7 |
| (7) Distributed DB & Raft experiments | 8 |
| (8) Performance results | 10 |
| (9) Deployment | 9 |
| (10) Limitations & what you learned | 11 |
| Contributions (grading B3) | 12 |

Defense order: live demo first (`bash scripts/defense_demo.sh`), then these
slides, then the viva.

---

## Slide 1 — Problem, scope, RUN_ID, objective

**On the slide**
- *Campus Wallet: Transfers, Receipts, Backup and Distributed Recovery* · Nur · RUN_ID `nur-endterm-01` · tag `final-release` @ `<commit>`
- Problem: money must not be created, lost or spent twice; every receipt and file must be recoverable byte-for-byte
- Objective: atomic wallet + verified receipt backup on a 3-node RF3 cluster with 2 workers, tested under failure and load

**Speaker notes**
"The endterm proved I can lose a file and get it back identical. The final
puts money on top: every transfer is atomic, every transfer gets a receipt,
and the receipt goes through the same verified backup. Then I break the
database on purpose and show the numbers still add up."

---

## Slide 2 — Integrated architecture

```mermaid
flowchart LR
  C[client] -->|:8000| API[FastAPI]
  API -->|YSQL yb1,yb2,yb3| YB[(YugabyteDB RF3)]
  API -->|S3 :9000| S3[(MinIO private bucket)]
  W1[worker-1] --> YB
  W2[worker-2] --> YB
  W1 --> S3
  W2 --> S3
```

- 7 Compose services, one Docker host, all ports on 127.0.0.1
- Tables: accounts · transfers · ledger_entries · files · backup_jobs

**Speaker notes**
"Same API, same MinIO; the database becomes three nodes and there are two
workers. The connection string lists all three nodes so the driver can move
on if one is down."

---

## Slide 3 — Endterm result carried forward

- `originals/ → backups/ → restored/` with `x-amz-meta-sha256`
- Worker: hash original → copy → hash backup → VERIFIED
- Screenshot: `sha256sum sample.txt restored-copy.txt` (both `bcbc4796…fc88`) + `RESTORE TEST PASSED`
- Flipped one bit in a backup → restore refused with 500 (test)

**Speaker notes**
"Nothing in the file pipeline changed except that receipts now use it too.
The endterm data was upgraded in place when I moved to three nodes."

---

## Slide 4 — Atomic transfer and double-entry ledger

```mermaid
sequenceDiagram
  participant A as API
  participant D as YugabyteDB
  A->>D: BEGIN
  A->>D: key seen? → return first transfer (200)
  A->>D: SELECT both accounts ORDER BY id FOR UPDATE
  A->>D: balance ≥ amount? else 409
  A->>D: UPDATE sender −, receiver +
  A->>D: INSERT transfer, DEBIT, CREDIT, receipt row PENDING
  A->>D: COMMIT (any error → ROLLBACK all)
```

- Screenshot: balances 975.00 / 125.00 and `/ledger/{id}` with one DEBIT, one CREDIT

**Speaker notes**
"Six writes, one commit. Locks always in account_id order, so A→B and B→A
at the same time can't deadlock. A 40001 conflict retries the whole
transaction; if it still can't commit, the client gets 503, never a fake 201."

---

## Slide 5 — Idempotency and the last-balance race

- Same `Idempotency-Key` → HTTP 200, same `transfer_id`, no second ledger pair
- Same key, different amount → 409
- Race: 100.00 account, two 80.00 transfers at once → `201` + `409 Insufficient balance`, final **20.00** (not −60.00)
- Screenshot: `scripts/race_last_balance.py` output

**Speaker notes**
"The unique constraint on (run_id, idempotency_key) is the real guarantee;
the lookup is just the fast path. The race is decided by the row lock: the
second transaction sees 20.00 and refuses."

---

## Slide 6 — Deterministic receipt + MinIO backup

- Worker builds JSON from committed rows: sorted keys, no timestamps
- Key `originals/<RUN_ID>/receipts/<transfer_id>.json` → same bytes on every retry
- `UPDATE … WHERE original_key IS NULL` → only one worker records it
- Screenshot: `cat receipt-original.json` + `sha256sum receipt-original.json receipt-backup.json`

**Speaker notes**
"DB and S3 can't commit together, so I made the second step safe to repeat.
A crash mid-receipt just rewrites the same object, and receipts never touch
balances."

---

## Slide 7 — Two-worker lease recovery

- Claim: `UPDATE … SET worker_id, lease_until=now()+15s, attempts+1 WHERE PENDING OR lease expired`
- Complete: `… WHERE job_id AND worker_id=me AND status='RUNNING'`
- Screenshot: `evidence/b5_lease_recovery.txt` — RUNNING/worker-1 → worker-1 stopped → VERIFIED/worker-2, attempts 1 → 2

**Speaker notes**
"Worker-2 can't touch the job until the lease expires. If worker-1 wakes up
late, its completion UPDATE matches zero rows because worker_id is in the
WHERE clause. There's a test for exactly that."

---

## Slide 8 — Three nodes, per-tablet Raft, failures

- `yb_servers()` = 3 nodes · Replication Factor 3
- Each tablet: 1 leader + 2 followers; leaders spread over nodes (screenshot `cluster_status.sh`)

| Test | Result (yours) |
|---|---|
| yb2 down | 1 of 70 writes 503 at 16:02:15 (15 s timeout), then all 201; `ledger_entries` leader yb2 → yb1 |
| yb2 + yb3 down | every write 503 from 16:22:35 to 16:23:31; /health 503; 82 × 201, 8 × 503 |
| Recovery | all ALIVE; total 1200.00 before and after; 0 broken transfers |

**Speaker notes**
"There's no single database leader: each tablet elects its own. One node
down: the tablets it led elect a new leader in seconds. Two down: no
majority, so writes fail, and they fail honestly."

---

## Slide 9 — Local deployment, credentials, networking

- Clean clone at `final-release` → `.env` from `.env.example` → `docker compose --profile cluster up -d --build`
- Secrets only in `.env` (git-ignored); MinIO bucket private (anonymous GET → 403)
- Volumes yb1/yb2/yb3/minio-data: `down` + `up` → `/reconcile` identical
- Bug found here: yb2/yb3 waited for yb1 *healthy*, yb1 needs their masters → deadlock; fixed with `service_started`

**Speaker notes**
"A volume survives a restart, not a lost disk. That's why the MinIO backup
and restore exist as a separate mechanism."

---

## Slide 10 — Tests, load results, one graph

- `pytest tests/` → `<27 passed>`; Part C `<6 passed>`
- Load (50 × 1.00 per level): table + bar chart of req/s for 1, 5, 10 clients
- p95 latency rises with clients: all requests lock the same two rows

**Speaker notes**
"These are worst-case numbers: one hot account pair. More clients mostly
means more waiting on the same row locks."

---

## Slide 11 — Limitations and what I learned

- One host: container failure, not machine/disk/site failure
- One MinIO server/bucket: originals and backups share a disk
- DB ↔ S3 not atomic: receipt may lag; upload crash can orphan an object
- Hot accounts serialise; a client timeout is ambiguous → retry with the same key
- No periodic scrub of backups; one shared admin token

**What I learned**
- A copy is not a backup until it is re-read and hashed
- Idempotency needs a UNIQUE constraint, not just a lookup; lock order prevents deadlocks
- Raft: majority per tablet; losing it must mean an error, and reconciliation settles ambiguous timeouts
- Restart order is part of correctness (the yb1/yb2/yb3 deadlock)

---

## Slide 12 — Contributions and conclusion

- My work: scope, design rules, every run and experiment, all evidence, all commits (`git log --oneline endterm..final-release`)
- AI assistance: Claude drafted code, tests, scripts and docs from the Part C reference; I reviewed and can explain every line
- Conclusion: value is conserved through failures; every receipt and file is restorable with a proven hash

- Work log: `report/WORK_LOG.md`; history: `git log --oneline endterm..final-release`

**Live demo** (before the slides): `bash scripts/defense_demo.sh` — 7 steps
with a pause before each: health → transfer + ledger → idempotent retry →
receipt + backup + restore → worker crash → yb2 down/up → redeploy.
