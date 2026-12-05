# Review of Workstream B (decision engine and ticket signals)

Reviewer: independent, 2026-12-04. Verdict: **PASS after fixes**. Rules-only mode (AI off until Legal confirms the DPA) is safe to run on Monday with the fallback below switched on. Every number here comes from DuckDB (`tool/sql/b_decisions.sql` B11, B12, and the summary queries in `reader_compare.py`).

## 1. The 7 rules-only misses

Replay 2026-07-01 to 2026-10-31, every day, empty action log. Before the fix, rules alone sent on 7 invoices (90 invoice-days, 12 invoice-stages) where the cached LLM labels did not.

| Invoice | Customer | Ticket | Quote | Cached LLM label | What the LLM path did |
|---|---|---|---|---|---|
| INV-25528 | Yates Accounting | T880334 | "We downgraded expecting immediate savings but the next invoice is the same as before." | dispute 0.6 | hold |
| INV-25537 | Holloway Strategy | T880010 | "Looking for an explanation of the charge on our statement dated the 15th. It doesn't match our plan price" | dispute 0.5 | review |
| INV-25573 | Finch Design Partnership | T880588 | "The partial charge was $212.50 and our approver signed off on $200 based on your pricing page. What accounts for the extra?" | dispute 0.55 | review |
| INV-25574 | Millbrook Architecture | T880050 | "This is a potential GDPR issue and I need to know what data you're still holding and sending to." | escalation 0.45 | review |
| INV-25885 | Riverside Consulting Group | T880631 | "Downgraded last week to save money. Where's my credit?" | dispute 0.5 | review |
| INV-25887 | Thornfield Creative | T880721 | "Just want to make sure we weren't charged for overlapping days." | dispute 0.4 | review |
| INV-25895 | Northgate Digital | T880820 | "could you revert us to the previous plan and reverse the prorated charge?" | dispute 0.6 | hold |

Finding: "the AI stopped 7 complaining customers" overstates it. The cached labels were written by the B agent, not a person or a live model. They held only 2 of the 7; the other 5 went to a person. Workstream F's separately written labels (`tool/eval/labels/tickets_labeled.csv`) cover 3 of these 7 tickets: T880631 is a soft dispute, while T880010 and T880721 are unrelated.

### Fix (behind config, B's files only)

- `ticket_signals.py`: when the rules would say `unrelated` but the ticket talks about money between the customer and Ledgerline (charge, proration, credit, refund, plan change, downgrade), or about privacy, confidentiality or a formal complaint, the rules pass now returns `unclassified` at 0.45. That sits in the review band, so it never causes a send or a hold. Mentions of the customer's own clients, credit notes and reverse charge keep a ticket `unrelated`.
- `engine.py`: a new `unclass` CTE. Any `unclassified` ticket from that customer in the last `rules_unclassified_lookback_days` (45) sets `unclear`. A due reminder then becomes `REVIEW_TICKET_UNCLEAR` in Marcus's queue (top 50 goes to Dana as before).
- `config.yaml`: `rules_unclassified_review: true`, `rules_unclassified_lookback_days: 45`. Setting the flag to false restores the old behaviour exactly.
- `reader_compare.py --fallback-replay` runs three variants (cached LLM, rules before, rules after) and writes `build/out/rules_fallback_replay.parquet`.

### Before and after (123 days)

| Variant | Sends/day standing | Holds/day standing | Reviews/day standing | New sends | New holds | New Marcus reviews | Marcus reviews/week | Ticket-review min/week at 5 min |
|---|---|---|---|---|---|---|---|---|
| cached LLM | 26.60 | 17.52 | 5.00 | 307 | 455 | 40 | 2.28 | 3.4 |
| rules before | 27.33 | 15.56 | 5.03 | 314 | 424 | 40 | 2.28 | 3.1 |
| rules after | 26.33 | 15.56 | 6.04 | 303 | 424 | 57 | 3.24 | 8.3 |

