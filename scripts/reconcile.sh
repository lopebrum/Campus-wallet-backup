#!/usr/bin/env bash
# B7: wallet reconciliation straight from YugabyteDB (the lab's two queries).
# 1) total balance per run must not change across failure tests;
# 2) the second query must return 0 rows (every transfer = 1 DEBIT + 1 CREDIT, net 0).
#   ./scripts/reconcile.sh [node]
set -euo pipefail
cd "$(dirname "$0")/.."
NODE=${1:-yb1}
SQL() { docker compose exec -T "$NODE" bin/ysqlsh -h "$NODE" -U yugabyte -d yugabyte -c "$1"; }
echo "== $(date '+%Y-%m-%d %H:%M:%S %Z') reconciliation via $NODE"
SQL 'SELECT run_id, count(*) AS accounts, sum(balance) AS total_balance FROM accounts GROUP BY run_id ORDER BY run_id;'
SQL 'SELECT run_id, status, count(*) FROM transfers GROUP BY run_id, status ORDER BY 1, 2;'
SQL "SELECT t.transfer_id, count(*) AS entries,
  count(*) FILTER (WHERE l.direction='DEBIT') AS debits,
  count(*) FILTER (WHERE l.direction='CREDIT') AS credits,
  sum(CASE WHEN l.direction='DEBIT' THEN l.amount ELSE -l.amount END) AS net
FROM transfers t JOIN ledger_entries l USING(transfer_id)
GROUP BY t.transfer_id
HAVING count(*)<>2
  OR count(*) FILTER (WHERE l.direction='DEBIT')<>1
  OR count(*) FILTER (WHERE l.direction='CREDIT')<>1
  OR sum(CASE WHEN l.direction='DEBIT' THEN l.amount ELSE -l.amount END)<>0;"
