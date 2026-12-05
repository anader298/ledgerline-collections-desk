# Where each number and rule comes from

Run everything from the repo root, with `DATA_ROOM` set as in the README.

In the hand-in zip the `working/` folder named below sits beside the code as `handin/working/`.

## Replay numbers (1 July to 31 October 2026, AI off)

`make eval` replays every morning and rewrites `docs/EVALUATION.md`, `docs/EVALUATION_APPENDIX.md` and one file per table, `build/out/eval_<query>.parquet`. Each query is a `-- @query <name>` block in `sql/f_eval.sql`. `make test` runs the checks below.

| Number | Query and column in `sql/f_eval.sql` | Checked by |
|---|---|---|
| 341 sends | `headline`, `sends_total`, row `tool_rules` | no test; read the table |
| 0 payers, 0 disputers chased | `headline`, `chased_payer`, `chased_disputer`; disputes graded on `eval/labels/tickets_labeled.csv` (240 tickets) | `tests/test_release.py` |
| 8 sends to customers with a vague complaint | `headline`, `chased_soft_complainer`; detail in `soft_complainer_sends` | no test |
| 11 and 8 (first-pass script); 62 and 27 (no controls) | `headline`, rows `lead_v0` and `ledger_only` | no test |
| 82.3% untouched (317 of 385) | `headline`, `auto_share_routine_pct` | no test |
| 15 sends dropped at 17:00, 11 of them payers | `release_drops` | `tests/test_release.py` |
| up to 10 of 341 sends, $58,892 | `post_release_gap` | no test |
| Marcus 1.62 h, Dana's added calls 0.43 h, total 2.05 | `marcus_weekly` (minutes per item: `assumptions`) | no test |
| $559,997 overdue, up 15.8% | `maya_monthly` | `tests/test_holds_and_reads.py` |
| 2 of 15 hostile drafts passed | `tone_results`; the 15 are the rows marked `block` in `eval/labels/adversarial_drafts.csv` | no test |
| about 308 sends on working days | arithmetic on the replay output, not a saved query: 341 less 20 repeated card reminders and 13 weekend sends | none |
| 23 h a week today | data room `docs/processes.md`: FIN-1 16 h, FIN-2 7 h | team estimate |

## Disputes, renewals, leads

| Number | Source | Checked by |
|---|---|---|
| 14 disputed invoices, $309,000; 10 solved and unchanged, $192,192 | `collections/disputes.py`; `working/part3/sql/d01_disputes.sql` | `tests/test_disputes.py` |
| 28 of 35 churned renewals red; 0 of 166 green churned | `renewals/replay.py`; `working/part2/EVAL_PART2.md` | `renewals/test_renewals.py` |
| Lead Desk: 16.9 h to 1.0 h; 0 of 559 bad links, up to 15.2% | `leads/replay.py`; `working/part3/EVAL_SAL1.md` | `tests/test_leads_tab.py` |

## Value model (deck slides 1, 6, 7, 8, 12)

NRR 97.0% to 97.6%, $186K cash, $72K ARR and $27K enterprise value come from `working/part4/VALUE_MODEL.md` and `working/part4/sql/v01_baselines.sql`, `v02_modules.sql`, `v03_exit.sql`. Those queries, and the ones in `working/part2/sql/` and `working/part3/sql/`, ran on my own DuckDB load of the data room. That database is not in this repo, so they show the query and the result but do not re-run from a clone as they stand.

## Rules

Every rule, its owner, its policy source and the quoted policy line: `docs/rules.md` (built from `collections/rules.yaml`). Policy sources such as `docs/collections_policy.md` are data-room files, not files in this repo's `docs/`.

Five rules also quote the COO (4 Dec 2026): `HOLD_DISPUTE`, `HOLD_ACCOUNT_DISPUTE`, `HOLD_TICKET_UNREAD`, `REVIEW_CALL_DANA`, `SEND_SECOND_REMINDER`. Those words are in `docs/maya_decisions.md`. `tests/test_engine.py` checks that every policy and COO quote appears word for word in its source.

Thresholds (calls of $5,000 or more to Dana, 4 clean weeks and 30 clean sends, the $25,000 cap, the AI gate and bar) are set in `collections/config.yaml`, each with a comment saying who decided. "COO, 2026-12-04", "Maya (hh:mm)" and `MAYA_LOG` there and in the deck footers all mean my chat with the COO on 4 Dec 2026; the full log is not included.

## Reading `working/` and the code comments

- `tool/` in a path means this repo's root. `part2/`, `part3/`, `part4/` mean `working/part2/`, `working/part3/`, `working/part4/`.
- `REVIEW_x` or "review X" means `working/reviews/REVIEW_x.md`: A data layer, B decision engine and ticket signals, C payment matching, D drafting and tone guard, E queue screens, F evaluation, G to K later changes, SAL1 the Lead Desk. "Workstream A" to "F" are the same six parts.
- A fix names the finding it answers in a comment or test (search the code for `REVIEW_K M1`, for example).
- Review reports quote the numbers at the time of each review; current numbers are in `docs/EVALUATION.md`.
- WORKLOG, plan files, `monday_brief_detail.md`, reviewer scratch scripts and other commit ids are build notes, not included.
