#!/usr/bin/env bash
# B1/B6: cluster membership, replication factor and node status.
#   ./scripts/cluster_status.sh            # asks yb1
#   ./scripts/cluster_status.sh yb3        # asks another node (yb1 stopped)
set -euo pipefail
cd "$(dirname "$0")/.."
NODE=${1:-yb1}
echo "== $(date '+%Y-%m-%d %H:%M:%S %Z') yb_servers() via $NODE"
docker compose exec -T "$NODE" bin/ysqlsh -h "$NODE" -U yugabyte -d yugabyte -c \
  'SELECT host,port,node_type,cloud,region,zone FROM yb_servers() ORDER BY host;'
echo "== yugabyted status ($NODE)"
docker compose exec -T "$NODE" bin/yugabyted status --base_dir=/home/yugabyte/yb_data \
  | grep -E 'Status|Replication Factor|YugabyteDB UI|Data Dir' || true
YBADMIN=(docker compose exec -T "$NODE" bin/yb-admin --master_addresses yb1:7100,yb2:7100,yb3:7100)
echo "== tablet servers (ALIVE / DEAD)"
"${YBADMIN[@]}" list_all_tablet_servers 2>/dev/null | awk 'NR>1 {print "  " $2, $4}' || true
echo "== Raft per tablet: leader and replicas of each wallet/catalogue table"
for table in accounts transfers ledger_entries files backup_jobs; do
  "${YBADMIN[@]}" list_tablets ysql.yugabyte "$table" 2>/dev/null | awk 'NR>1 {print $1}' |
  while read -r tablet; do
    replicas=$("${YBADMIN[@]}" list_tablet_servers "$tablet" 2>/dev/null |
      awk 'NR>1 {printf "%s=%s ", $2, $3}')
    printf '  %-15s %s  %s\n' "$table" "${tablet:0:8}" "$replicas"
  done
done
