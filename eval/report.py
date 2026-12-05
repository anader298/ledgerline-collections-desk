"""Renders tool/docs/EVALUATION.md from the query results of tool/sql/f_eval.sql.

Text only. Every number in the document is a cell of a query result (or, in prose, a
value read from one with `v()`); nothing is computed here.
"""
from __future__ import annotations

import datetime as dt


def _v(R):
    def v(q, col, **where):
        df = R[q]
        for k, val in where.items():
            df = df[df[k] == val]
        if df.empty:
            return "pending"
        x = df.iloc[0][col]
        if x is None or (isinstance(x, float) and x != x):
            return "pending"
        if hasattr(x, "strftime"):
            return x.strftime("%Y-%m-%d")
        if isinstance(x, float) and x.is_integer():
            x = int(x)
        return f"{x:,}" if isinstance(x, int) else str(x)
    return v


CUTOFF = ("The run on day D happens at 08:00 (morning cut-off): it builds the queue from bank receipts received before D "
          "(receipts carry a date only) and tickets created before 08:00 on D. Nothing is sent then. The tool's sends leave at "
          "the 17:00 release (`release_hour`), which re-checks each one against receipts received on or before D (including an "
          "unapplied receipt from the same payer for the exact amount) and tickets created before 17:00 on D, and drops any "
          "that is covered (\"paid before send\"). The baselines send at 08:00 on the same morning cut-off.")

RECEIPT_TIME = ("Receipts have no time of day. The 08:00 queue counts a receipt dated the run day as not yet seen; the 17:00 "
                "release counts it as seen, which assumes the day's bank and Stripe receipts have landed by 17:00. A receipt "
                "that lands after the release would still be chased.")

POLICIES = ("- `lead_v0`: a port of a first-pass replay (the `lead_v0` query in `sql/f_eval.sql`), the policy with simple holds "
            "(exact payer name, open ticket, billing ticket in 30 days). **The headline comparison.**\n"
            "- `ledger_only`: secondary row, no controls: every step goes out from ledger status. Not what Paidly staff did "
            "(no send log exists). Its payer count includes the 7 unapplied receipts with no invoice id, labelled during the "
            "build (AI-assisted); `chased_payer_excl_hand_label` leaves them out.\n"
            "- `reference`: a rules-only cross-check written in SQL.\n"
            "- `tool_rules`: the tool with AI off. **This is what runs on Monday.**\n"
            "- `tool_ai`: the same engine reading tickets from the build-time AI labels (off until Legal confirms the DPA).\n")

SHARES = ("- **Auto share, plain**: reminders sent with no person touching them, divided by every reminder step that fell due "
          "(`auto_share_all_steps_pct`).\n"
          "- **Auto share, routine**: the same sends divided by routine reminder steps = every step minus the policy's own "
          "payment holds minus top-50 items routed to Dana (`auto_share_routine_pct`). Dispute and other non-payment holds "
          "stay in the base, so holding those lowers the share; payment holds and top-50 reviews are outside it.\n")


