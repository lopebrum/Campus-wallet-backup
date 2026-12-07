#!/usr/bin/env bash
# Writes evidence/run_manifest.txt (lab Part D1, endterm fields) from the
# real environment. Run it after the A5 test, then fill in the blanks.
#   ./scripts/collect_manifest.sh "Nur <student id>" "<test result line>"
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
Endterm tag: endterm, endterm-pre-defense
Host machine (OS, CPU, RAM): $(os_info); $(cpu_info); $(ram_info)
Docker / Docker Compose version: $(docker --version); $(docker compose version)
MinIO endpoint (local run): http://localhost:9000
S3 bucket name (masked): $(mask "$S3_BUCKET")
Test start/end time with timezone: $(date '+%Y-%m-%d %H:%M:%S %Z')
Integration test result: ${2:-<paste the pytest summary line>}
Known limitations: single YugabyteDB node, single MinIO server and one worker on one Docker host; originals and backups share one bucket and one disk, so this protects against object loss, not host or disk loss.
MANIFEST
cat evidence/run_manifest.txt
