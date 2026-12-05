# Collections Desk

## Which process

Collections and payment reminders (FIN-1), with the payment matching it depends on (FIN-2). Overdue after matching was $559,997 at October end, up 15.8% on a year; the team estimates 23 hours a week on both. Priya Nair runs the desk from 7 December; from March, while she is on leave, Marcus Bell runs it in the 30 minutes a day he has. Paidly, a collections tool that ran for six weeks in 2025, was switched off. Replayed on July to October, sending on ledger status alone would have chased 62 payers and 27 disputers.

## What the tool does

At 08:00 it reads bank, ledger and ticket exports, then:

1. Matches receipts to invoices. Anyone who paid is held; a tie goes to Marcus.
2. Pauses an account while a dispute is open, until Finance confirms the fix. 14 overdue invoices are disputed, 10 on tickets marked solved by 31 October; those go to whoever runs the queue, on a 14-day clock.
3. Drafts reminders on the policy's schedule, with no threats.
4. Shows each person their part: Marcus a short list with reasons, Dana Ruiz top-50 calls and old holds, account managers one yes/no per dispute.

A click queues a send. At 17:00 it is rechecked against the day's receipts and tickets, then written to an outbox that a person sends by hand. It never sends email or writes to QuickBooks. It has an off switch and a sent log.

## What is AI, what stays with a person, and why

Rules decide every send, hold and match.

AI is off in every number here. The ticket reader is built and waits on Legal's confirmation that the provider's data agreement covers ticket and financial data with no training (Maya's condition), then Dana's switch, then a shadow quarter in which it changes nothing. Once live, it may only add a hold. Side by side, it would have added 10 holds on 6 invoices: 1 real complaint the rules missed and 9 false alarms.

People keep top-50 accounts, disputes, ambiguous matches, calls, plans and write-offs: a wrong guess there costs a customer. Every send waits for a click until its template earns 4 clean weeks and 30 clean sends, with Dana's sign-off; over $25,000 always waits.

## Evidence: every morning, 1 July to 31 October 2026, AI off

- In 341 sends it chased 0 customers who had paid and 0 who were disputing (about 308 sends on working days only, still 0 and 0). Disputes are graded on 240 of 1,041 tickets, each read and labelled by an AI agent, not Ledgerline staff; the rules were written against the same tickets, so that zero is in-sample.
- The 17:00 recheck dropped 15 sends to customers whose payment arrived that day; without it, 11 would have been chased for an invoice just paid.
- In automatic mode 82.3% of routine reminders (317 of 385) would go untouched; Monday starts supervised.
- Marcus averages 2.09 items a day, an estimated 1.62 hours a week (assumed minutes per item); 2 of 18 weeks went over 2.5 hours.
- Where it is wrong: 8 of the 341 sends went to 4 customers with a vague complaint, after the replay assumes Marcus read the ticket. 2 of 15 hostile test drafts passed the tone guard. Up to 10 sends may have crossed a payment after 17:00. Plan and reissue rules are tested on made-up cases only.

Also built and replayed, not the claim: a Lead Desk (SAL-1) and a Renewals pilot; see the README.

## With more time

- Measure what reminders do to payment (no reminder log exists).
- Add the company's sign-in in place of the demo user picker.
- Send the outbox through the mail API instead of by hand.
