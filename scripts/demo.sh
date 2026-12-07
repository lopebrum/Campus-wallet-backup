#!/usr/bin/env bash
# Rehearsal script: runs A3 + A4 end to end and saves evidence/.
# Needs only bash, curl and Docker (no AWS CLI, no Python on the host).
#   ./scripts/demo.sh            # uses sample.txt with your RUN_ID
#   ./scripts/demo.sh path/to/file
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a

API=http://localhost:8000
EVID=evidence
mkdir -p "$EVID"
sha() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
json_field() { sed -n "s/.*\"$1\":\"\([^\"]*\)\".*/\1/p"; }
step() { printf '\n\033[1;34m== %s ==\033[0m\n' "$*"; }

SRC=${1:-}
if [ -z "$SRC" ]; then
  printf 'Campus recovery evidence for %s\n' "$RUN_ID" > sample.txt
  SRC=sample.txt
fi
NAME=$(basename "$SRC")

step "Health"
curl -fsS "$API/health" | tee "$EVID/health.json"; echo

step "A3 upload $NAME"
UPLOAD=$(curl -fsS -X POST "$API/files?owner_name=student-a" \
  -H "X-Admin-Token: $ADMIN_TOKEN" -F "file=@$SRC")
echo "$UPLOAD" | tee "$EVID/a3_upload.json"; echo
FILE_ID=$(echo "$UPLOAD" | json_field file_id)

step "Wait for BACKED_UP / VERIFIED"
for _ in $(seq 1 45); do
  DETAILS=$(curl -fsS "$API/files/$FILE_ID")
  echo "$DETAILS" | grep -q '"status":"VERIFIED"' && break
  sleep 1
done
echo "$DETAILS" | tee "$EVID/a3_catalogue.json"; echo

step "Hash comparison: local vs backup"
curl -fsS "$API/files/$FILE_ID/download/backup" -o "backup-copy-$NAME"
sha "$SRC" "backup-copy-$NAME" | tee "$EVID/a3_hashes.txt"

ORIGINAL_KEY="originals/$RUN_ID/$FILE_ID/$NAME"
step "A4 delete original $ORIGINAL_KEY"
docker compose exec -T api python scripts/simulate_loss.py "$ORIGINAL_KEY" | tee "$EVID/a4_loss.txt"
echo "original download now returns HTTP $(curl -s -o /dev/null -w '%{http_code}' \
  "$API/files/$FILE_ID/download/original")" | tee -a "$EVID/a4_loss.txt"

step "A4 restore from verified backup"
curl -fsS -X POST "$API/files/$FILE_ID/restore" -H "X-Admin-Token: $ADMIN_TOKEN" \
  | tee "$EVID/a4_restore.json"; echo
curl -fsS -L "$API/files/$FILE_ID/download/restored" -o "restored-copy-$NAME"
sha "$SRC" "restored-copy-$NAME" | tee "$EVID/a4_hashes.txt"
cmp "$SRC" "restored-copy-$NAME" && echo 'RESTORE TEST PASSED' | tee -a "$EVID/a4_hashes.txt"