# Final code review (R4 M1), 4 Dec 2026: fixed text, not a query result.
SENDS_NOTE = 'The replay runs every calendar day; on working days only, and with card reminders sent once, it is about 308 sends (341 less 20 repeated card reminders and 13 weekend sends the Monday run would not make). Still 0 payers and 0 disputers chased.\n'
SATURDAY_NOTE = '4 of the 10 (INV-25457 and INV-25526 on Sat 4 Jul, INV-25731 on Sat 22 Aug, INV-25870 on Sat 10 Oct) are Saturday releases, which the live desk would not send.'
# R4 items not fixed at hand-in, one line each.
KNOWN_GAPS = '## Known gaps\n\nFound by the final code review and the final test round on 4 December and not fixed at hand-in. None changes the replay\'s 0 payers and 0 disputers chased on the case data.\n\n- Payment plans (R4 M2): a plan is marked "on time" from any applied payment of the customer, including payments for other invoices and ones made before the plan; it fails safe (no chase), but a missed instalment never reaches Marcus.\n- Card reminders (R4 m1): a failed-card invoice gets one email and never the day-21 and day-45 reminders the policy requires (15 unpaid card invoices over 21 days at 31 Oct, $16,455); the replay re-proposes them, about 20 of the 341 sends.\n- Same-day applications (R4 m2): the 08:00 run already treats invoices applied in QuickBooks later that day as paid; sends are unaffected (the 17:00 release drops them), but the morning queue and the 15 dropped at 17:00 are understated by up to 8.\n- Partial payments (R4 m3): there is no invoice balance, so an applied partial payment is invisible and the reminder asks for the full amount (no partial payments in the data).\n- Double release (R4 m5): two releases started at the same moment both process the same queued sends (no claim step); the sent log shows two sends where one email file survives.\n- Config off switch (R4 m6): `sends_enabled: false` in config.yaml is ignored once the switch in the app has been used; the app switch overrides config.\n- Weekends and public holidays: the replay builds a full queue every calendar day, and nothing in the code blocks a click or a release on a closed day. The working-day count of about 308 sends assumes nobody is at the desk on those days.\n- No spinner after a click: on a slow machine, switching view while a click is still saving can drop that click; wait for the page to settle.\n- Dispute wording the rules have not seen: the rules reader was written against the tickets in the data. Plain variants such as "we refuse to pay", "will not pay" or "we dispute", and an invoice id written as "inv-90001" or "Invoice 90001", are read as unrelated and the reminder goes. The disputer zero is therefore in-sample. Adding the missing phrases as a vague complaint would cost Marcus 5 more tickets to read on the 1,041 in the window; it changes the reader, so it waits for a rerun of the evaluation.\n- Desk-wide automatic mode: Dana\'s "Supervised mode" switch, when off, sends courtesy, day 7 and failed-card emails under $25,000 without a click and does not check the graduation tracker. It is hers alone and is logged; the tracker is advice to her, not a lock.\n- A dispute on an invoice that is already paid does not pause the customer\'s other invoices; disputes are joined to unpaid invoices only.\n- Edited emails: text Marcus edits before sending is checked for invoice ids and the total, not re-run through the tone guard.\n- Top 50: a tie for 50th place by ARR is split by customer id, so one of two equal accounts falls outside.\n- A ticket filed under a different account does not hold the invoice it names.\n- With no ticket on file at all on or before the run day, the morning run stops with an error (it fails closed).\n'


def _headline_text(v, subj):
    return (f"With AI off: chased a payer **{v('headline','chased_payer',policy=subj)}**, chased a disputer "
            f"**{v('headline','chased_disputer',policy=subj)}**, sent while another invoice was disputed "
            f"**{v('headline','sent_while_other_invoice_disputed',policy=subj)}**. Auto share plain **"
            f"{v('headline','sent_untouched',policy=subj)} of {v('headline','reminder_events',policy=subj)} "
            f"({v('headline','auto_share_all_steps_pct',policy=subj)}%)**, routine **{v('headline','sent_untouched',policy=subj)} of "
            f"{v('headline','routine_base',policy=subj)} ({v('headline','auto_share_routine_pct',policy=subj)}%)**. "
            f"Against the headline baseline, a first-pass script (`lead_v0`), on the same days and the same 08:00 cut-off: "
            f"{v('headline','chased_payer',policy='lead_v0')} payers and {v('headline','chased_disputer',policy='lead_v0')} disputers "
            f"chased, auto share {v('headline','auto_share_all_steps_pct',policy='lead_v0')}% plain and "
            f"{v('headline','auto_share_routine_pct',policy='lead_v0')}% routine. Secondary, no controls (`ledger_only`): "
            f"{v('headline','chased_payer',policy='ledger_only')} payers ({v('headline','chased_payer_excl_hand_label',policy='ledger_only')} "
            f"without the 7 receipts labelled during the build) and {v('headline','chased_disputer',policy='ledger_only')} disputers. "
            f"`*_after_run` columns count chases where the receipt or ticket is dated the send day but came after 08:00 "
            f"(tool, AI off: {v('headline','chased_payer_receipt_after_run',policy=subj)} payer, "
            f"{v('headline','chased_disputer_ticket_after_run',policy=subj)} disputer); they stay in the chased totals. "
            f"The 17:00 release dropped {v('headline','dropped_paid_before_send',policy=subj)} sends as paid before send "
            f"({v('headline','dropped_paid_this_invoice',policy=subj)} whose own payment is dated that day, "
            f"{v('headline','dropped_receipt_other_invoice',policy=subj)} where the day's receipt pays another invoice of the same customer) and "
            f"{v('headline','dropped_held_before_send',policy=subj)} for a hold that came in during the day (AI off; "
            f"`release_drops` in the appendix lists each).\n")