"Standing" counts an item every day it shows, because the log is empty. "New" counts each invoice, rule and stage once, on its first day. That is closer to what Marcus handles once the log clears what he acted on. The busiest single day for new ticket reviews is 2 under every variant. The busiest week after the fix is 4.

- Complaint chases: before, 7 invoices and 90 invoice-days. After, **0**.
- Cost: on 3 invoices (Studio Marsh INV-25471, Stanhope Pemberton INV-25653, Abara INV-25681) the fallback asks Marcus where the LLM path would have sent. That adds 34 invoice-days of review and no chases. Yates and Northgate become reviews, not holds as on the LLM path, so Marcus decides.
- Marcus: 57 vs 40 new review items over the window, 3.24 vs 2.28 a week. Ticket reviews come to about 8 minutes a week at 5 minutes each, well inside the 2.5 hours.
- On 2026-10-31 the fallback changes nothing. Rules only: 35 send, 23 hold, 8 escalate, 6 human_review, 45 no_action, the same with and without it.
- Precision, judged against F's labels (240 tickets): every ticket F calls a dispute or escalation is now caught by the rules pass, 7 of the soft ones only through `unclassified`. 25 tickets F calls unrelated are flagged `unclassified`, which costs review time and causes no sends.
- Caveat: I tuned the patterns on the same tickets the cache covers. Expect new phrasings to slip through. Re-check the agreement table monthly.

## 2. Policy acceptance cases (tests in `tests/test_engine.py`, rules only, every week Jul to Oct plus 2026-10-31)

- No top 50 invoice is ever `send` or `auto_send_ok`, in supervised mode and in `send_mode: auto`: **pass**.
- No dispute is chased, including on solved and How-to tickets (INV-25712, INV-25834, INV-25787 held every week from the ticket on): **pass**.
- No paid-but-unmatched invoice is chased. Kingsway INV-25469 is `HOLD_POSSIBLE_PAYMENT` with PAY-65805, and it stays held under the same-amount stub when C's matcher is missing: **pass**.
- Failed cards are quiet during the 7-day retry. No send or review on any card invoice while as_of is on or before `card_retry_until`, checked every third day Aug to Oct: **pass**.

## 3. Look-ahead

- The core macros are clean. Tickets use `created_at < as_of + 1 day` with status as of that date. Receipts use `received_date <= as_of` and `applied_date > as_of`. Pay history uses `applied_date <= as_of`. Invoices use `paid_date > as_of`.
- **Fixed:** `engine.decide` trusted caller-supplied signals and action log rows without a date filter. `FACTS_SQL` now drops tickets created after as_of and log rows dated after it. The test feeds 2026-10-31 signals and October log rows into a 2026-09-15 run, and the decisions are identical. A second test checks that every evidence ticket and payment id is dated on or before as_of.
- Residual, not fixed (not B's data): billing contacts, `account_manager` and ticket `priority` are current snapshots. `CACHE_SCOPE_SQL` chooses which tickets get a cached LLM label using data up to 2026-10-31; this affects auto mode only, not Monday's rules mode. The cached labels were written on 2026-12-04, and nobody can prove the labeller ignored later context.

## 4. Other fix

- **Bug:** `REVIEW_TICKET_UNCLEAR` and `REVIEW_TOP50` keyed on `would_contact`, so after Marcus approved the reminder the review fired again every day. Both now key on `would_send`. Test: INV-25885 goes to `NO_ACTION_WAITING` the day after its approval is logged. Empty-log replays are unchanged: rules-before and cached-LLM match the pre-change snapshot on all 13,439 rows each.
- Open for E: no action word records Marcus's "hold with note" on a review item, so that item comes back daily until its 45-day window ends.

## Test suite

`.venv/bin/python -m pytest tool/tests`: 214 passed, 0 failed. The known `test_tone.py` failure no longer reproduces; D's files were not touched. `test_engine.py` went from 52 to 71 checks.

## Files changed

`tool/collections/ticket_signals.py`, `engine.py`, `rules.yaml`, `config.yaml`, `reader_compare.py`, `tool/tests/test_engine.py`, `tool/sql/b_decisions.sql` (B11, B12), plus this file.
