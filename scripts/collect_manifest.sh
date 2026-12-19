#!/usr/bin/env bash
# Writes evidence/run_manifest.txt (lab Part D1, all fields) from the real
# environment and the evidence files. Run it last, then fill in any blanks.
#   ./scripts/collect_manifest.sh "Nur <student id>" "<pytest summary>" "<smoke test summary>"
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
mask() { local s=$1; [ ${#s} -le 6 ] && echo "$s" || echo "${s:0:3}***${s: -3}"; }
os_info() { uname -srm; }
cpu_info() { (sysctl -n machdep.cpu.brand_string 2>/dev/null || grep -m1 'model name' /proc/cpuinfo 2>/dev/null | cut -d: -f2 || echo unknown) | sed 's/^ *//'; }
ram_info() { (docker info --format '{{.MemTotal}}' 2>/dev/null | awk '{printf "%.1f GiB available to Docker", $1/1073741824}') || echo unknown; }
mkdir -p evidence
cat > evidence/run_manifest.txt <<MANIFEST
Student name / student ID: ${1:-<fill in>}
RUN_ID: $RUN_ID
Git repository: $(git config --get remote.origin.url 2>/dev/null || echo '<fill in>')
Final commit hash: $(git rev-parse HEAD 2>/dev/null || echo '<commit first>')
Endterm tag: endterm, endterm-pre-defense (final: final-release)
Host machine (OS, CPU, RAM): $(os_info); $(cpu_info); $(ram_info)
Docker / Docker Compose version: $(docker --version); $(docker compose version)
MinIO endpoint (local run): http://localhost:9000
S3 bucket name (masked): $(mask "$S3_BUCKET")
Test start/end time with timezone: $(date '+%Y-%m-%d %H:%M:%S %Z')
Integration test result: ${2:-<paste the pytest summary line>}
Worker-recovery test result: $(grep -m1 'VERIFIED | worker-2' evidence/b5_lease_recovery.txt 2>/dev/null | tr -s ' ' || echo '<see evidence/b5_lease_recovery.txt>')
DB-node failure test result: $(for f in evidence/b6_probe_one_node.txt evidence/b6_probe_two_nodes.txt; do [ -f "$f" ] && printf '%s: %s; ' "$(basename "$f" .txt)" "$(grep -m1 summary "$f")"; done; echo)
Load-test result summary: $( [ -f evidence/b9_load.jsonl ] && sed -n 's/.*"concurrency": \([0-9]*\).*"requests_per_second": \([0-9.]*\).*"p95_ms": \([0-9.]*\).*"errors": \([0-9]*\).*/c=\1 rps=\2 p95=\3ms errors=\4/p' evidence/b9_load.jsonl | paste -sd';' - || echo '<see evidence/b9_load.jsonl>')
Known limitations: three YugabyteDB containers, one MinIO server and two workers on ONE Docker host: tolerates one DB container failure (RF3), not two at once and not host or disk loss; originals and backups share one MinIO bucket and disk; DB and S3 do not commit atomically.

Local deployment record (B8)
Docker Compose project name: campus-wallet-backup
Deployment smoke-test results (health, transfer, restore): ${3:-<fill in>}
Redeploy result (data survived the restart): $( [ -f evidence/b8_before_redeploy.json ] && [ -f evidence/b8_after_redeploy.json ] && (cmp -s evidence/b8_before_redeploy.json evidence/b8_after_redeploy.json && echo "yes: /reconcile identical before and after" || echo "DIFFERENT: compare evidence/b8_*_redeploy.json") || echo '<fill in>')
MANIFEST
cat evidence/run_manifest.txt
