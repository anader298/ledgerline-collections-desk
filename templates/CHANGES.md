# Template changes (workstream D)

Originals: `docs/templates/collections.md` and the "Card payment failed" macro in `docs/templates/support_macro.md` (data room, unchanged). The rewrites live in this folder. Every rewrite passes the tone guard (`collections/tone.py`) when rendered on a real record; see `build/out/drafts_preview.md` and `build/out/tone_cases.md`.

Shared changes in every customer template:
- One message per customer per stage, listing every invoice at that stage with its amount, due date and days past due (all from `core.invoice_state`), plus a total when there are several.
- Settings path is `Settings > Billing engine` (moved on 16 March 2026; the old courtesy note and card macro said `Settings > Billing`). It is named only for remittance details. Paying is via "the payment link on the invoice email"; the data room has no link to fill, so no URL is invented.
- Signed by a person, not "Accounts Receivable": the desk owner from config (`desk_owner`, `desk_owner_schedule`; `drafting.signer`). Priya Nair from day one, Marcus Bell from March, Priya again after her leave (Maya, 2026-12-04). The `sender:` line in each template points there; no template names the signer.
- No em dashes. No placeholder survives rendering.

| Template | Original | What changed and why |
|---|---|---|
| courtesy | Marisol, Jan 2024 | Said cards are charged "on the due date"; policy is the invoice date, so card invoices never get a courtesy note now (they are paid or failed by then). Settings path fixed. Voice kept. |
| day7 | 2021 AR tool boilerplate ("Our records indicate", "kindly remit") | Rewritten in the day 21 voice. Adds the line that bank transfers take three to five working days to show (policy), so a payer whose money crossed the reminder is not insulted. |
| day21 | Marisol, Sept 2024 | The model voice; kept almost word for word. Subject no longer says "21 days overdue" (the real count is in the body and must match the record). Payment link placeholder replaced with the invoice email link. |
| day45 | Greg, Aug 2022: "FINAL NOTICE: account suspension", 5-day ultimatum, suspension, collections agency, costs of collection, "no choice" | All threats removed: policy bars suspension or legal threats without the VP Finance's sign-off, and Maya says no one has ever been suspended. The consequence is now a person: Dana Ruiz (VP Finance) will call and can discuss options including a payment plan (she alone approves plans, up to 90 days). |
| failed_card | Support macro, Aug 2024: "try the card once more in 3 days", `Settings > Billing` | Sent only after the third automatic retry fails (the engine retries 3 times over 7 days and emails each time; this tool is silent in that window). States the three attempts and the retry dates from the record. |
| payment_received | new | Optional thank-you once a payment is applied. |
| am_notice | new, internal | Policy: tell the account manager before finance contacts their account. One line per queued message. |
| call_brief | new, internal | For Dana before a top 50 call (or the day 45 call). Readable in 60 seconds (161 words today): why, who to call, what is owed, payment history, tickets to watch, an opening line, the plan she can approve. No phone number exists in the data, so it says so. |
| post_call | new, customer | Optional follow-up Dana can send after the call. |
| dispute_notice | new, internal | To Marcus, Ana Duarte copied (Maya). Names the invoice, quotes the complaint, and gives the customer's own subject line and request as "what needs correcting". States that a solved ticket does not release the hold. |

Original day 7 still passes the guard: it is stiff, not wrong. The guard checks threats and facts, not warmth; warmth is the rewrite's job.

## Review D changes (2026-12-04)

- courtesy: "we'll fix it rather than have you pay the wrong amount" became "we'll correct it".
- day7: "If not," paragraph opener and "so our messages sometimes cross" removed.
- day21: no offer to split the payment (only the VP Finance approves plans); it now offers to bring in Dana Ruiz to talk through options.
- day45: "now well past due" became "still open"; no "up to 90 days" before Dana confirms; every day 45 draft goes to a person to confirm the call is booked.
- failed_card: "each attempt was declined" became "the payment did not go through" (a retry can fail for other reasons).
- post_call: "it comes straight to me" became "just reply here".
- payment_received: subject is now "Thank you, we have your payment for ...".

## Second reminder (COO, 2026-12-04)

- second_reminder: new, customer. Goes instead of a phone call on an invoice under $1,000 that is still unpaid 14 days after a reminder, never to a held, disputed, top-50 or paused account (engine rule SEND_SECOND_REMINDER, once per invoice). It is the softened day 21 voice from review D: no deadline, no consequence, no plan offer, the three-to-five-day transfer note, and a reply-to-fix line.

## Courtesy thank-you (COO, 2026-12-04)

- payment_crossed_courtesy: new, customer. When the payment crossed a courtesy note (sent before the due date), the crossed-payment note is a plain thank-you for paying. No "please ignore our reminder" line: a courtesy note asks for nothing, so there is nothing to ignore. After an overdue reminder (day 7, 21, 45, failed card, second reminder) the note stays `payment_crossed`, with "our reminder crossed with your payment, so please ignore it". Both variants pass the tone guard on real records (`tests/test_coo_followups.py`).

## Signer from config (Maya, 2026-12-04)

- Every customer template signs `{{sender_name}}`, now the desk owner on the send day (config `desk_owner: Priya Nair`, dated `desk_owner_schedule`: Marcus Bell from 1 March 2027; Priya's return date to be added). Internal notices to the AR owner (dispute_notice) still go to Marcus Bell, and the evaluation's tone cases keep their own names.
