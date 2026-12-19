# Final project runbook: B1 → B9, with expected output

Same rules as the endterm [RUNBOOK.md](RUNBOOK.md): one terminal, repository
root, and `set -a; source .env; set +a` before any `docker compose` command.
Values in `<angle brackets>` change on every run.

Every "Rehearsal" block shows what this exact code printed when it was run
end to end on a 4-CPU / 16 GB Linux Docker host on 2026-12-13. Use them to
recognise a correct result. **Never paste them into your report**: the
report, slides and manifest must quote your own run (lab Part D1).

> All B-steps use the cluster profile, so define this once per terminal:
> ```bash
> alias dc='docker compose --profile cluster'
> ```

---

## 0. Upgrade from the endterm (keep the data)

The lab says to keep the endterm data and volumes. The new `schema.sql`
upgrades the endterm tables in place (`ALTER TABLE … ADD COLUMN IF NOT
EXISTS`, and the `files.status` CHECK gains `PENDING`), so nothing is lost.

```bash
git status                       # clean, on main, endterm tags present
# copy the final files over the endterm repo, then:
bash scripts/final_git_commits.sh --step   # optional now; see section 10
```

Edit `.env` (compare with `.env.example`):

```bash
DATABASE_URL=postgresql://yugabyte:yugabyte@yb1:5433,yb2:5433,yb3:5433/yugabyte?target_session_attrs=any
WORKER_DELAY_SECONDS=0
LEASE_SECONDS=15
DB_STATEMENT_TIMEOUT_MS=15000
DB_CONNECT_TIMEOUT_SECONDS=5
```

Free RAM: the 7 containers used about 1.3 GB in the rehearsal (yb1 ≈ 450 MB,
yb2/yb3 ≈ 300 MB each). Close heavy apps and watch `docker stats`.

---

## B1. Three YugabyteDB nodes

```bash
set -a; source .env; set +a
dc up -d yb2 yb3
dc up -d --build api backup-worker-1 backup-worker-2
dc ps
curl http://localhost:8000/health
bash scripts/cluster_status.sh | tee evidence/b1_cluster.txt
```

Expected: all 7 services `Up`, yb1/yb2/yb3 `(healthy)`, health returns your RUN_ID.

Rehearsal (`cluster_status.sh`, trimmed):

```
 host | port | node_type | cloud  |   region    | zone
 yb1  | 5433 | primary   | cloud1 | datacenter1 | rack1
 yb2  | 5433 | primary   | cloud1 | datacenter1 | rack1
 yb3  | 5433 | primary   | cloud1 | datacenter1 | rack1
| Replication Factor: 3 |
== Raft per tablet: leader and replicas of each wallet/catalogue table
  accounts        4376fc23  yb3:9100=LEADER yb2:9100=FOLLOWER yb1:9100=FOLLOWER
  transfers       637b2d3a  yb1:9100=FOLLOWER yb2:9100=FOLLOWER yb3:9100=LEADER
  ledger_entries  7da330bb  yb3:9100=FOLLOWER yb2:9100=LEADER yb1:9100=FOLLOWER
  files           ff10e427  yb1:9100=LEADER yb2:9100=FOLLOWER yb3:9100=FOLLOWER
  backup_jobs     722273b0  yb2:9100=FOLLOWER yb3:9100=FOLLOWER yb1:9100=LEADER
```

**Wait for three replicas.** Tables created while only yb1 existed start
with one replica; the load balancer adds the other two within a minute or
two. Re-run `cluster_status.sh` until **every** table shows one LEADER and
two FOLLOWERs before any failure experiment. Leaders differ per tablet:
there is no single database leader (that is the Raft point to make).

The YugabyteDB UI is http://localhost:15433 (Tablets / Nodes views).

---

## B2. Accounts and the first transfer

