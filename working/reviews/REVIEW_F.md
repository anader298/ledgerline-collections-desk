# REVIEW F: independent review of the evaluation harness

Reviewer: independent, read only. Every number below was run in DuckDB by me against `tool/build/out/eval_tool_decisions_raw.parquet`, `dataroom.duckdb` (finance, support) and `tool/eval/labels/tickets_labeled.csv`. Scripts were in /tmp, nothing in the repo was changed except this file.

## Verdict

The two zero claims hold under every stricter definition I could build, and the 83.7% and 2.39 h figures reproduce. The harness is honest about most limits. Three things are weaker than the doc says: the replay is not strictly "that morning" (same-day receipts and tickets are visible), "zero disputers" is measured against labels the evaluation agent wrote on 240 of 1,041 window tickets, and the 62 and 27 baseline is a worst-case strawman. Fix the wording and add three gallery lines, and the evaluation is defensible in an interview.

## Claims, my number, match

| Claim | Independent number | Result |
|---|---|---|
| Chased a payer 0 (AI off) | 0 on first sends (321), 0 on all 3,410 raw send rows, no dedupe, any day, strict rule received_date <= send day | match |
| Chased a payer, receipt linked by payer name only (7 unlinked live receipts) | 0 by exact name; fuzzy name hits were different companies | match |
| Chased a disputer 0 | 0 on gold labels; 0 on raw tickets that name the invoice, any category, any status, any time before the send; 0 on explicit escalation labels | match |
| Soft complainer sends 8 | 8 (4 soft dispute + 4 soft payment_claim customers) | match |
| Ledger-only chased 62 payers | 60 (my query ignores the 7 receipts with no invoice id; the harness adds them from the lead's hand label) | mismatch of 2, explained |
| Ledger-only chased 27 disputers | 27 | match |
| 481 reminder events | 481 | match |
| "on 254 invoices" | 244 distinct invoices; 254 includes escalation steps | mismatch, wording |
| Auto share 83.7% (319 of 381) | 319 / 381 reproduces; plain denominator 319 / 481 = 66.3% | match |
| Marcus 2.39 h a week, 7 of 18 weeks over 2.5 h | 2.39 and 7 reproduce from weekly detail; median week 2.13 h | match |
| Start-up week 1 over 5 h | week of 13 Jul = 404 min, the only one | match |

## Findings by question

1. Chased definition. Payer means a bank receipt dated on or before the send day for that invoice. A receipt that lands the day after a send is not a chase, correctly: 14 first sends were paid within 2 days after, which is reminders working, not harm. Disputer means an explicit label naming the invoice before the send. Four sends were followed within 1 to 7 days by a dispute naming that invoice (INV-25757, INV-25764, INV-25822, INV-25834). They are not chases, but the harness never lists them. Soft complaints are counted separately (8) and shown as open.
2. Denominator. 319 / 381 drops 71 payment holds and 29 top-50 reviews. The doc says so, but it also says "holding more lowers the share", which is only true for non-payment holds. Plain share is 66.3% (the harness already prints it as `auto_share_all_steps_pct`; the headline sentence does not).
3. Marcus hours. Minutes are stated in `f_assume` and flagged as assumptions, not timings. Phone calls are 57.5% of his minutes at 20 min each (high case). The start-up week is disclosed and a steady column (2.28 h) is given. But the "start-up week" is the third week (13 Jul), not the first, and the steady cut is a date cut. Excluding 13 Jul, 6 of 17 weeks are still over 2.5 h. August averages 3.03 h a week. The 2.39 average sits near the limit, with a wide spread.
4. Look-ahead. The doc says "as_of set to that morning". The macros use received_date <= day and created_at < day + 1. So the tool sees receipts and tickets that arrive later on the same day. By my count, 21 first-day holds exist only because a receipt arrived that same day, and 5 only because of a ticket created after 09:00 that day. A real 08:00 run would have sent on those, and the strict payer test (<= day) would have counted them as chases. Disclosed leaks (contacts, account manager, ticket category, today's top 50) are real but smaller. The AI mode also reads a build-time label cache.
5. Gallery. Mostly honest, and the open items are really open (SYN guards, snapshot fields, 2 tone misses, top-50 tie). Missing: the same-day look-ahead; 110 of 321 sends went to a customer with a ticket that nobody labelled (72 of those mention billing words); the 4 disputes raised after a send; the 55 over-holds sit under "by design" though they cost Marcus time.
6. Baselines. Ledger-only sends every step with no payment or ticket check. That is a fair picture of "no controls", but not of what Paidly staff actually did, because no send log exists. The fair comparator is lead_v0 (0 payer, 8 disputer, 74.3% auto share). Quote that one first.

## Top 5 weaknesses and the honest answer

1. Same-day visibility inflates the zeros. "It sees receipts and tickets as of the end of that day. 21 steps depend on a same-day receipt and 5 on a same-day ticket. Run at 08:00 it would chase some of them, so the live number needs the receipt feed timed."
2. The disputer zero is graded by labels the evaluation agent wrote, on 240 tickets (the window holds 1,041). "A raw check for invoice IDs in every ticket also gives zero; 211 window tickets of customers with unpaid invoices are unlabelled and unread, so unnamed disputes could slip by. Soft ones show up as the 8."
3. 62 and 27 is a strawman. "It is the no-controls case, not Paidly's real behavior, and we have no send log. The fair baseline is the lead's script: 0 payers, 8 disputers."
4. Hours depend on guessed minutes and a back-loaded week. "Minutes are my estimates, not Marcus's timings. 2.39 h is the average with 7 of 18 weeks over, and August ran 3 h. The call-to-Dana scenarios exist to fix that."
5. The 83.7% base excludes payment holds and top-50 reviews. "On every reminder due it is 66.3%. The excluded steps are handled by a person on purpose, and the plain figure is in the same table."
