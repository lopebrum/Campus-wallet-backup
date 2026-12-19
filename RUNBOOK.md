# Endterm runbook: A1 → A5, with expected output

> After the final-project upgrade, `GET /files/{id}` also returns
> `"file_kind":"UPLOAD","transfer_id":null`, and the full suite is 27 tests
> (A5 still runs the one endterm test). For B1–B9 see [RUNBOOK_FINAL.md](RUNBOOK_FINAL.md).

Run every command from the repository root in **one** terminal (bash, zsh,
or Git Bash/WSL on Windows). Values in `<angle brackets>` differ on every
run; everything else should match exactly.

Each step ends with a **Commit** box. Run it only after that step's
checkpoint passes, so the Git history follows the real work (9 commits, then
the two tags).

> **macOS:** replace `sha256sum` with `shasum -a 256`. Output is identical.

---

## 0. One-time setup

```bash
git init -b main            # skip if the repo already exists
cp .env.example .env
```

Edit `.env`:

| Variable | What to put |
|---|---|
| `RUN_ID` | keep `nur-endterm-01` (the hashes below depend on it) |
| `ADMIN_TOKEN` | a long random string, e.g. output of `openssl rand -hex 24` |
| `S3_BUCKET` | keep `nur-endterm-01-files` |
| `AWS_SECRET_ACCESS_KEY` | your own MinIO password, 8+ characters |

**No AWS CLI installed?** Paste this once into the terminal. It runs the
official AWS CLI image inside the Compose network and rewrites the endpoint:

```bash
aws() { docker run --rm -i --network campus-wallet-backup_default \
  -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_DEFAULT_REGION \
  -v "$PWD:/aws" amazon/aws-cli:2.43.3 "${@/http:\/\/localhost:9000/http://minio:9000}"; }
```

(It needs the network, so define it after `docker compose up -d minio` has run once.)

> **Commit 1** — repository scaffold
> ```bash
> git add .gitignore .dockerignore .env.example requirements.txt
> git commit -m "chore(repo): add gitignore, env template and pinned requirements"
> ```
> Check: `git status --short | grep '\.env$'` prints nothing.

---

## A1. MinIO and the bucket

```bash
set -a; source .env; set +a          # ALWAYS before docker compose
docker compose up -d minio
docker compose ps minio
```

Expected: `minio … Up … (healthy)  127.0.0.1:9000-9001->9000-9001/tcp`.
Open http://localhost:9001 and sign in with `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`.

```bash
aws s3api create-bucket --bucket "$S3_BUCKET" --endpoint-url http://localhost:9000
aws s3api put-bucket-versioning --bucket "$S3_BUCKET" \
  --endpoint-url http://localhost:9000 \
  --versioning-configuration Status=Enabled
```

Expected:

```json
{
    "Location": "/nur-endterm-01-files"
}
```

(Versioning prints nothing on success. If the bucket already exists you get
`BucketAlreadyOwnedByYou`, which is fine.)

> **Commit 2** — infrastructure
> ```bash
> git add Dockerfile docker-compose.yml
> git commit -m "feat(infra): add Dockerfile and single-node compose stack with healthchecks"
> ```

---

## A2. Start the single-node system

```bash
docker compose up -d yb1
until docker compose exec yb1 postgres/bin/pg_isready -U yugabyte -h yb1; do sleep 2; done
docker compose up --build -d api backup-worker-1
docker compose ps
curl http://localhost:8000/health
```

Expected (`pg_isready` prints `no response` a few times first):

```
yb1:5433 - accepting connections
SERVICE           STATUS
api               Up … (healthy)
backup-worker-1   Up …
minio             Up … (healthy)
yb1               Up … (healthy)
{"status":"ok","run_id":"nur-endterm-01"}
```

Show the bucket is private (an unsigned request must be refused):

```bash
curl -s -o /dev/null -w '%{http_code}\n' "http://localhost:9000/$S3_BUCKET/"
```

Expected: `403`

> **Commit 3** — catalogue
> ```bash
> git add app/__init__.py app/config.py app/schema.sql app/db.py app/jsonlog.py
> git commit -m "feat(catalogue): add file catalogue schema, settings and repository layer"
> ```
> **Commit 4** — integrity
> ```bash
> git add app/integrity.py
> git commit -m "feat(integrity): add streaming SHA-256 and constant-time digest comparison"
> ```
> **Commit 5** — storage
> ```bash
> git add app/storage.py
> git commit -m "feat(storage): add private MinIO client with sha256 object metadata"
> ```
> **Commit 6** — API
> ```bash
> git add app/main.py
> git commit -m "feat(api): add upload, catalogue, download and restore endpoints"
> ```

