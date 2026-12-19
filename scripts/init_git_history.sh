#!/usr/bin/env bash
# Builds the repository history as 9 Conventional Commits, then adds the
# `endterm` and `endterm-pre-defense` tags.
#
#   ./scripts/init_git_history.sh            # commit everything, tag
#   ./scripts/init_git_history.sh --step     # pause before each commit
#
# Commits use the real current time (no back-dated timestamps). The file
# groups are the same as the "Commit N" boxes in RUNBOOK.md, so you can
# either run this once or type the commits by hand while doing A1-A5.
# It refuses to run on a repository that already has commits, and it
# never stages .env.
set -euo pipefail
cd "$(dirname "$0")/.."

STEP=0
[ "${1:-}" = "--step" ] && STEP=1

die() { printf 'error: %s\n' "$*" >&2; exit 1; }

[ -d .git ] || git init -q -b main
git rev-parse -q --verify HEAD >/dev/null && \
  die "this repository already has commits; run it only on a fresh 'git init'"
git config user.name >/dev/null || die "set git config user.name first"
git config user.email >/dev/null || die "set git config user.email first"

N=0
commit() {
  local message=$1; shift
  N=$((N + 1))
  if [ "$STEP" = 1 ]; then
    printf '\nCommit %d: %s\n  files: %s\nPress Enter to commit (Ctrl-C to stop) ' "$N" "$message" "$*"
    read -r _
  fi
  git add -- "$@"
  # Hard stop if a secret file was staged by mistake.
  if git diff --cached --name-only | grep -Eq '(^|/)\.env$'; then
    die ".env is staged; check .gitignore"
  fi
  git commit -q -m "$message"
  printf '%s\n' "$(git log -1 --format='%h %s')"
}

commit "chore(repo): add gitignore, env template and pinned requirements" \
  .gitignore .dockerignore .env.example requirements.txt

commit "feat(infra): add Dockerfile and single-node compose stack with healthchecks" \
  Dockerfile docker-compose.yml

commit "feat(catalogue): add file catalogue schema, settings and repository layer" \
  app/__init__.py app/config.py app/schema.sql app/db.py app/jsonlog.py

commit "feat(integrity): add streaming SHA-256 and constant-time digest comparison" \
  app/integrity.py

commit "feat(storage): add private MinIO client with sha256 object metadata" \
  app/storage.py

commit "feat(api): add upload, catalogue, download and restore endpoints" \
  app/main.py

commit "feat(worker): add leased backup worker with checksum verification" \
  app/worker.py

commit "test(integration): add loss script, edge-case tests and receipt fixtures" \
  scripts/simulate_loss.py scripts/demo.sh scripts/collect_manifest.sh \
  scripts/init_git_history.sh tests/

commit "docs(report): add README, runbook, report, slides outline and run evidence" \
  README.md RUNBOOK.md report/ evidence/

# Anything left over (other than ignored files) means a file was missed.
if [ -n "$(git status --porcelain)" ]; then
  git status --short
  die "files above are not in any commit; add them to a group in this script"
fi

git tag -a endterm -m "Endterm pre-defense release"
git tag -a endterm-pre-defense -m "Endterm pre-defense release"

printf '\n'
git log --oneline --decorate
printf '\nNext: git remote add origin <url> && git push -u origin main --follow-tags\n'
