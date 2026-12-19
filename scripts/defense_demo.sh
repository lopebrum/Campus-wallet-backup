#!/usr/bin/env bash
# The live defense, in the order the final spec asks for:
#   1 healthy deployment  2 atomic transfer + two ledger entries
#   3 idempotent retry    4 receipt + verified backup (+ restore)
#   5 worker crash + lease recovery   6 DB node failure + recovery
#   7 redeploy, data survives
# Pauses before every step (Enter to run it, Ctrl-C to stop). Output is
# also saved to evidence/defense_<step>.txt. Run with the cluster up:
#   bash scripts/defense_demo.sh
#   NO_PAUSE=1 bash scripts/defense_demo.sh      # rehearsal without pauses
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a

API=http://localhost:8000
DC=(docker compose --profile cluster)
TAG=$(date +%H%M%S)
mkdir -p evidence
sha() { if command -v sha256sum >/dev/null; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
field() { sed -n "s/.*\"$1\":\"\([^\"]*\)\".*/\1/p" | head -1; }
step() {
  printf '\n\033[1;34m== %s ==\033[0m\n' "$2"
  [ -n "${NO_PAUSE:-}" ] || { printf '(Enter to run) '; read -r _; }
  STEP_OUT="evidence/defense_$1.txt"
}
run() { printf '\033[2m$ %s\033[0m\n' "$*"; eval "$@"; }
wait_health() {
  for _ in $(seq 1 90); do curl -fs "$API/health" >/dev/null 2>&1 && break; sleep 2; done
  curl -s "$API/health"; echo
}

step 1_health "1. RUN_ID, commit and a healthy 7-service deployment"
{
  run 'git log -1 --oneline --decorate 2>/dev/null || echo "(not a git checkout)"'
  run '"${DC[@]}" ps --format "table {{.Service}}\t{{.Status}}"'
  run 'curl -s $API/health; echo'
} 2>&1 | tee "$STEP_OUT"

step 2_transfer "2. Atomic transfer: balances move together, two ledger entries"
{
  ALICE=$(curl -s -X POST $API/accounts -H "X-Admin-Token: $ADMIN_TOKEN" -H 'Content-Type: application/json' \
    -d '{"owner_name":"Alice-'$RUN_ID'-'$TAG'","initial_balance":"1000.00"}')
  BOB=$(curl -s -X POST $API/accounts -H "X-Admin-Token: $ADMIN_TOKEN" -H 'Content-Type: application/json' \
    -d '{"owner_name":"Bob-'$RUN_ID'-'$TAG'","initial_balance":"100.00"}')
  echo "$ALICE"; echo "$BOB"
  SENDER_ID=$(echo "$ALICE" | field account_id); RECEIVER_ID=$(echo "$BOB" | field account_id)
  PAYMENT_KEY="pay-$RUN_ID-$TAG"
  echo "$SENDER_ID $RECEIVER_ID $PAYMENT_KEY" > evidence/.defense_ids
  BODY='{"from_account":"'$SENDER_ID'","to_account":"'$RECEIVER_ID'","amount":"25.00"}'
  FIRST=$(curl -s -w '\nHTTP %{http_code}' -X POST $API/transfers -H "X-Admin-Token: $ADMIN_TOKEN" \
    -H "Idempotency-Key: $PAYMENT_KEY" -H 'Content-Type: application/json' -d "$BODY")
  echo "$FIRST"
  TRANSFER_ID=$(echo "$FIRST" | field transfer_id)
  echo "$TRANSFER_ID" >> evidence/.defense_ids
  echo "-- balances (Alice 975.00, Bob 125.00):"
  curl -s $API/accounts | tr '}' '\n' | grep -E "$SENDER_ID|$RECEIVER_ID"
  echo "-- ledger for $TRANSFER_ID (one DEBIT, one CREDIT):"
  curl -s "$API/ledger/$TRANSFER_ID"; echo
} 2>&1 | tee "$STEP_OUT"
read -r SENDER_ID RECEIVER_ID PAYMENT_KEY < <(head -1 evidence/.defense_ids)
TRANSFER_ID=$(sed -n 2p evidence/.defense_ids)
BODY='{"from_account":"'$SENDER_ID'","to_account":"'$RECEIVER_ID'","amount":"25.00"}'

step 3_idempotency "3. Same Idempotency-Key again: HTTP 200, same transfer, no new money movement"
{
  curl -s -w '\nHTTP %{http_code}\n' -X POST $API/transfers -H "X-Admin-Token: $ADMIN_TOKEN" \
    -H "Idempotency-Key: $PAYMENT_KEY" -H 'Content-Type: application/json' -d "$BODY"
  echo "-- first transfer_id was $TRANSFER_ID; balances unchanged:"
  curl -s $API/accounts | tr '}' '\n' | grep -E "$SENDER_ID|$RECEIVER_ID"
  echo "-- ledger still has 2 entries: $(curl -s "$API/ledger/$TRANSFER_ID" | grep -o entry_id | wc -l)"
  echo "-- last-balance race (100.00 account, two 80.00 transfers at once):"
  docker compose exec -T api python scripts/race_last_balance.py
} 2>&1 | tee "$STEP_OUT"

step 4_receipt "4. Receipt generated, backed up and verified; restore after loss"
{
  for _ in $(seq 1 30); do
    T=$(curl -s "$API/transfers/$TRANSFER_ID")
    echo "$T" | grep -q '"status":"BACKED_UP"' && break; sleep 1
  done
  echo "$T"; echo
  RECEIPT_FILE_ID=$(echo "$T" | sed -n 's/.*"receipt":{"file_id":"\([^"]*\)".*/\1/p')
  curl -s "$API/files/$RECEIPT_FILE_ID"; echo
  curl -s "$API/files/$RECEIPT_FILE_ID/download/original" -o receipt-original.json
  curl -s "$API/files/$RECEIPT_FILE_ID/download/backup" -o receipt-backup.json
  sha receipt-original.json receipt-backup.json
  cat receipt-original.json
  KEY="originals/$RUN_ID/receipts/$TRANSFER_ID.json"
  docker compose exec -T api python scripts/simulate_loss.py "$KEY"
  echo "original download now: HTTP $(curl -s -o /dev/null -w '%{http_code}' "$API/files/$RECEIPT_FILE_ID/download/original")"
  curl -s -X POST "$API/files/$RECEIPT_FILE_ID/restore" -H "X-Admin-Token: $ADMIN_TOKEN"; echo
  curl -s "$API/files/$RECEIPT_FILE_ID/download/restored" -o receipt-restored.json
  sha receipt-backup.json receipt-restored.json
  cmp receipt-backup.json receipt-restored.json && echo "RECEIPT RESTORE PASSED"
} 2>&1 | tee "$STEP_OUT"

step 5_worker_crash "5. Worker crash mid-job: worker-2 reclaims the expired lease"
bash scripts/lease_demo.sh "$STEP_OUT"

step 6_db_node "6. DB node failure: stop yb2 during writes, then recover"
{
  bash scripts/cluster_status.sh | sed -n '/Raft per tablet/,$p'
  echo "-- $(date '+%H:%M:%S') stopping yb2"
  "${DC[@]}" stop yb2
  docker compose exec -T -e SENDER_ID="$SENDER_ID" -e RECEIVER_ID="$RECEIVER_ID" -e PROBE_COUNT=12 \
    api python scripts/probe_writes.py
  echo "-- with yb2 down (it may still show ALIVE for up to a minute):"
  bash scripts/cluster_status.sh | sed -n '/tablet servers/,$p'
  echo "-- $(date '+%H:%M:%S') starting yb2"
  "${DC[@]}" start yb2
  for _ in $(seq 1 30); do "${DC[@]}" ps yb2 --format '{{.Status}}' | grep -q '(healthy)' && break; sleep 2; done
  sleep 5
  bash scripts/cluster_status.sh | sed -n '/tablet servers/,$p'
  bash scripts/reconcile.sh
} 2>&1 | tee "$STEP_OUT"

step 7_redeploy "7. Redeploy (down + up, volumes kept): data survives"
{
  BEFORE=$(curl -s $API/reconcile); echo "before: $BEFORE"
  "${DC[@]}" down
  "${DC[@]}" up -d
  wait_health
  AFTER=$(curl -s $API/reconcile); echo "after:  $AFTER"
  [ "$BEFORE" = "$AFTER" ] && echo "REDEPLOY PASSED: accounts, transfers and total balance identical"
  echo "-- the demo transfer is still there:"
  curl -s "$API/transfers/$TRANSFER_ID"; echo
} 2>&1 | tee "$STEP_OUT"

rm -f receipt-original.json receipt-backup.json receipt-restored.json evidence/.defense_ids
printf '\nDone. Evidence: evidence/defense_*.txt\n'