```bash
curl -s -X POST http://localhost:8000/accounts -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"owner_name":"Alice-'$RUN_ID'","initial_balance":"1000.00"}' | tee evidence/b2_alice.json; echo
curl -s -X POST http://localhost:8000/accounts -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"owner_name":"Bob-'$RUN_ID'","initial_balance":"100.00"}' | tee evidence/b2_bob.json; echo
export SENDER_ID=$(sed -n 's/.*"account_id":"\([^"]*\)".*/\1/p' evidence/b2_alice.json)
export RECEIVER_ID=$(sed -n 's/.*"account_id":"\([^"]*\)".*/\1/p' evidence/b2_bob.json)
export PAYMENT_KEY="pay-$RUN_ID-001"

curl -s -X POST http://localhost:8000/transfers -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Idempotency-Key: $PAYMENT_KEY" -H 'Content-Type: application/json' \
  -d '{"from_account":"'$SENDER_ID'","to_account":"'$RECEIVER_ID'","amount":"25.00"}' \
  -w '\nHTTP %{http_code}\n' | tee evidence/b2_transfer.json
export TRANSFER_ID=$(sed -n 's/.*"transfer_id":"\([^"]*\)".*/\1/p' evidence/b2_transfer.json)
curl -s http://localhost:8000/accounts | tee evidence/b2_balances.json; echo
curl -s "http://localhost:8000/ledger/$TRANSFER_ID" | tee evidence/b2_ledger.json; echo
sleep 3; curl -s "http://localhost:8000/transfers/$TRANSFER_ID" | tee evidence/b2_transfer_after.json; echo
```

Expected:
- Account creation: `HTTP 201`, `{"account_id":"<uuid>","owner_name":"Alice-<RUN_ID>","balance":"1000.00","run_id":"<RUN_ID>"}`.
- Transfer: `HTTP 201`, `"amount":"25.00"`, `"status":"RECEIPT_PENDING"`, a
  `receipt` object with `"file_kind":"RECEIPT","status":"PENDING"`.
- Balances: Alice `975.00`, Bob `125.00`.
- Ledger: exactly two entries, one `CREDIT` (Bob) and one `DEBIT` (Alice), both `"25.00"`.
- A few seconds later the transfer is `RECEIPT_READY` and the receipt is
  `UPLOADED` → `BACKED_UP`.

---

## B3. Idempotency and the last-balance race

Repeat the same request:

```bash
curl -s -X POST http://localhost:8000/transfers -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Idempotency-Key: $PAYMENT_KEY" -H 'Content-Type: application/json' \
  -d '{"from_account":"'$SENDER_ID'","to_account":"'$RECEIVER_ID'","amount":"25.00"}' \
  -w '\nHTTP %{http_code}\n' | tee evidence/b3_replay.json
curl -s http://localhost:8000/accounts; echo
curl -s "http://localhost:8000/ledger/$TRANSFER_ID"; echo
```

Expected: `HTTP 200` (not 201), the **same** `transfer_id`, balances still
975.00 / 125.00, ledger still two entries. Same key with a different amount
returns `409 Idempotency-Key was already used for a different transfer`.

The race (two 80.00 transfers from a 100.00 account at the same instant):

```bash
docker compose exec api python scripts/race_last_balance.py | tee evidence/b3_race.json
```

Rehearsal:

```json
{
  "request_A": [201, "posted"],
  "request_B": [409, "Insufficient balance"],
  "poor_final_balance": "20.00",
  "receiver_balances": ["80.00", "0.00"],
  "result": "PASS: exactly one transfer posted"
}
```

(Which of A/B wins changes between runs.) The two-terminal manual version
from the lab also works: two `curl` commands with keys `race-A-$RUN_ID` and
`race-B-$RUN_ID`, started together with `&`.

---

## B4. The receipt and its backup

```bash
export RECEIPT_FILE_ID=$(curl -s "http://localhost:8000/transfers/$TRANSFER_ID" \
  | sed -n 's/.*"receipt":{"file_id":"\([^"]*\)".*/\1/p'); echo "$RECEIPT_FILE_ID"
curl -s "http://localhost:8000/files/$RECEIPT_FILE_ID" | tee evidence/b4_receipt_catalogue.json; echo
curl -sL "http://localhost:8000/files/$RECEIPT_FILE_ID/download/original" -o receipt-original.json
curl -sL "http://localhost:8000/files/$RECEIPT_FILE_ID/download/backup"   -o receipt-backup.json
sha256sum receipt-original.json receipt-backup.json | tee evidence/b4_receipt_hashes.txt
cat receipt-original.json | tee evidence/b4_receipt.json
aws s3 ls "s3://$S3_BUCKET/originals/$RUN_ID/receipts/" --endpoint-url http://localhost:9000
```

Expected: both hashes equal the catalogue `sha256`; file `BACKED_UP`, job
`VERIFIED`. The receipt (keys sorted, no timestamps, so it is deterministic):