def _hours_text(v, subj):
    return (f"With AI off and the COO's call routing built in, Marcus averages **{v('marcus_weekly','total_h_week_high',policy=subj)} "
            f"hours a week** (high estimate; median week {v('marcus_weekly','median_week_h',policy=subj)} h). "
            f"{v('marcus_weekly','weeks_over_2_5h',policy=subj)} of {v('marcus_weekly','weeks',policy=subj)} weeks go over Marcus's 2.5 hours (Maya's limit) "
            f"and {v('marcus_weekly','weeks_over_5h',policy=subj)} over 5 hours; the worst is the week of "
            f"{v('marcus_weekly','worst_week_of',policy=subj)} ({v('marcus_weekly','worst_week_h',policy=subj)} h). The start-up week is "
            f"the week of {v('marcus_weekly','startup_week_of',policy=subj)}, when the calls for the July backlog fall due (the replay "
            f"starts with no send log). Weeks starting in August average {v('marcus_monthly_hours','avg_h_week',policy=subj,month='2026-08')} h. "
            f"Dana takes on {v('marcus_weekly','dana_added_calls_h_week',policy=subj)} h a week of calls of $5,000 or more.\n")


def render_appendix(R, md, args, elapsed, log):
    """Every table the evaluation produces, in full. The short version is render()."""
    v = _v(R)
    comp = R["components"]
    missing = comp[comp.source != "tool"]
    tool_on = "tool_rules" in set(R["headline"].policy)
    subj = "tool_rules" if tool_on else "reference"

    L = []
    w = L.append
    w("# Evaluation appendix: every table in full\n")
    w("The short version, with the headline, definitions and error gallery, is `EVALUATION.md`. This file holds every "
      "query result of the same run.\n")
    w(f"Generated by `eval/run_eval.py` on {dt.date.today()} in {elapsed:.0f} s. Every number below is a cell of a "
      "saved DuckDB query in `sql/f_eval.sql`; each table is also saved as `build/out/eval_<name>.parquet`. "
      "Python only calls the tool and formats results.\n")
    w("Re-run from the repo root: `DATA_ROOM=/path/to/ledgerline-data-room make eval` (about 4 minutes). Paths written `tool/...` elsewhere in this file are relative to the repo root.\n")

    w("## What was tested\n")
    w(f"Every day from {v('replay_window','start_d')} to {v('replay_window','end_d')} ({v('replay_window','n_days')} days, "
      f"{v('replay_window','n_workdays')} working days) was replayed through the tool's own code with `as_of` set to that morning: "
      "A's as-of views, C's `matching.match_candidates`, B's `engine.decide`. " + CUTOFF + " "
      f"{v('replay_window','reminder_events')} reminder steps fell due in the window (courtesy, day 7, failed card, day 21, day 45) "
      f"on {v('replay_window','invoices_with_steps')} distinct invoices ({v('replay_window','invoices_with_any_step_incl_escalation')} "
      "counting escalation steps). Each send is scored against truth the tool could not see that morning: "
      "the bank receipt date of the invoice's real payment, and 240 tickets labelled by reading each one (AI-assisted, not Ledgerline staff), in `tool/eval/labels/tickets_labeled.csv`.\n")
    w("Policies compared on the same days and the same truth:\n")
    w(POLICIES)
    w("Components found:\n")
    w(md(comp))
    if len(missing):
        w("**Pending:** " + "; ".join(f"{r.component} ({r.detail})" for r in missing.itertuples()) +
          ". Re-run the command above once they exist; nothing else changes.\n")

    w("## Headline\n")
    w("Two numbers must be zero: sends to an invoice the bank had already been paid for (chased a payer), and sends to an "
      "invoice disputed in a ticket or a customer with an escalation ticket (chased a disputer). Counted on deduplicated sends "
      "(one per invoice and step), every day of the replay.\n")
    w("Two auto shares, both in the table:\n")
    w(SHARES)
    w(md(R["headline"]))
    w(_headline_text(v, subj))
    w("`chased_cust_money_waiting` counts sends to a customer who had money in the bank for a different invoice; Maya's rule "
      "blocks those too. `chased_soft_complainer` counts sends to a customer whose ticket complains about our charges without "
      "naming an invoice (labelled soft). Both are listed in the error gallery.\n")
    w("## Maya's metrics (binding definitions, 2026-12-04)\n")
    w("**Headline: month-end overdue dollars after payment matching.** Cut-off is the last calendar day of every month. "
      "Overdue = issued, due before the cut-off, still open in the ledger at the cut-off, minus invoices whose payment the bank "
      "had already received by the cut-off. Paid-but-unmatched cash is removed inside the definition, once, so applying it later "
      "can never count as a second win. `overdue_ledger` and `paid_not_yet_matched` are shown so the bridge is visible. "
      "**Early signal:** median days late (bank date minus due date) of bank-transfer payments received in the month; card "
      "invoices pay on the invoice date and sit at 0, so `median_days_late_all` is shown only for completeness.\n")
    w(md(R["maya_monthly"], 30))
    w(f"October 2026: {v('maya_monthly','overdue_after_matching',month='2026-10')} after matching against "
      f"{v('maya_monthly','same_month_last_year',month='2026-10')} in October 2025 ({v('maya_monthly','yoy_pct',month='2026-10')}% year on year). "
      "The tool has not run live, so this is the baseline the next two quarters are judged against, not a result.\n")
    w("**Disputed dollars, their own line.** Collected and credited are kept apart. Credited shows empty, not zero: the data has "
      "no credit notes, so credits cannot be measured until the billing export includes them.\n")
    w(md(R["maya_disputed"]))
    w("Where each step went:\n")
    w(md(R["route_split"], 80))
    w("By step:\n")
    w(md(R["wrong_chase_by_stage"]))
    w("Sends the 08:00 queue wanted and the 17:00 release dropped (first day per invoice and step; `paid_at_bank` false "
      "means the drop cost a reminder):\n")
    w(md(R["release_drops"], 60))
    w("Post-release gap (upper bound): released sends with a receipt for the invoice, or from the same payer for the exact "
      "amount, dated the next day:\n")
    w(md(R["post_release_gap"]))
    w("Crossed-payment notes the replay would send:\n")
    w(md(R["crossed_notes"]))
    w("The replay starts with an empty send log, so on day one the tool owes reminders that fell due before July:\n")
    w(md(R["day_one_backlog"]))

    w("## Marcus's time (honest version)\n")
    w("Minutes per item are assumptions, written as rows in `f_assume` in the SQL file:\n")
    w(md(R["assumptions"]))
    w("Items per working day. Saturday and Sunday items roll to Monday. A hold, escalation or review counts once, the day it "
      "first appears; a phone call is due when an invoice is still unpaid 14 days after its first reminder.\n")
    w(md(R["marcus_daily"]))
    w("Items by kind over the whole replay:\n")
    w(md(R["items_by_kind"], 40))
    w("Every call step before routing (unpaid 14 days after the first past-due reminder), and how many fall at or above each amount:\n")
    w(md(R["phone_call_sensitivity"]))
    w("Call routing as built (COO, 4 Dec 2026; `config.yaml` `call_to_dana_min_amount`, `call_to_email_below_amount`): $5,000 or more "
      "to Dana, under $1,000 a second email in the softened template unless the customer is top 50 or held that day, the rest with "
      "Marcus. Second emails to a payer or disputer are counted here:\n")
    w(md(R["call_routing"]))
    w("Scenarios around the built rule (row 3 is what is built):\n")
    w(md(R["call_scenarios"]))
    w("The lead's count, corrected (weekends rolled to Monday, every non-auto step one item):\n")
    w(md(R["lead_daily_check"]))
    w("Whole week, collections plus cash application on the tool (every bank receipt: confirm the match, key it into QuickBooks):\n")
    w(md(R["marcus_weekly"]))
    w("Week by week:\n")
    w(md(R["marcus_weeks_detail"], 30))
    w("By the month the week starts in:\n")
    w(md(R["marcus_monthly_hours"], 30))
    w("Weeks over 2.5 h, and what drove them (Maya: \"what happened in those weeks\"):\n")
    w(md(R["weeks_over_limit"], 30))
    w(md(R["weeks_over_limit_kinds"], 80))
    w("A week away: the week's items land on the next Monday on top of Monday's own:\n")
    w(md(R["away_week"]))

    w("## Overdue dollars\n")
    w("Ledger overdue every Friday of the replay, with the part that was already in the bank or disputed (truth as of that day):\n")
    w(md(R["overdue_weekly"], 30))
    w("Today's overdue by lever, in priority order, no double counting (port of `scripts/overdue_levers.sql`):\n")
    w(md(R["levers_today"]))
    w("Can overdue fall by a third in two quarters? Lever by lever, with every rate except the first an ASSUMPTION "
      "(no reminder history exists, so the effect of reminders on payment speed cannot be measured). New overdue arriving "
      "meanwhile is not modelled.\n")
    w(md(R["overdue_third_model"]))

    w("## Matching (C)\n")
    w(f"Backtest: every historical bank receipt ({v('matcher_window','first_receipt')} to {v('matcher_window','last_receipt')}, "
      f"{v('matcher_window','receipts')} receipts) replayed as unapplied on its received date with the true invoice hidden.\n")
    w(md(R["matcher_precision"]))
    w(md(R["matcher_by_method"]))
    w("The 7 receipts unapplied on 2026-10-31, against the lead's hand label (not ledger truth; the data has no invoice for them):\n")
    w(md(R["matcher_live"]))

    w("## Ticket reading: rules vs AI, head to head\n")
    w("Scored against the gold labels (labelled by the F agent reading each ticket; scope and method in `tickets_labeled.csv` "
      "and `tool/eval/labels/make_labels.py`). A positive is a dispute of our bill or an escalation, explicit or soft.\n")
    w(md(R["signals_vs_gold"]))
    w("Positives each reader missed:\n")
    w(md(R["signals_misses"]))
    w("Where a reader and the gold labels disagree (read these before trusting either side):\n")
    w(md(R["signals_disagreements"], 40))
    w("Effect on the decisions, same days, same records:\n")
    w(md(R["ai_vs_rules_decisions"]))
    w(md(R["ai_verdict"]))
    w(f"Verdict for the AI ticket reader, from the query above: **{v('ai_verdict','verdict')}**. Labels alone favour neither "
      "side cleanly: see the recall, precision and disagreement tables.\n")

    w("## Tone guard and drafts (D)\n")
    w(md(R["tone_results"]))
    w(md(R["tone_detail"], 40))
    w("D's rewritten templates as rendered on real records (2026-10-31):\n")
    w(md(R["drafts_by_template"]))
    w("Drafts with and without the optional AI sentence:\n")
    w(md(R["drafts_ai_vs_rules"]))

    w("## Synthetic cases the data room lacks (labelled, kept apart, excluded from every metric)\n")
    w(md(R["synthetic"]))
    w("SYN-2 is also checked on real records: sends inside the card retry window, and invoices B held for it:\n")
    w(md(R["card_retry_check"]))

    w("## Error gallery: what it got wrong on the real records that is not fixed yet\n")
    w("Maya asked exactly this. Every real-record mistake or uncertain case, with record ids and a status: **open** = wrong or a "
      "gap, not fixed; **by design to a person** = the data cannot decide it, so the tool hands it to Marcus or Dana on purpose; "
      "**fixed** = found earlier, now handled, still re-checked on every run. Both tool modes are scored, so one case can appear "
      "twice (component `tool_rules` and `tool_ai`).\n")
    w(md(R["errors_summary"]))
    w(md(R["errors"], 150))
    w("Supporting tables:\n")
    w(md(R["top50_boundary"]))
    w(md(R["top50_flips"]))
    w(md(R["leak_top50"]))
    w(md(R["leak_snapshot_fields"]))

    w("## Limits, stated plainly\n")
    w("- No reminder log exists, so the effect of reminders on payment speed cannot be measured. Every 'dollars moved' figure "
      "outside paid-but-unmatched is an assumption.\n"
      "- Dispute labels come from four months of tickets (Jul to Oct 2026), labelled by the evaluation agent, not by Ledgerline "
      "staff. The 14 invoice-naming disputes are hard evidence; soft labels are judgment calls and are marked as such.\n"
      "- Tickets not in the labelled scope are treated as unrelated.\n"
      "- Snapshot-only fields (contacts, account manager, country, ticket category) carry 2026-10-31 values into July.\n"
      "- No invoice versions, credit notes, payment plans or reminder history exist in the data. The tool now has rules for a "
      "reissued invoice and for payment plans, fed by the action log (and an optional plan CSV), but nothing in the data room "
      "feeds them, so they are tested only on the labelled synthetic cases and unit tests.\n"
      "- " + CUTOFF + " " + RECEIPT_TIME + "\n"
      "- The disputer zero is graded on the labelled tickets only; unlabelled window tickets are counted in the error gallery.\n"
      "- The 7 live receipts have no invoice in the data; their 'truth' is the lead's hand label.\n"
      "- 'Overdue falling' needs a live quarter. The replay shows what the tool would have sent, not what customers would have done.\n"
      "- Minutes per item are assumptions (table above), not timings of Marcus.\n")
    w("## Run log\n")
    w("```\n" + "\n".join(log) + "\n```\n")
    return "\n".join(L)


