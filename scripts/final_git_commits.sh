#!/usr/bin/env bash
# Adds the final-project work on top of the endterm history as 8
# Conventional Commits, then tags `final-release`.
#
#   bash scripts/final_git_commits.sh           # commit all groups, then tag
#   bash scripts/final_git_commits.sh --step    # pause before each commit
#
# Run it in your endterm repository after copying the final files in.
# Commits use the real current time; run --step while you work through
# B1-B9 so the history follows the real order of work.
set -euo pipefail
cd "$(dirname "$0")/.."

STEP=0
[ "${1:-}" = "--step" ] && STEP=1
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

git rev-parse -q --verify HEAD >/dev/null || die "no commits yet: run scripts/init_git_history.sh first"
git rev-parse -q --verify refs/tags/endterm >/dev/null || die "tag 'endterm' not found"
git rev-parse -q --verify refs/tags/final-release >/dev/null && die "tag 'final-release' already exists"

N=0
commit() {
  local message=$1; shift
  N=$((N + 1))
  if [ "$STEP" = 1 ]; then
    printf '\nCommit %d: %s\n  files: %s\nPress Enter to commit (Ctrl-C to stop) ' "$N" "$message" "$*"
    read -r _
  fi
  git add -A -- "$@"
  if git diff --cached --name-only | grep -Eq '(^|/)\.env$'; then
    die ".env is staged; check .gitignore"
  fi
  if git diff --cached --quiet; then
    printf 'skip (nothing changed): %s\n' "$message"
    return
  fi
  git commit -q -m "$message"
  printf '%s\n' "$(git log -1 --format='%h %s')"
}

commit "feat(infra): add three-node YugabyteDB cluster profile and second worker" \
  docker-compose.yml .env.example .gitignore .dockerignore

commit "feat(catalogue): add wallet tables, in-place schema upgrade and transaction retry" \
  app/schema.sql app/config.py app/db.py

commit "feat(wallet): add atomic transfers with row locks, idempotency and ledger" \
  app/wallet.py

commit "feat(api): add account, transfer, ledger and reconcile routes with honest 503s" \
  app/main.py

commit "feat(worker): generate deterministic receipts before backup jobs" \
  app/receipts.py app/worker.py

commit "test(integration): add Part C wallet tests, race, receipt and lease-guard tests" \
  tests/

commit "feat(scripts): add load, race, failure-probe, lease, cluster and reconcile scripts" \
  scripts/

commit "docs(report): add final runbook, report, 12-slide outline and run evidence" \
  README.md RUNBOOK.md RUNBOOK_FINAL.md SUBMISSION_CHECKLIST.md report/ evidence/

if [ -n "$(git status --porcelain)" ]; then
  git status --short
  die "files above are not in any commit; add them to a group in this script"
fi

git tag -a final-release -m "Final project release"
printf '\n'
git log --oneline --decorate -n 20
printf '\nNext: git push origin main --follow-tags\n'
