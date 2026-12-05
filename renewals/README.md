# Renewals pilot (secondary)

Every Monday each account manager gets their renewals for the next 90 days, red first, with one screen of facts and one suggested step. It reads the same data layer as Collections Desk and shows its overdue invoices and disputes, so nobody meets an unpaid invoice or a complaint for the first time on the renewal call. It never contacts a customer. No AI.

In the app it is a read-only tab for Dana only until collections runs cleanly.

Run from the repo root after `sh run.sh` has built `build/collections.duckdb`:

```
.venv/bin/python -I renewals/brief.py --as-of 2026-10-31   # briefs in outbox/renewals/, table in build/out/renewals_desk.parquet
.venv/bin/python -I renewals/replay.py                     # replay, writes `working/part2/EVAL_PART2.md` (in the hand-in zip: `handin/working/part2/`)
.venv/bin/python -I -m pytest -q renewals                  # 10 tests
```

- `risk.py`: bands (red under 50% of seats active last complete month, amber 50 to 70%, green 70%+, unknown if no usage), brief facts, Part 1 context, next step by rule.
- `brief.py`: one markdown brief per account manager plus the table a desk lane reads.
- `replay.py`: every month end June 2025 to May 2026 as that morning, scored against what happened.

Replay (`working/part2/EVAL_PART2.md` (in the hand-in zip: `handin/working/part2/`)), every score 60 to 90 days ahead: 28 of 35 churned renewals were red, 76.9% of churned ARR; 0 of 166 green renewals churned; 41 of 69 red renewals renewed anyway.
