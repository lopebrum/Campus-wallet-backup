#!/usr/bin/env bash
# B5: worker lease recovery, scripted so the timing is reliable.
# Recreates both workers with WORKER_DELAY_SECONDS=10 for the experiment
# (no .env edit needed) and puts them back to the .env value afterwards.
# Needs the cluster profile running. Writes evidence/b5_lease_recovery.txt
# (or the file given as $1).
#   ./scripts/lease_demo.sh
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
NORMAL_DELAY=${WORKER_DELAY_SECONDS:-0}
export WORKER_DELAY_SECONDS=${LEASE_DEMO_DELAY:-10}
API=http://localhost:8000
OUT=${1:-evidence/b5_lease_recovery.txt}
mkdir -p evidence
DC=(docker compose --profile cluster)
now() { date '+%H:%M:%S'; }
jobs_sql() {
  "${DC[@]}" exec -T yb1 bin/ysqlsh -h yb1 -U yugabyte -d yugabyte -c \
    "SELECT j.status, j.worker_id, j.attempts, j.lease_until, f.status AS file_status
     FROM backup_jobs j JOIN files f USING(file_id) WHERE j.file_id='$FILE_ID';"
}
{
  echo "== $(now) workers recreated with WORKER_DELAY_SECONDS=$WORKER_DELAY_SECONDS, LEASE_SECONDS=${LEASE_SECONDS:-15}"
  "${DC[@]}" up -d --force-recreate backup-worker-1 backup-worker-2 2>/dev/null
  sleep 5
  echo "== $(now) keep only worker-1 running, so it is the one that claims the job"
  "${DC[@]}" stop backup-worker-2
  printf 'lease test %s %s\n' "$RUN_ID" "$(date +%s)" > lease-test.txt
  FILE_ID=$(curl -fsS -X POST "$API/files?owner_name=lease-test" -H "X-Admin-Token: $ADMIN_TOKEN" \
    -F file=@lease-test.txt | sed -n 's/.*"file_id":"\([^"]*\)".*/\1/p')
  echo "== $(now) uploaded file_id=$FILE_ID"
  for _ in $(seq 1 20); do
    jobs_sql | grep -q 'RUNNING.*worker-1' && break; sleep 0.5
  done
  echo "== $(now) worker-1 has claimed the job and is inside its ${WORKER_DELAY_SECONDS}s delay:"
  jobs_sql
  echo "== $(now) start worker-2, then stop worker-1 before it finishes"
  "${DC[@]}" start backup-worker-2
  "${DC[@]}" stop -t 1 backup-worker-1
  echo "== $(now) worker-1 stopped; job is still RUNNING/worker-1 until the lease expires:"
  jobs_sql
  echo "== waiting for worker-2 to reclaim the expired lease and verify the backup ..."
  for _ in $(seq 1 60); do
    jobs_sql | grep -q 'VERIFIED.*worker-2' && break; sleep 1
  done
  echo "== $(now) final state:"
  jobs_sql
  echo "== worker-2 log lines for this file"
  "${DC[@]}" logs --no-log-prefix backup-worker-2 | grep "$FILE_ID" || true
  echo "== $(now) back to normal: both workers, WORKER_DELAY_SECONDS=$NORMAL_DELAY"
  WORKER_DELAY_SECONDS=$NORMAL_DELAY "${DC[@]}" up -d --force-recreate backup-worker-1 backup-worker-2 2>/dev/null
  rm -f lease-test.txt
} 2>&1 | tee "$OUT"