---

## A3. Upload and verify the backup

```bash
printf 'Campus recovery evidence for %s\n' "$RUN_ID" > sample.txt
sha256sum sample.txt
```

Expected (deterministic for `RUN_ID=nur-endterm-01`, 44 bytes):

```
bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88  sample.txt
```

```bash
curl -X POST 'http://localhost:8000/files?owner_name=student-a' \
  -H "X-Admin-Token: $ADMIN_TOKEN" \
  -F 'file=@sample.txt' | tee evidence/a3_upload.json
```

Expected:

```json
{"file_id":"<uuid>","sha256":"bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88","status":"UPLOADED","run_id":"nur-endterm-01"}
```

```bash
export FILE_ID='<paste the file_id>'
curl "http://localhost:8000/files/$FILE_ID" | tee evidence/a3_catalogue.json
docker compose logs --tail=5 backup-worker-1
```

Expected catalogue (within 1–2 seconds):

```json
{"file":{"file_id":"<uuid>","run_id":"nur-endterm-01","owner_name":"student-a","original_name":"sample.txt","sha256":"bcbc4796…fc88","size_bytes":44,"status":"BACKED_UP"},"backup_job":{"status":"VERIFIED","worker_id":"worker-1","attempts":1,"last_error":null}}
```

Expected worker log lines (JSON):

```
{"event": "backup.claimed", "file_id": "<uuid>", "attempts": 1, …}
{"event": "backup.verified", "file_id": "<uuid>", "sha256": "bcbc4796…fc88", "backup_key": "backups/nur-endterm-01/<uuid>/sample.txt", "duration_ms": <~100>, …}
```

Verify the objects independently with the AWS CLI:

```bash
aws s3 ls "s3://$S3_BUCKET/originals/$RUN_ID/$FILE_ID/" --recursive --endpoint-url http://localhost:9000
aws s3 ls "s3://$S3_BUCKET/backups/$RUN_ID/$FILE_ID/" --recursive --endpoint-url http://localhost:9000
aws s3 cp "s3://$S3_BUCKET/backups/$RUN_ID/$FILE_ID/sample.txt" backup-copy.txt --endpoint-url http://localhost:9000
sha256sum sample.txt backup-copy.txt | tee evidence/a3_hashes.txt
aws s3api head-object --bucket "$S3_BUCKET" --key "backups/$RUN_ID/$FILE_ID/sample.txt" \
  --endpoint-url http://localhost:9000 --query Metadata
```

Expected:

```
<date> <time>         44 originals/nur-endterm-01/<uuid>/sample.txt
<date> <time>         44 backups/nur-endterm-01/<uuid>/sample.txt
bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88  sample.txt
bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88  backup-copy.txt
{
    "sha256": "bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88"
}
```

> **Commit 7** — worker
> ```bash
> git add app/worker.py
> git commit -m "feat(worker): add leased backup worker with checksum verification"
> ```

---

## A4. Lose the original, restore it

```bash
export ORIGINAL_KEY=$(aws s3api list-objects-v2 --bucket "$S3_BUCKET" \
  --endpoint-url http://localhost:9000 \
  --prefix "originals/$RUN_ID/$FILE_ID/" --query 'Contents[0].Key' --output text)
echo "$ORIGINAL_KEY"
docker compose exec api python scripts/simulate_loss.py "$ORIGINAL_KEY" | tee evidence/a4_loss.txt
aws s3api head-object --bucket "$S3_BUCKET" --key "$ORIGINAL_KEY" \
  --endpoint-url http://localhost:9000 || true
```

Expected:

```
originals/nur-endterm-01/<uuid>/sample.txt
Deleted original object for the recovery exercise: originals/nur-endterm-01/<uuid>/sample.txt
An error occurred (404) when calling the HeadObject operation: Not Found
```

```bash
curl -X POST "http://localhost:8000/files/$FILE_ID/restore" \
  -H "X-Admin-Token: $ADMIN_TOKEN" | tee evidence/a4_restore.json
curl -L "http://localhost:8000/files/$FILE_ID/download/restored" -o restored-copy.txt
sha256sum sample.txt restored-copy.txt | tee evidence/a4_hashes.txt
cmp sample.txt restored-copy.txt && echo 'RESTORE TEST PASSED' | tee -a evidence/a4_hashes.txt
```

Expected:

```json
{"file_id":"<uuid>","status":"RESTORED","restored_key":"restored/nur-endterm-01/<uuid>/sample.txt","sha256":"bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88"}
```
```
bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88  sample.txt
bcbc4796f9de1c362366fa4180f7a9ade7b3e114dd438a6f08966fbf4aa2fc88  restored-copy.txt
RESTORE TEST PASSED
```

