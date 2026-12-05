# Review of workstream E (queue UI), 2026-12-04

Verdict: CONDITIONAL PASS after fixes. Before the fixes: FAIL on the disputed line (wrong by $3,876) and on top-50 leakage to Marcus outside his own lane. All figures below came from DuckDB queries (the app's `queue_data.sql`, the data room, and the new test), none computed by hand.

## 1. Reconciliation of Dana's strip, 31 Oct 2026

| Line | UI before | Lead (DuckDB) | UI after | Why they differ |
|---|---|---|---|---|
| Overdue before matching | 54 invoices, $633,245 | 54, $633,245 (finance.overdue_now) | 54, $633,245 | Ties. Same set invoice for invoice. |
| Matched by an unapplied receipt | 4 invoices, $73,248 (auto band only) | $83,448 (6 invoices, name plus exact amount) | 4, $73,248 | Different definition, see below. |
| Overdue after matching | 50, $559,997 | not stated | 50, $559,997 | Valid. Shown with a tie-out line. |
| Median days late | 25.5 | n/a | 25.5 | Same 50 invoices. |
| Disputed | 13, $305,124 | 14, $309,000 | 14, $309,000 | BUG in E, fixed. |

Paid-unmatched $83,448 versus $73,248 matched. Both are valid, they answer different questions. The lead's number is every overdue invoice whose customer has a receipt of the same amount: 6 invoices. Four are auto-band matches (62,688 + 6,324 + 3,672 + 564). The other two are INV-25852 and INV-25469, both $5,100 at Kingsway, against ONE $5,100 receipt (PAY-65805). One receipt can pay only one of them, so $83,448 counts $5,100 twice if read as dollars paid. E nets only auto-band matches and leaves the ambiguous receipt un-netted until Marcus picks. This is the conservative reading and matches the COO definition (after matching, same cut-off). The strip now says so: "1 receipt(s) worth $5,100 could pay more than one invoice, so they wait for Marcus's pick and are not netted." Two further auto matches (INV-25937, INV-25951) are not yet due, so they do not touch overdue.

Disputed bug. E counted only invoices held under a HOLD_DISPUTE rule (13, $305,124). The lead counts invoices a ticket disputes by invoice number (14, $309,000). The missing one is INV-25718, Mercer & Banerjee, $3,876: ticket T880648 disputes it, but the customer also raised a cancellation ticket, so B routes it to ESCALATE_LEGAL_CHARGEBACK_CANCEL and it never reached the "hold" filter. Fix: disputed = held under a dispute rule OR any invoice with a ticket signal `dispute` (in `maya_metrics`, `tool/collections/queue_data.py`). Disputed stays inside the overdue total and is shown on its own line. No disputed invoice is also auto-matched (checked in DuckDB), so no double count.

Labels added to the strip: tooltips on all three figures and a tie-out sentence: 54 invoices $633,245, less 4 already paid $73,248, leaves 50, $559,997; 14 disputed $309,000 on its own line; pending $5,100 receipt not netted. Last year's comparison (31 Oct 2025, $483,715, median 39.5) uses the same query and live matching, so same definition; no disputed figure because ticket text starts 1 Jul 2026.

Note for the lead: "paid but unmatched $83,448" should be quoted as "$78,348 of receipts" if dollars paid is meant (the double-counted Kingsway $5,100 removed). This is a flag, not an E change.

## 2. Marcus's rules

- Supervised mode: every send is its own Send click (35 waiting at 31 Oct). `run_auto_sends` returns 0 while supervised (test). PASS.
- Off switch: `write_eml` raises while paused, so clicked, batch and automatic sends all stop; also writes `state/send_switch.json` for B's engine. Tests cover the single and batch path. PASS.
- Sent log: lists sent_on_click, batch_approved, approved, edited_and_approved, auto_sent with time, customer, amount, who, recipient and draft hash; yesterday and today. Reviewed the query and the join to invoices; correct. PASS.
- Top 50: the queue lane was already clean (test). FAIL found elsewhere: Marcus could open the Dana screen (6 top-50 calls, contacts), the Held list (7 top-50 holds, up to $67,968), the account-manager questions and "since yesterday" (not filtered). Fixed: when the signed-in name is neither Dana nor an account manager, hold list, changes, AM asks and the Dana screen exclude top 50 (Dana screen shows a one-line notice). Verified in the running app as Marcus: none of Riverside, Westbrook, Upton & Bell, Okafor & Nakamura, Jessop & Orwell, Achebe, Eastman & Wexler appears on the Dana, Held or AM screens. Limit: the name is typed, there is no login, so this is a view rule, not security.
- Supervised toggle: anyone could switch it off. Now disabled unless the name contains Dana. The off switch stays open to everyone.

## 3. Day one (35 sends)

Implemented: "First run: approve a group at once" above the send list, supervised mode only and only while no message has gone out on an earlier morning. One expander per template (courtesy 12, $138,240; day7 14, $169,868; failed_card 9, $9,290) showing the full list (customer, invoice, amount, days late, recipient) and a sample message, and one button per group. Each message is still its own .eml and its own log line (`batch_approved`, counted separately in the supervised stats as "batched" so Dana can tell clicks from batch approvals). Excluded from batches: top 50, tone failures, stale or fallback contacts. Skip on a line before clicking removes it from the group. Paused means nothing is written. It disappears after the first day with sends. Not an automatic send: three clicks, still Marcus's.

## 4. Tests

`tool/tests/test_queue_ui.py`: 6 original tests plus 5 new (strip ties to the data room, top 50 flags, batch per template with eml and log, batch refused while paused, first run ends). Full suite result is in the lead's report line.

## Files changed

`tool/app.py`, `tool/collections/queue_data.py`, `tool/tests/test_queue_ui.py`, `tool/docs/screens/shoot.py` (adds `user` link param; Dana screen shot as Dana) and the five screenshots in `tool/docs/screens/`.
