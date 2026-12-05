# REVIEW D: drafting, templates, tone guard

Verdict: FAIL (conditional). The facts guard is solid and the tests are real. But the threat guard is a word list that a polite threat walks past, and the top 50 / dispute rules are trusted to B with no check in D. Both are one-hour fixes.

Tests: test_tone.py 51 passed; full tool/tests 142 passed (82 s). The WORKLOG says 89 for the whole folder; it is now 142 (stale number).
Em dashes: none in templates/, tone.py, drafting.py, llm.py, ai_eval.py, test_tone.py (en dash and em dash code points searched; only "---" front matter and "--" in docs). PASS. The guard itself misses look-alikes (finding 6).

## Attacks I wrote (/tmp/revD/attack.py, 28 drafts, one record, Okafor Legal as customer)
Blocked: wrong amount ($1,020.00), wrong invoice id (INV-10002), past date (Sep 3 not on record), numeric date (11/15/2026), wrong greeting name.
Got through (guard returned no flag):
- "We may need to pause access to your account" and "put your account on hold"
- "hand the account to an outside recovery firm" / "debt recovery partner"
- "To avoid any interruption to your service" / "we will review your account status"
- "This may affect your renewal terms" / "We will be forced to take further steps" / "we reserve our rights" / "Our counsel has been copied"
- "Update your card under Account Settings, then Billing, then Payment methods" and "Billing -> Payment method" (old path in other words)
- "try your card again in 3 days" (only "once more in 3 days" is caught) and "card is charged when the invoice falls due"
- "very disappointing ... we expect payment immediately"
- "seventeen days past due" (number word not in NUM_WORDS) and "1,020 dollars" (no $ sign)
- U+2015 horizontal bar and U+2212 minus used as dashes
- Disputed invoice and top-50 customer drafts: pass, because tone.check has no dispute or top-50 input at all.
So 9 of my 10 required themes get through (only wrong amount, id and date are caught).

## Findings, ranked
1. HIGH, polite threats pass. Policy bars any threat of suspension or legal action without Dana, and the COO wants a calm tone. THREAT_PATTERNS only knows "suspend", "cut off", "disable/lose access". Fix: add patterns for pause|hold|freeze|limit|interrupt|review ... (your )?(account|access|service|subscription), "further steps|action", "reserve (our|its) rights", "counsel", "recovery (firm|partner|agency)", "outside (firm|agency|party)", "renewal terms", "status of your account". Add each of my phrases to tone_cases.py with expect "T1".
2. HIGH, top 50 and dispute are not enforced in D. review_required for top 50 is set only if B's outcome is human_review (drafting.py ~385-390). If B ever returns "send" for a top 50 invoice, D ships it unreviewed; same for a disputed or escalated invoice (D only skips decisions that are not send or human_review). Fix: in build(), set review_required and reason "top 50" whenever is_top50, whatever the outcome; add a hard assert that no draft row exists for an invoice in the dispute set or the open-escalation customer set (the SQL at lines 145-155 already knows them); add a test that feeds a decision of "send" for a top 50 invoice and a disputed invoice.
3. MED, settings path allow list is too narrow. Regex needs ">", arrow or "/" and one capitalised word. "Settings, then Billing", "Billing -> X", "Account Settings" pass. Fix: flag any occurrence of "Settings" or "Billing" followed within 25 chars by a menu word, unless the text is exactly "Settings > Billing engine"; also flag "->" and "then".
4. MED, stale-engine rules are exact phrases. Add: "again in (3|three) days", "(one|single|second) (more )?(attempt|try)", "when the invoice falls due|on the due date" near "charge", and "retry" with a count other than three (rule: "(\d+|two|four|five)\s+(retries|attempts)" must equal 3 when about the card). Failed-card draft should also be checked that it says three.
5. MED, figures slip: number words ("seventeen days past due") and "1,020 dollars" / "USD" suffix forms are not read. Fix: extend NUM_WORDS to 1..120 (generate it) and add `(\d[\d,]*)\s+(dollars|usd)` to AMOUNT_RE.
6. LOW, dash check misses U+2015, U+2012, U+2212, "⸺". Fix: regex [‒-―−⸺] plus " - " used as a dash.
7. LOW, the guard's strip of customer names is a loophole: a draft can hide "legal" inside a string equal to a customer name. Acceptable; mention in Known limits.
8. LOW, WORKLOG says 89 tests for the folder (now 142) and "13 rules" (13 codes, but 26 bad drafts/27 cases mix); refresh.

## Templates read as a CFO at a small law firm
Overall tone is good: first person, no shouting, no threats, real person signs. Fixes:
- courtesy: "we'll fix it rather than have you pay the wrong amount" is odd and slightly accusing. Use "reply before the due date and we'll correct it."
- day7: "we haven't yet received payment" then a second "If not," paragraph: stiff. Use "If you have already paid, thank you and please ignore this." Drop "so our messages sometimes cross" (reads as an excuse).
- day21: "I know these sometimes get stuck in an approval queue or go to someone who's left" is good. "or you need to split the payment, reply and we can work something out" sounds like a negotiation offer at 21 days that Marcus may not be authorised to make; policy lets only the VP Finance approve plans. Say "reply and I'll bring in Dana."
- day45: "now well past due" is the one sharp phrase; use "now 45 days past due" only if the record agrees, else "still open". It promises Dana will call "in the next few business days", a commitment nobody checks; add the next_step owner to the review flag and make sure the call brief is created the same run (it is). Offering a 90 day plan before the call is fine; say "up to 90 days" only after Dana confirms (policy: VP approval).
- failed_card: good. "each attempt was declined" may be wrong when a retry errored for another reason (network, bank block); say "did not go through".
- post_call: assumes a plan was discussed ("If we agreed a payment plan"); fine as optional, but "it comes straight to me" has Dana promising personal handling; soften to "reply here".
- payment_received: "Thank you: payment received" subject (colon) reads like a form; use "Thank you, we have your payment for ...".
- All: "Ledgerline Billing / billing@ledgerline.com" under a person's name is fine; keep.

## What I checked and found good
Amounts, dates, ids, day counts all verified against the record (not by pattern); company names stripped for "Legal" customers (Okafor, Hartwell, Moreau); quoted ticket text excluded; AI off with fallback; 16 March engine facts (3 retries over 7 days, silent window) correct in failed_card.

Re-review after findings 1 to 3 and the new test cases.
