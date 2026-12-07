# Endterm pre-defense — 5 slides (5–7 minutes)

Order follows the lab manual: problem/scope, architecture/S3 keys, checksum
backup, loss/restore evidence, limitations/final plan. Aim for about 1 minute
per slide plus a 2–3 minute live demo after slide 4.

---

## Slide 1 — Problem and scope

**On the slide**
- Title: *Campus Wallet — File Backup and Recovery* · Nur · RUN_ID `nur-endterm-01`
- Problem: a stored file can disappear or silently change; we need a copy we can **prove** is identical
- Endterm scope: upload → catalogue → verified backup → simulated loss → verified restore
- Stack: FastAPI · YugabyteDB 2026.1.3.2 (1 node) · MinIO (S3 API) · 1 backup worker · Docker Compose
- Not in scope yet: wallet, receipts, 3-node cluster, second worker

**Speaker notes**
"A backup only matters if you can show it is correct. My system does not
trust any copy until it has re-hashed it. Everything runs locally on Docker
Compose, no cloud account. Today is the single-node part; the wallet and the
cluster come in the final."

---

## Slide 2 — Architecture and S3 keys

**On the slide**

```mermaid
flowchart LR
  C[client] -->|:8000| API[FastAPI]
  API -->|YSQL| DB[(YugabyteDB<br/>files · backup_jobs)]
  API -->|S3| S3[(MinIO private bucket)]
  W[backup-worker-1] --> DB
  W --> S3
```

```
originals/nur-endterm-01/<file_id>/sample.txt
backups/nur-endterm-01/<file_id>/sample.txt
restored/nur-endterm-01/<file_id>/sample.txt
```

- Every object carries `x-amz-meta-sha256`
- Bucket is private (anonymous GET → 403), all ports bound to 127.0.0.1

**Speaker notes**
"Three prefixes in one private bucket. The RUN_ID ties each object to my
run, and the UUID file_id keeps two files with the same name apart. The
catalogue in YugabyteDB is the source of truth for the expected hash; the
metadata on the object is a second copy of it."

---

## Slide 3 — Checksum backup implementation

**On the slide**

```mermaid
sequenceDiagram
  participant W as Worker
  participant D as YugabyteDB
  participant S as MinIO
  W->>D: claim PENDING job (lease 15 s)
  W->>S: stream original → SHA-256 == catalogue?
  W->>S: server-side COPY → backups/
  W->>S: stream backup → SHA-256 == catalogue?
  W->>D: job VERIFIED + file BACKED_UP (one txn)
```

- SHA-256 over **64 KiB chunks** (flat memory) · `hmac.compare_digest`
- Any mismatch → job back to PENDING, `FAILED` after 3 attempts
- Lease: a crashed worker's job is picked up again after 15 s

**Speaker notes**
"The worker hashes twice: once to make sure the original is still what the
API recorded, and once after the copy. VERIFIED is written in the same
transaction as BACKED_UP, and only if this worker still owns the job."

---

## Slide 4 — Loss and restore evidence

**On the slide** (screenshots from `evidence/`)
- Catalogue: `BACKED_UP` + `VERIFIED`, attempts 1
- `head-object` on original → `404 Not Found`
- Restore response `RESTORED`
- `sha256sum sample.txt restored-copy.txt` → both `bcbc4796…fc88`
- `RESTORE TEST PASSED` · `pytest` → `11 passed`
- Corruption test: one flipped bit in the backup → restore refused (500)

**Live demo commands** (run right after this slide)

```bash
set -a; source .env; set +a
curl http://localhost:8000/health
printf 'Campus recovery evidence for %s\n' "$RUN_ID" > sample.txt
curl -X POST 'http://localhost:8000/files?owner_name=student-a' \
  -H "X-Admin-Token: $ADMIN_TOKEN" -F 'file=@sample.txt'
export FILE_ID='<paste>'
curl "http://localhost:8000/files/$FILE_ID"
export ORIGINAL_KEY="originals/$RUN_ID/$FILE_ID/sample.txt"
docker compose exec api python scripts/simulate_loss.py "$ORIGINAL_KEY"
aws s3api head-object --bucket "$S3_BUCKET" --key "$ORIGINAL_KEY" \
  --endpoint-url http://localhost:9000 || true
curl -X POST "http://localhost:8000/files/$FILE_ID/restore" -H "X-Admin-Token: $ADMIN_TOKEN"
curl -L "http://localhost:8000/files/$FILE_ID/download/restored" -o restored-copy.txt
sha256sum sample.txt restored-copy.txt
cmp sample.txt restored-copy.txt && echo 'RESTORE TEST PASSED'
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore
```

**Speaker notes**
"I delete only the original, never the backup; the script refuses any other
prefix. The restore copies the verified backup, hashes it again and only then
marks the file RESTORED. The final cmp shows the bytes are identical."
Backup plan if typing goes wrong: `./scripts/demo.sh`.

---

## Slide 5 — Limitations and final-project plan

**On the slide**
- One host, one disk: backup and original share a volume → protects objects, not hardware
- Single node / single worker = single points of failure
- DB and S3 are not atomic: crash between them can leave an orphan object
- Corruption found at backup/restore time, no periodic scrub yet
- **Final:** wallet + double-entry ledger, JSON receipts backed up the same way,
  3-node YugabyteDB (Raft), second worker with lease takeover, failure experiments

**Speaker notes**
"I'm honest about what one laptop can prove. The same backup pipeline will
carry the wallet receipts in the final, and the lease logic I already have is
what lets a second worker take over a stuck job."
