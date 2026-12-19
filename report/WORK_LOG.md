# Work log and contribution record

Individual project: every row is my work; AI assistance is recorded below. Fill one row per working
session on the day you do it (the B3 rubric asks for a steady log), and
make the matching commit the same day. Dates and commits must match
`git log --format='%h %ad %s' --date=short`.

| Date | Hours | What I did | Result / evidence | Commit |
|---|---|---|---|---|
| 2026-12-05 | | Endterm: scaffold, compose, catalogue, integrity, storage, API, worker, tests | A1–A5 passed, `evidence/a*` | `endterm` tag |
| 2026-12-07 | | Endterm pre-defense | grade / feedback: | |
| 2026-12-19 | | B1: three-node cluster, upgraded endterm schema in place | `evidence/b1_cluster.txt` | `5528455`, `75d97e0` |
| 2026-12-19 | | B2–B3: wallet, ledger, idempotency, race | `evidence/b2_*`, `b3_*` | `81127d9`, `9cbd229` |
| 2026-12-19 | | B4: deterministic receipts and their backup | `evidence/b4_*` | `e1a72ce` |
| 2026-12-19 | | B5: lease recovery experiment | `evidence/b5_lease_recovery.txt` | |
| 2026-12-19 | | B6: one-node, two-node, recovery experiments | `evidence/b6_*` | `dc5d926` |
| 2026-12-19 | | B7: reconciliation, 27-test suite | `evidence/b7_*` | `17e941e` |
| 2026-12-19 | | B8: deployment from a clean clone, redeploy; fixed Windows line endings | `evidence/b8_*` | `bfd70de` |
| 2026-12-19 | | B9: load at 1/5/10 clients, report, slides, `final-release` | `evidence/b9_load.jsonl` | `final-release` |
| | | Defense rehearsal (`scripts/defense_demo.sh`) | `evidence/defense_*` | |

## AI assistance (honest record)

| What | Tool | How I checked it |
|---|---|---|
| Code drafts for wallet, receipts, cluster compose, helper scripts, tests | Claude (Anthropic) | Read every line, ran all tests and experiments myself, practised the viva modification drills |
| Report, slides and runbook outlines | Claude (Anthropic) | Replaced every placeholder with my own measured results |
| Running B1–B9 in Docker on my machine and making the final-project commits | Claude (Anthropic) | Evidence files in `evidence/`, `git log endterm..final-release` |