> **Commit 8** — loss simulation and tests
> ```bash
> git add scripts/simulate_loss.py scripts/demo.sh scripts/collect_manifest.sh tests/
> git commit -m "test(integration): add loss script, edge-case tests and receipt fixtures"
> ```

---

## A5. Tests and evidence

```bash
docker compose exec api pytest -q tests/test_integration.py::test_upload_backup_loss_and_restore \
  | tee evidence/a5_pytest_endterm.txt
docker compose exec api pytest -v tests/ | tee evidence/a5_pytest_all.txt
```

Expected:

```
.                                                                        [100%]
1 passed in <~2>s
…
tests/test_edge_cases.py::test_empty_upload_is_rejected PASSED
tests/test_edge_cases.py::test_upload_without_token_is_rejected PASSED
tests/test_edge_cases.py::test_oversize_upload_is_rejected PASSED
tests/test_edge_cases.py::test_missing_file_field_is_rejected PASSED
tests/test_edge_cases.py::test_unknown_ids_and_bad_copy_kind PASSED
tests/test_edge_cases.py::test_path_traversal_name_stays_inside_prefix PASSED
tests/test_edge_cases.py::test_corrupted_backup_is_detected_on_restore PASSED
tests/test_edge_cases.py::test_receipt_recovers_byte_identical[receipt_almaty_cafe.pdf] PASSED
tests/test_edge_cases.py::test_receipt_recovers_byte_identical[university_bookstore_invoice.png] PASSED
tests/test_integration.py::test_health PASSED
tests/test_integration.py::test_upload_backup_loss_and_restore PASSED
11 passed in <~10>s
```

Fixture hashes (committed files, identical on every machine):

```
11ac37c2ff9a562f4fcbef7e41c24da281c65615b8fe87a854c7e63ada65dd6d  tests/fixtures/receipt_almaty_cafe.pdf
3288af65070fc38356865baa204f1a67a0fe5b2a64ff8c3a67a1c81d257eba30  tests/fixtures/university_bookstore_invoice.png
```

The corruption test leaves this line in `docker compose logs api` (good evidence):

```
{"level": "ERROR", "event": "file.restore_checksum_mismatch", "file_id": "<uuid>", "sha256": "<tampered>", "expected_sha256": "<catalogue>", …}
```

Fill in the `<from your run>` blanks in `report/REPORT.md` from `evidence/`.

> **Commit 9** — docs and evidence, then both tags
> ```bash
> git add README.md RUNBOOK.md report/ evidence/
> git commit -m "docs(report): add README, runbook, report, slides outline and run evidence"
> git tag -a endterm -m "Endterm pre-defense release"
> git tag -a endterm-pre-defense -m "Endterm pre-defense release"
> git log --oneline --decorate
> git push -u origin main --follow-tags
> ./scripts/collect_manifest.sh "Nur <student id>" "11 passed in <x>s"
> ```
> Run the manifest script last so it records the tagged commit's hash. A
> commit cannot contain its own hash, so `evidence/run_manifest.txt` stays
> out of Git: paste it into the report appendix you submit.

Check that no secret is in Git:

```bash
git ls-files | grep -E '(^|/)\.env$' || echo "OK: .env not tracked"
git grep -n "$AWS_SECRET_ACCESS_KEY" || echo "OK: MinIO password not in Git"
git grep -n "$ADMIN_TOKEN" || echo "OK: admin token not in Git"
```

---

## Live defense (5–7 minutes)

Start clean the morning of the defense so the demo shows a fresh run:

```bash
set -a; source .env; set +a
docker compose down -v            # wipes DB and MinIO volumes
docker compose up --build -d      # bucket is created by the app if missing
```

Then either walk through A3 → A4 by hand (best for marks: the examiner sees
each command) or run `./scripts/demo.sh` as a backup plan. Finish with the
one-test `pytest` command from A5.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `InvalidAccessKeyId` from AWS CLI or the app | Your shell has other `AWS_*` variables. Run `set -a; source .env; set +a`, then `docker compose up -d --force-recreate`. |
| `yb1` keeps restarting with `Permission denied: …/yb_data/conf` | You are on an old compose file; this one runs `yb1` as `user: root`. Run `docker compose down -v` and start again. |
| `/health` returns 503 | YugabyteDB is still starting. Wait 20 s; check `docker compose logs yb1`. |
| Port 9000/8000 already in use | Stop the other program, or change the left side of the port mapping. |
| Need a full reset | `docker compose down -v` deletes both volumes. |
