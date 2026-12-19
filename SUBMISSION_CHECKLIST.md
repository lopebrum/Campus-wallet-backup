# Final submission checklist (rubric of 2026-12-19, 100 points)

Tick every box from your own run. Items marked **YOU** cannot be prepared
in advance by anyone else.

## 1. Technical implementation, functionality & report — 30 pts

| Requirement | Where | Status |
|---|---|---|
| B1 three-node YugabyteDB, RF3 | `docker-compose.yml` (`--profile cluster`), `scripts/cluster_status.sh`, `evidence/b1_cluster.txt` | ☐ run |
| B2 atomic double-entry transfer | `app/wallet.py::create_transfer`, `evidence/b2_*` | ☐ run |
| B3 idempotency + last-balance race | `scripts/race_last_balance.py`, `evidence/b3_*` | ☐ run |
| B4 deterministic receipt + backup/restore | `app/receipts.py`, `evidence/b4_*` | ☐ run |
| B5 worker lease recovery | `scripts/lease_demo.sh`, `evidence/b5_lease_recovery.txt` | ☐ run |
| B6 Raft failure: 1 node, 2 nodes, recovery, real numbers | `scripts/probe_writes.py`, `evidence/b6_*` | ☐ run |
| B7 reconciliation + full suite (27 tests) | `scripts/reconcile.sh`, `evidence/b7_*` | ☐ run |
| B8 local deployment from the tag, data survives redeploy | `RUNBOOK_FINAL.md` B8, `evidence/b8_*` | ☐ run |
| B9 load at 1, 5, 10 clients | `scripts/load_transfers.py`, `evidence/b9_load.jsonl` | ☐ run |
| Endterm subsystem still works (A1–A5) | `tests/test_integration.py`, `tests/test_edge_cases.py`, `scripts/demo.sh` | ☐ run |
| Report: architecture, design decisions (atomicity, idempotency, consistency/concurrency), Raft results, 3 load levels, limitations, citations, AI disclosure | `report/FINAL_REPORT.md` | ☐ **YOU** replace every `<from your run …>` |
| Run manifest | `bash scripts/collect_manifest.sh …` → `evidence/run_manifest.txt` | ☐ **YOU** |
| Git repo with final tag | `bash scripts/final_git_commits.sh --step` → `final-release`; `git push --follow-tags` | ☐ **YOU** |

## 2. Presentation slides & delivery — 20 pts

| Requirement | Where | Status |
|---|---|---|
| 10–12 slides in the required order (problem → architecture → wallet → idempotency → receipts → lease → Raft → performance → deployment → limitations & what you learned) | `report/slides/Campus_Wallet_Final_Slides.pptx` (12 slides + 1 backup; speaker notes inside) and `FINAL_SLIDES_OUTLINE.md` | ☐ **YOU** paste screenshots into the dashed frames, replace every `<…>`, edit the chart data |
| Explained "in the student's own words" | speaker notes are a starting point only | ☐ **YOU** rewrite them, rehearse aloud |
| Live demo in the required order | `bash scripts/defense_demo.sh` (7 steps, pauses before each) | ☐ rehearse twice |

## 3. Individual viva / Q&A & contribution — 20 pts

| Requirement | Where | Status |
|---|---|---|
| Explain key code and design decisions | `VIVA_CHEATSHEET.md` (file by file, likely questions) | ☐ **YOU** |
| Small live modifications of your own code | `VIVA_CHEATSHEET.md` → "Live modification drills" (12 drills) | ☐ **YOU** practise each one |
| Accurate individual contribution | `report/WORK_LOG.md`, `git log --oneline endterm..final-release`, report §10 | ☐ **YOU** fill the log honestly |

## 4. AWS Academy Cloud Foundations — 30 pts

| Requirement | Where | Status |
|---|---|---|
| Course completion certificate | download from AWS Academy (Canvas) after finishing the course; submit it as the course asks (e.g. upload with the report, or add as `report/aws_academy_cloud_foundations_certificate.pdf`) | ☐ **YOU** |

This is 30% of the grade and is unrelated to the code: finish the course
modules and the final assessment, then download the certificate.

## Last checks before submitting

```bash
git ls-files | grep -E '(^|/)\.env$' || echo "OK: .env not tracked"
git grep -n "$AWS_SECRET_ACCESS_KEY" || echo "OK: MinIO password not in Git"
grep -rn "<from your run" report/ || echo "OK: no placeholders left"
git tag --list 'endterm*' 'final-release'
```
