# Independent review: Workstream C (payment matching)

Reviewer re-ran everything; nothing taken from C's report. Scratch scripts were in /tmp/rc (not committed). C's code and tests were not changed.

## Verdict: PASS with 2 recommended fixes (none block the acceptance criteria)

| # | Item | Result |
|---|---|---|
| 1 | Tests pass | PASS |
| 2 | Backtest auto precision 100% | PASS |
| 3 | No look-ahead | PASS |
| 4 | Today's 7 receipts | PASS |
| 5 | Adversarial cases | PASS with 2 weaknesses (below) |
| 6 | No em dashes | PASS |

## 1. Tests
`.venv/bin/python -m pytest tool/tests -q` gave 38 passed (9.6 s).

## 2. Backtest (re-run fresh via matching.backtest_matching, metrics from tool/sql/c_match_backtest.sql in DuckDB)
- 2026: 501 bank receipts. auto 482 of 482 correct (100.0%), 0 wrong; suggest 3 of 3; ambiguous 15 of 16; truth in candidates 501 of 501.
- 2022 to 2026: 2,559 receipts. auto 2,463 of 2,463 correct (100.0%), 0 wrong; suggest 30 of 30; ambiguous 64 of 66; coverage 2,559 of 2,559.
Matches WORKLOG C exactly.

## 3. Look-ahead
- Candidate set comes from core.invoice_state(received_date): open means paid_date IS NULL or paid_date > as_of, and issue_date <= as_of (core_sql.py lines 24 and 75). The true invoice is never marked closed on the receipt date: for all 2,559 non-card payments the true invoice paid_date is strictly after received_date (0 exceptions, queried).
- Candidates issued after the receipt date: 0. Candidates already closed on or before the receipt date: 0 (of 521 candidate rows in 2026).
- true_invoice_id is not read by the matcher. I re-ran match_receipts on a payments frame without that column: top pick identical for every 2026 receipt.
- customer_pay_history uses applied_date <= as_of.
- Residual, minor: customer names and signup dates are current snapshots (C lists this as open issue 4). Not a leak of invoice state.

## 4. Today's 7 receipts (as of 2026-10-31)
- PAY-65805 Kingsway $5,100: ambiguous, INV-25469 and INV-25852 both returned, both score 50. PASS.
- PAY-65796 Achebe + Pemberton $8,000 wire: INV-25951 (auto). PASS.
- PAY-65750 Jessop & Orwell $62,688: INV-25784 (auto). PASS.
- Others: PAY-65806 to INV-25845, PAY-65807 to INV-25937, PAY-65808 to INV-25867 (auto, memo), PAY-65766 to INV-25806 (auto). All as specified.
- Note: the Kingsway top row (rank 1) is INV-25469, chosen oldest first. Band is ambiguous so B must not preselect it.

## 5. Adversarial cases (scratch, on live open invoices at 2026-10-31)
- Equal amounts, same customer, no memo (Quill, Mott & Co, $1,632, INV-25708 and INV-25975): ambiguous, both held. OK. Same with a typo memo "INV-99999" and with a memo naming an already-paid invoice: still ambiguous. OK.
- Similar or shared names: payer "Greystone" (prefix shared by 7 customers) and "Greystone Technology Services Inc" (bank added a suffix): suggest only, never auto. OK. There are no customer pairs where one name is a word-prefix of another today.
- Memo typo landing on another customer's open invoice with a different amount, payer name correct: suggest, with the payer's own exact-amount invoices also listed. OK. Memo "PO 25784" (a PO number equal to someone else's invoice id): suggest, both candidates shown. OK.
- Parent company payer ("Globex Holdings Parent Corp") with no memo: suggest, amount only. OK.

Weaknesses found (not triggered in 5 years of history, but the auto band can be wrong in these cases):
- W1 (medium). Memo route does not require any name signal. Payer "Globex Holdings Parent Corp" with memo naming INV-25991, right amount and method, is auto (score 80). If the memo has a typo that hits a different customer's open invoice of the same amount and the payer name is unrecognised (parent, trading name), it auto-matches the wrong invoice. When the payer name does match a customer, the contradiction check correctly drops it to suggest. Suggested fix: when the payer name matches no customer, require either the exact amount to be unique across all open invoices, or cap at suggest.
- W2 (low). Memo names an invoice that is not open (already paid, or a typo), and the payer has exactly one open invoice at that amount: band is auto (ADV7, INV-24521 memo, INV-25991 auto) with only a note. This could be a duplicate payment of the named invoice. Suggested fix: if the memo names an id that is not open, cap at suggest. The receipt_notes text already says so, but the band does not.
- Method mismatch correctly caps at suggest (card invoices paid by ACH), so a mismatch cannot reach auto.

## 6. Em dashes
Zero in matching.py, c_match_backtest.sql, test_matching.py, WORKLOG.md, and the string columns of match_candidates.parquet and receipt_blocks.parquet.

## Required fixes
None for acceptance. Recommended before go-live: W1 and W2 (cap at suggest), each with a test.