```json
{
  "amount": "25.00",
  "from_account": "<alice uuid>",
  "idempotency_key": "pay-<RUN_ID>-001",
  "ledger": [
    {"account_id": "<bob uuid>", "amount": "25.00", "direction": "CREDIT"},
    {"account_id": "<alice uuid>", "amount": "25.00", "direction": "DEBIT"}
  ],
  "run_id": "<RUN_ID>",
  "to_account": "<bob uuid>",
  "transfer_id": "<transfer uuid>"
}
```

Object key: `originals/<RUN_ID>/receipts/<transfer_id>.json`; backup
`backups/<RUN_ID>/<receipt file_id>/receipt-<transfer_id>.json`.
Restore works exactly like an upload (A4), and
`tests/test_wallet.py::test_lost_receipt_restores_from_backup` proves it.

---

## B5. Worker lease recovery

```bash
bash scripts/lease_demo.sh          # writes evidence/b5_lease_recovery.txt
```

The script recreates both workers with `WORKER_DELAY_SECONDS=10` (no
`.env` edit needed; `LEASE_SECONDS` stays 15), stops worker-2, uploads a file, waits until worker-1 holds the
job (RUNNING), starts worker-2, stops worker-1 mid-job, and shows worker-2
reclaiming it after the lease expires. Rehearsal:

```
== 11:40:01 worker-1 has claimed the job and is inside its 10s delay:
 RUNNING | worker-1 | 1 | 2026-12-13 11:40:15.77+00 | UPLOADED
== 11:40:02 worker-1 stopped; job is still RUNNING/worker-1 until the lease expires:
 RUNNING | worker-1 | 1 | 2026-12-13 11:40:15.77+00 | UPLOADED
== 11:40:28 final state:
 VERIFIED | worker-2 | 2 |  | BACKED_UP
{"event": "backup.claimed", "file_id": "<uuid>", "attempts": 2, …}     (11:40:17, worker-2)
{"event": "backup.verified", "file_id": "<uuid>", "attempts": 2, "duration_ms": 10134.48, …}
```

What to say: worker-2 could only claim the job after `lease_until`
(11:40:15) passed; `attempts` went 1 → 2. Completion is
`UPDATE … WHERE job_id=%s AND worker_id=%s AND status='RUNNING'`, so if the
old worker-1 came back late its UPDATE would match 0 rows and change
nothing (`tests/test_lease.py` proves that).

The manual version from the lab: `dc stop backup-worker-1` while the
SQL below shows RUNNING/worker-1, wait 15 s, repeat the query,
`dc logs --tail=80 backup-worker-2`, `dc start backup-worker-1`.

```bash
docker compose exec yb1 bin/ysqlsh -h yb1 -U yugabyte -d yugabyte -c \
 'SELECT job_id,status,worker_id,attempts,lease_until FROM backup_jobs ORDER BY created_at DESC LIMIT 3;'
```

The script puts both workers back to your `.env` delay (0) at the end. If
you did the manual version with `WORKER_DELAY_SECONDS=10` in `.env`, reset
it to 0 and run `dc up -d --force-recreate backup-worker-1 backup-worker-2`.

---

## B6. Raft failure experiments

Only after `cluster_status.sh` shows 3 replicas for every table. Make
sure Alice has enough money for the probe (one 1.00 transfer per second).

Terminal 1 (leave running; Ctrl-C prints a summary):

```bash
docker compose exec -e SENDER_ID -e RECEIVER_ID api python scripts/probe_writes.py \
  | tee evidence/b6_probe_one_node.txt
```

(The lab's `load_transfers.py` with `REQUEST_COUNT=50 CONCURRENCY=5` also
works; the probe gives a timestamp per request, which the table needs.)

Terminal 2:

```bash
bash scripts/reconcile.sh | tee evidence/b6_reconcile_before.txt
bash scripts/cluster_status.sh | tee evidence/b6_before.txt
date; docker compose stop yb2; date
sleep 30; bash scripts/cluster_status.sh | tee evidence/b6_one_down.txt
docker compose start yb2
```

Rehearsal, one node down (yb2 stopped at 11:40:57):

```
2026-12-13T11:40:56  201    157.4 ms
2026-12-13T11:41:12  503  15114.4 ms {"detail":"Database unavailable: OperationalError"}
2026-12-13T11:41:12  201    265.2 ms
2026-12-13T11:41:13  201    178.1 ms   … every later request 201
summary: {'201': 45, '503': 1}
```