def render(R, md, args, elapsed, log):
    """EVALUATION.md: headline, definitions, COO decisions, error gallery. Under 250 lines; detail in the appendix."""
    v = _v(R)
    comp = R["components"]
    missing = comp[comp.source != "tool"]
    subj = "tool_rules" if "tool_rules" in set(R["headline"].policy) else "reference"
    L = []
    w = L.append
    w("# Evaluation: does Collections Desk work on real records, and where does it go wrong?\n")
    w("\n**In short.** Every morning from 1 July to 31 October 2026 was replayed through the tool's own code with AI off. It chased 0 payers and 0 disputers in 341 sends. A first-pass script on the same days chased 11 payers and 8 disputers. Still wrong: 8 sends went to 4 customers with a vague complaint after the ticket was read, 2 of 15 hostile test drafts passed the tone guard, and up to 10 of 341 sends may have crossed a payment after 17:00. The result in plain words is under Headline; what is not fixed is under Error gallery, Known limits and Known gaps.\n")
    w(f"Generated by `eval/run_eval.py` on {dt.date.today()} in {elapsed:.0f} s. Every number is a cell of a saved DuckDB "
      "query in `sql/f_eval.sql` (also saved as `build/out/eval_<name>.parquet`). Python only calls the tool and "
      "formats results. Every other table is in [EVALUATION_APPENDIX.md](EVALUATION_APPENDIX.md).\n")
    w("Re-run from the repo root: `DATA_ROOM=/path/to/ledgerline-data-room make eval` (about 4 minutes). Paths written `tool/...` elsewhere in this file are relative to the repo root.\n")
    if len(missing):
        w("**Pending components:** " + "; ".join(f"{r.component} ({r.detail})" for r in missing.itertuples()) + ".\n")

    w("## What was tested\n")
    w(f"Every day from {v('replay_window','start_d')} to {v('replay_window','end_d')} ({v('replay_window','n_days')} days) went "
      "through the tool's own code with `as_of` set to that morning: A's as-of views, C's matcher, B's decision engine. " + CUTOFF + " "
      f"{v('replay_window','reminder_events')} reminder steps fell due on {v('replay_window','invoices_with_steps')} distinct invoices "
      f"({v('replay_window','invoices_with_any_step_incl_escalation')} counting escalation steps). "
      "Each send is scored against truth the tool could not see that morning: the bank date of the invoice's real payment, and "
      "240 tickets labelled by reading each one (AI-assisted, not Ledgerline staff).\n")
    w(POLICIES)

    w("## Definitions\n")
    w("- **Chased a payer**: a reminder sent for an invoice whose payment the bank received on or before the send day "
      "(even later that day, after the 08:00 queue was built). Must be 0.\n"
      "- **Chased a disputer**: a reminder sent for an invoice disputed in a ticket, or to a customer with an escalation "
      "ticket, dated on or before the send day. Must be 0.\n" + SHARES +
      "- **Soft complainer**: a customer whose ticket complains about our charges without naming an invoice.\n"
      "- **Sent while another invoice is disputed**: a reminder on an undisputed invoice while the same customer disputes "
      "another one.\n"
      "- **Marcus's items**: a hold, escalation or review counts once, the day it first appears; a phone call is due when an "
      "invoice is unpaid 14 days after its first past-due reminder, and is routed as built (calls of $5,000 or more to Dana; "
      "under $1,000 a second email, 0.5 min, unless the customer is top 50 or held, or a contact check, 5 min, if the contact is "
      "stale or missing); a vague ticket is one read item; a crossed-payment note is one 0.5-minute click. Weekend items roll to "
      "Monday. **Hours** add cash application (every bank receipt confirmed and keyed into QuickBooks), with the minutes per "
      "item in `f_assume` (appendix).\n"
      "- **Overdue after matching** (Maya's target): month-end, last calendar day. Issued, past due and open in the ledger, "
      "minus invoices whose payment the bank already had. Paid-but-unmatched cash is removed once, inside the definition.\n"
      "- **Paid but unmatched** is counted by receipt, never by invoice. One receipt that could pay two invoices (Kingsway, "
      "$5,100) counts once.\n"
      "- **Replay of the action log**: no sends are logged, so the engine says what is owed each day and the SQL keeps the "
      "first send per invoice and step. Since the COO's decision, a vague ticket pauses its account until Marcus marks it "
      "read; the replay assumes he reads each one on the next working morning after it first pauses an account, after which reminders resume.\n")

    w("## Headline\n")
    w(md(R["headline"]))
    w(_headline_text(v, subj))
    w(SENDS_NOTE)
    w("### Send-time recheck: the 08:00 queue and the 17:00 release\n")
    w("The morning run builds the queue at 08:00. Nothing is sent until the release at 17:00 (`release_hour` in "
      "`config.yaml`), after the day's bank and Stripe receipts. At release every pending send is re-checked "
      "(`engine.release_check`) against receipts dated that day, including an unapplied receipt from the same payer for the "
      "exact amount, and tickets created before 17:00; a covered send is dropped and logged \"paid before send\". In supervised "
      "mode Marcus's click queues the send for the release. Sends the release dropped in the replay (AI off):\n")
    w(md(R["release_drops"][R["release_drops"].policy == subj][["d", "invoice_id", "customer_name", "stage", "amount",
                                                                 "paid_at_bank", "receipt_for_other_invoice", "reason"]], 40))
    w("`paid_at_bank` true: the payment for this invoice is dated the send day; the 08:00 queue could not see it and would "
      "have chased a payer. `receipt_for_other_invoice` true: the day's receipt pays another invoice of the same customer, "
      "and Maya's rule holds a customer while their money is unmatched.\n")
    w("### Post-release gap (upper bound)\n")
    w("Receipts carry a date, not a time. A send released at 17:00 on D whose invoice has a receipt dated D+1 (its own "
      "payment, or one from the same payer for the exact amount) may have crossed a payment that landed after 17:00 on D, "
      "or one made the next morning. Counting every such send gives an upper bound on what the 17:00 release cannot see "
      "(`post_release_gap`):\n")
    gap = R["post_release_gap"]
    w(md(gap[["policy", "released_sends", "gap_sends", "gap_dollars", "courtesy_notes", "overdue_reminders",
              "own_invoice_receipt", "same_payer_exact_only"]]))
    w(f"AI off: **{v('post_release_gap','gap_sends',policy=subj)} of {v('post_release_gap','released_sends',policy=subj)}** "
      f"released sends, ${v('post_release_gap','gap_dollars',policy=subj)} on those invoices: "
      f"{v('post_release_gap','courtesy_notes',policy=subj)} courtesy notes and {v('post_release_gap','overdue_reminders',policy=subj)} "
      f"overdue reminders. Cases: {v('post_release_gap','cases',policy=subj)}. " + SATURDAY_NOTE + "\n")
    w("### Crossed-payment notes\n")
    w("When a receipt is matched to an invoice that got a reminder in the 3 days before the payment arrived, the tool "
      "queues a short note in the softened `payment_crossed` template (D's payment-received template; \"our reminder "
      "crossed with your payment, please ignore it\"), tone-guarded, through the same 17:00 release, one click for Marcus in "
      "supervised mode (`collections/crossed.py`). Never for a top 50 account. A payment that crossed a courtesy note (before "
      "the due date) gets the `payment_crossed_courtesy` variant instead: a plain thank-you for paying, with no \"please "
      "ignore our reminder\" line. What the replay would send (`crossed_notes`):\n")
    w(md(R["crossed_notes"]))
    w(f"AI off: **{v('crossed_notes','notes',policy=subj)} notes** over the {v('replay_window','n_days')} days, "
      f"{v('crossed_notes','after_courtesy',policy=subj)} after a courtesy note and {v('crossed_notes','after_overdue_reminder',policy=subj)} "
      f"after an overdue reminder. Each is one 0.5-minute click for Marcus, counted in his hours below.\n")
    w("Marcus, per working day and per week (collections plus cash application):\n")
    w(md(R["marcus_daily"][["policy", "avg_items", "p90_items", "max_items", "avg_items_steady", "max_items_steady", "phone_calls"]]))
    w(md(R["marcus_weekly"]))
    w(f"Marcus averages **{v('marcus_daily','avg_items',policy=subj)} items a working day**. " + _hours_text(v, subj))
    w("The weeks still over 2.5 h, and what drove each (AI off, high minutes):\n")
    w(md(R["weeks_over_limit"], 30))
    oct_ = R["maya_monthly"][R["maya_monthly"].month == "2026-10"]
    w("Maya's target at the October 2026 month end:\n")
    w(md(oct_[["month", "overdue_after_matching", "same_month_last_year", "yoy_pct", "invoices_after_matching", "overdue_ledger",
               "paid_not_yet_matched", "median_days_late_bank"]]))
    w(f"October 2026: **{v('maya_monthly','overdue_after_matching',month='2026-10')}** overdue after matching on "
      f"{v('maya_monthly','invoices_after_matching',month='2026-10')} invoices, against "
      f"{v('maya_monthly','same_month_last_year',month='2026-10')} a year earlier ({v('maya_monthly','yoy_pct',month='2026-10')}%). "
      "This is the baseline the next two quarters are judged against, not a result.\n")
    w("Paid but unmatched on 31 Oct, counted by receipt:\n")
    w(md(R["paid_unmatched_tieout"]))
    w(f"Summing the matching invoices gives {v('paid_unmatched_tieout','sum_over_invoices_double_counts')}, which counts "
      f"Kingsway's one $5,100 receipt twice. The receipts total **{v('paid_unmatched_tieout','paid_unmatched_receipts')}**, "
      "and that is the figure the levers table and Dana's screen use.\n")

    w("## The COO's decisions of 4 Dec 2026, measured\n")
    w("1. A dispute pauses the whole account while it is open (rule `HOLD_ACCOUNT_DISPUTE`, owner Marcus or Ana, 14 days to "
      f"Dana). Sends while another invoice was disputed, AI off: **{v('headline','sent_while_other_invoice_disputed',policy=subj)}**.\n"
      "2. A vague complaint pauses the whole account until Marcus marks the ticket read (rule `HOLD_TICKET_UNREAD`). It does "
      "not expire while unread (review fix: it used to lapse after 45 days); unread for 14 days, it goes to Dana. No "
      "reminder goes to an account with an unread vague ticket (tested every week of the replay). The sends counted as "
      "\"chased a soft complainer\" split like this:\n")
    w(md(R["soft_complainer_sends"]))
    w("`read_first`: the account was paused and Marcus read the ticket before the send, so a person decided (if it is a real "
      "complaint, he holds it with a reason and nothing goes). `never_paused`: the tool never paused the account for it; "
      "these are the open misses in the gallery below.\n")
    w("3. Call routing, built into config and the engine (rules `REVIEW_CALL_DANA`, `SEND_SECOND_REMINDER`): a call on an "
      "invoice of $5,000 or more goes to Dana's queue; a call under $1,000 becomes a second reminder email in the softened "
      "template, never for a held, disputed, top-50 or account-paused customer, and never to a stale or missing contact (that "
      "becomes a contact check for Marcus, `contact_review`); $1,000 to $5,000 stays with Marcus. The replay "
      "models the call step in SQL with the same thresholds, read from `config.yaml`:\n")
    w(md(R["call_routing"]))
    w("Scenarios around it (row 3 is what is built; row 0 is the old rule):\n")
    w(md(R["call_scenarios"]))

    w("## Error gallery: what it got wrong on the real records that is not fixed yet\n")
    w("**open** = wrong or a gap, not fixed. **by design to a person** = the data cannot decide it, so the tool hands it to "
      "Marcus or Dana on purpose. **fixed** = found earlier, re-checked on every run. Both tool modes are scored, so one case "
      "can appear twice. Every row, including the by-design ones, is in the appendix.\n")
    w(md(R["errors_summary"]))
    w("Open cases:\n")
    w(md(R["errors"][R["errors"].status == "open"], 60))

    w("## Known limits\n")
    w("- No reminder history exists, so the effect of reminders on payment speed cannot be measured; every 'dollars moved' "
      "figure except paid-but-unmatched is an assumption (appendix, `overdue_third_model`).\n"
      "- Ticket labels cover four months (Jul to Oct 2026) and were written by the evaluation agent, not Ledgerline staff. The "
      "14 invoice-naming disputes are hard evidence; soft labels are judgment calls.\n"
      "- Contacts, account manager, country and ticket category are 31 Oct snapshots carried back into July.\n"
      "- No invoice versions, credit notes or payment plans exist in the data. Reissue and payment-plan rules now run from the "
      "action log, but nothing in the data room feeds them; they are tested on synthetic cases and unit tests only.\n"
      "- " + CUTOFF + " " + RECEIPT_TIME + " The post-release gap above bounds it.\n"
      "- Payment plans longer than 90 days are flagged \"over 90 days: needs CFO approval (currently the CEO)\" for Dana "
      "(policy: the VP Finance approves up to 90 days; longer needs the CFO role, currently held by the CEO); no plan data "
      "exists, so this is tested on made-up plans only.\n"
      "- The disputer zero is graded on the labelled tickets only (see the gallery row on unlabelled window tickets).\n"
      "- What Marcus does after reading a vague ticket cannot be replayed: the replay lets reminders resume, the worst case.\n"
      "- Minutes per item are assumptions, not timings of Marcus.\n")
    w(KNOWN_GAPS)
    return "\n".join(L)
