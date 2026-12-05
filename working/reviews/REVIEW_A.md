# Review of Workstream A (data layer)

Reviewer: independent, 2026-12-04. Verdict: **PASS**, with 3 non-blocking notes.

## Verdicts

| # | Item | Verdict | Evidence |
|---|---|---|---|
| 1 | Clean rebuild | PASS | `build.py` has `--db` and `--report`, so I built into a copy: `.venv/bin/python -I tool/collections/build.py --as-of 2026-10-31 --db /tmp/revA/c.duckdb --report /tmp/revA/r.md`. Exit 0, 3.6 s, 18 of 18 critical checks pass. The real `collections.duckdb` md5 was unchanged (253427258c...). The report matches the real one except for the build time line. |
| 2 | Tests | PASS | `.venv/bin/python -m pytest tool/tests -q` gives 18 passed in 8.2 s. |
| 3a | 117 unpaid, $1,430,632 | PASS | My SQL on raw CSVs: `invoices where issue_date<=2026-10-31 and (paid_date is null or paid_date>2026-10-31)` gives 117, 1430632. Matches `finance/ar_aging.csv` (117, 1430632) and the macro output. |
| 3b | 54 overdue or failed, $633,245 | PASS | CSV: `paid_date is null and due_date < 2026-10-31` gives 54, 633245. Macro: `status_asof in (overdue, payment_failed)` gives 54. |
| 3c | 7 unapplied, $87,335 | PASS | CSV: `received_date<=as_of and applied_date is null` gives 7, 87335. None of the 7 has an invoice_id in the raw data, and the macro withholds it. |
| 3d | 14 invoices named in tickets | PASS | CSV: `regexp_extract_all(subject||body,'INV-\d{5}')` joined to unpaid invoices gives 14, $309,000. The macro gives 14. All ids exist in the invoice table. |
| 3e | 6 top-50 overdue, $305,760 | PASS | CSV: top 50 active customers by `current_arr, customer_id`, with overdue unpaid invoices, gives 6, 305760 (INV-25662, 25730, 25765, 25784, 25787, 25873). Macro: `is_overdue and is_top50` gives 6, 305760, and top50 covers exactly 50 distinct customers. |
| 3f | Every unpaid invoice has a contact email | PASS | 0 of 117 have a null or non-email value. 0 picked contacts are non-active. |
| 4 | No look-ahead at 2026-06-30 | PASS | See below. |
| 5 | Code read | PASS with notes | See below. |
| 6 | No em dashes in tool/ | PASS | `grep -rI ", " tool/` returns nothing. |

## 4. Look-ahead test

My own harness (`/tmp/revA/leak.py`, written independently of the one in the repo):
- Copy raw tables into a scratch DB.
- Cut them at 2026-06-30: delete invoices issued after it, payments received after it, tickets created after it, contract terms started after it and customers signed up after it. Null the paid, applied, resolved and first-response dates that fall after it, plus the invoice status and payment invoice_id.
- Run the same four macros on the cut copy and on the full build, then compare with `EXCEPT` in both directions.

Result: invoice_state 5536 rows, 0 differences. unapplied_receipts 9 rows, 0. tickets 0 rows, 0. customer_pay_history 492 rows, 0.

Direct checks on `core.invoice_state('2026-06-30')`:
- max issue_date is 2026-06-28.
- `closed_date_asof > 2026-06-30` occurs in 0 rows.
- No column carries a raw future paid_date. The raw `status` is not exposed; `status_asof` is derived.
- 82 invoices are unpaid at that date.
- `core.tickets` is empty (ticket text starts 2026-07-01), so ticket status cannot leak.
- ARR rank comes only from contracts with `term_start <= as_of <= term_end`. `core.unapplied_receipts` max received_date is 2026-06-30. `customer_pay_history` max last_payment_date is 2026-06-29.
- Ticket status near the boundary: at 2026-10-31, 2 tickets are solved in raw but open as of that day (resolved 11-01/02).

Known and documented, not testable by this method: account manager, country, contacts and ticket category are 2026-10-31 snapshots.

## 5. Code read

- **Time zones: no handling (note).** All logic uses naive dates. Policy says due dates use the customer's time zone, but the data has no time zone column and `due_date` is already a date. At 2026-10-31 the only invoices with `days_past_due` 0 are INV-25927 and INV-25929, both US, so no result changes today. Ticket timestamps are naive. Risk is only at the day boundary for UK or Canada customers.
- **Written-off: correct.** All 144 have `paid_date = issue_date + 150`. They are unpaid before that date and `written_off` after. AR ties to the balance sheet in all 46 months (R03).
- **Top 50: correct.** `row_number() over (order by arr desc, customer_id)` on the contract in force. Ranks 49 and 50 are both $43,680 (C1111, C1282), both inside the top 50. Rank 51 is $42,624 (C1440), so the cut is unambiguous. The WORKLOG describes rank 50 against 51 correctly.
- **Contact pick: correct.** It prefers an active "Billing contact", then an active "Account admin and billing", then an active "Account admin". The stale contact is never picked. 9 unpaid invoices carry `contact_is_stale`. No customer has two active billing-role contacts.
- **Invoice id regex: adequate (note).** `INV-\d{5}` has no word boundary, so INV-257871 would match as INV-25787. The data has 0 six-digit ids. The 3 other "INV-####" mentions are 4-digit ids that are not ledger ids and are correctly ignored. Optional hardening: `INV-\d{5}\b`.
- **Card failures (note for B).** `status_asof = payment_failed` applies only after the due date. `card_retry_until` (issue + 7) is exposed for the retry-window rule. In the 7 days after a card invoice is issued, `status_asof` shows `open`. B must use `card_retry_until` for silence. 0 of the 16 unpaid card invoices are inside the window today.
- Handoff claims (R09: status equals the aging file on all 117 rows) are consistent with what I recomputed.

## Required fixes

None.

## Optional

1. Add `\b` to the invoice-id regex.
2. Document the time zone assumption in `core_sql.py`.