One request in flight when yb2 died hit the 15 s statement timeout and got
an honest 503; from then on the remaining two nodes served every write.
`ledger_entries` had its leader on yb2 before; afterwards its leader was on
yb1 (leadership moved for the affected tablet only).

Two nodes down (after full recovery, restart the probe into
`evidence/b6_probe_two_nodes.txt`):

```bash
date; docker compose stop yb2 yb3; date
sleep 45; curl -s -m 20 http://localhost:8000/health; echo
date; docker compose start yb2 yb3; date
```

Rehearsal (yb2+yb3 stopped at 11:42:38–43, started at 11:43:33):

```
2026-12-13T11:42:37   201    187.0 ms
2026-12-13T11:43:08   ReadTimeout  30012.4 ms
2026-12-13T11:43:13   503   4385.9 ms {"detail":"Database unavailable: OperationalError"}
2026-12-13T11:43:14   503      5.5 ms …  (503 every second until recovery)
2026-12-13T11:43:37   201   1768.9 ms
2026-12-13T11:43:38   201    184.5 ms   … back to normal
summary: {'201': 42, 'ReadTimeout': 1, '503': 24}
/health during the outage: {"detail":"Dependency unavailable: OperationalError"}
```

RF3 lost its majority, so writes **failed**; none were reported as
successful. The one request that timed out on the client did **not**
commit: 61 transfers before + 42 successes = 103 after.

Recovery:

```bash
bash scripts/cluster_status.sh | tee evidence/b6_recovered.txt
bash scripts/reconcile.sh | tee evidence/b6_reconcile_after.txt
```

Expected: 3 nodes ALIVE, every tablet has a leader again, total balance
identical to `b6_reconcile_before.txt`, and the "broken transfers" query
returns `(0 rows)`.

Required failure table (fill from your files):

| Test | Action | Observation (yours) | Evidence |
|---|---|---|---|
| One DB node down | stop yb2 during writes | `<n>` requests failed/slow at `<time>`, rest 201; leaders moved off yb2 | `b6_probe_one_node.txt`, `b6_before/one_down.txt` |
| Two DB nodes down | stop yb2 + yb3 | writes 503 from `<t1>` to `<t2>`; `/health` 503; no false success | `b6_probe_two_nodes.txt` |
| Recovery | start both | membership + leaders back; totals equal before/after | `b6_recovered.txt`, `b6_reconcile_*.txt` |

---

## B7. Reconcile and run the suite

```bash
bash scripts/reconcile.sh | tee evidence/b7_reconcile.txt
curl -s http://localhost:8000/reconcile; echo
docker compose exec api pytest -q tests/test_integration.py | tee evidence/b7_pytest_partc.txt
docker compose exec api pytest -v tests/ | tee evidence/b7_pytest_all.txt
```

Expected: second reconcile query `(0 rows)`; `/reconcile` shows
`"unbalanced_transfers":[]`; `6 passed`; full suite `27 passed`
(rehearsal: `27 passed in 23.65s`).

---

## B8. Local deployment from the tag

```bash
cd ..; git clone <your repo url> campus-wallet-deploy; cd campus-wallet-deploy
git checkout final-release
cp ../campus-wallet-backup/.env .env       # or copy .env.example and fill it in
set -a; source .env; set +a
docker compose --profile cluster up -d --build
docker compose --profile cluster ps        # 7 services
curl http://localhost:8000/health
docker volume ls | grep campus-wallet      # yb1-data yb2-data yb3-data minio-data
```

Both folders use the Compose project name `campus-wallet-backup`, so they
share the same volumes: stop the stack in the old folder first.

Redeploy and prove persistence:

```bash
curl -s http://localhost:8000/reconcile | tee evidence/b8_before_redeploy.json; echo
docker compose --profile cluster down       # NOT -v
docker compose --profile cluster up -d
until curl -fs http://localhost:8000/health; do sleep 3; done; echo
curl -s http://localhost:8000/reconcile | tee evidence/b8_after_redeploy.json; echo
```

Expected: identical `accounts`, `transfers` and `total_balance`. Rehearsal:
`{"accounts":28,"transfers":253,"total_balance":"8571.00","unbalanced_transfers":[]}`
before and after, and the endterm `sample.txt` row still `BACKED_UP`.

Smoke test for the deployment evidence: `./scripts/demo.sh` (upload → backup
→ loss → restore), one transfer as in B2, then
`docker compose logs --tail=50 api > evidence/b8_api_logs.txt`.

---

## B9. Load test at 1, 5 and 10 clients

Use a funded sender (50 × 1.00 per level, 150.00 in total).

```bash
for c in 1 5 10; do
  docker compose exec -e SENDER_ID -e RECEIVER_ID -e REQUEST_COUNT=50 -e CONCURRENCY=$c \
    api python scripts/load_transfers.py
done | tee evidence/b9_load.jsonl
```

Rehearsal (same sender and receiver every time, so every request locks the
same two rows; yours will differ):

| Clients | req/s | median ms | p95 ms | errors |
|---|---|---|---|---|
| 1 | 4.26 | 235 | 311 | 0 |
| 5 | 10.60 | 452 | 558 | 0 |
| 10 | 9.07 | 950 | 1826 | 0 |

Throughput stops growing after ~5 clients and latency rises because all
transfers contend for the same two account rows (they serialise on the row
locks, and some retry after a 40001 conflict). Say that in the report.

---

## 10. Git history and the final tag

```bash
bash scripts/final_git_commits.sh --step   # 8 commits on top of the endterm history
git push origin main --follow-tags
bash scripts/collect_manifest.sh "Nur <student id>" "27 passed in <x>s"
```

`final_git_commits.sh` refuses to run if the endterm tags are missing or
the tree is dirty in unexpected places; it ends with
`git tag -a final-release`. Fill in the final fields of
`evidence/run_manifest.txt` (worker recovery, DB failure, load summary,
deployment) from your evidence files.

---

## Live defense demo (about 10 minutes)

The final spec's order is: transfer (atomic, two ledger entries) →
idempotent retry → receipt → backup → worker crash + recovery → DB node
failure + recovery → redeploy (data survives). One script does exactly
that, pausing before each step so you can explain it:

```bash
set -a; source .env; set +a
bash scripts/defense_demo.sh          # Enter before each step
```

| Step | What the examiner sees | Time |
|---|---|---|
| 1 | `git log -1`, 7 services healthy, `/health` with RUN_ID | 1 min |
| 2 | new Alice/Bob, transfer 25.00 → 201; balances 975.00/125.00; one DEBIT + one CREDIT | 1.5 min |
| 3 | same key → **HTTP 200, same transfer_id**, balances and 2 ledger entries unchanged; race → 201 + 409, final 20.00 | 1.5 min |
| 4 | receipt BACKED_UP/VERIFIED, original and backup hashes equal, receipt JSON; original deleted → 404 → restore → `RECEIPT RESTORE PASSED` | 1.5 min |
| 5 | worker-1 RUNNING → stopped mid-job → worker-2 reclaims after the lease, attempts 1 → 2 | 1 min |
| 6 | leaders per tablet; stop yb2; 12 writes still 201; leaders of yb2's tablets now elsewhere; yb2 back; reconciliation 0 broken rows | 1.5 min |
| 7 | `/reconcile` before, `down` + `up`, `/reconcile` after → `REDEPLOY PASSED` | 1.5 min |

Each step's output is also saved as `evidence/defense_<n>_*.txt`. Run it
once the evening before (`NO_PAUSE=1 bash scripts/defense_demo.sh`, about
2.5 minutes) so the images and volumes are warm. Rehearsal: all seven steps
passed; in step 6 the leaders of `accounts` and `transfers` moved from yb2
to yb3 and all 12 writes returned 201.

Keep the two-node experiment (B6) as recorded evidence; it is too slow and
destructive for the live slot. Then the slides, then the viva (practice
the modification drills at the end of `VIVA_CHEATSHEET.md`).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `yb1` stays `unhealthy` after `down` / `up` | Start all three: `dc up -d`. yb1 needs a master majority (yb2/yb3) before YSQL answers. If you started without `--profile cluster`, re-run with it. |
| A table still has only one replica | Wait 1–2 minutes and re-run `cluster_status.sh`. |
| 503 on every write right after restarting nodes | Leaders are being elected; wait ~10 s. |
| `race_last_balance.py` FAIL | Paste the output; it should never happen. Check the API logs for `transfer.posted`. |
| Load test 409s | The sender ran out of money: create a richer sender. |
