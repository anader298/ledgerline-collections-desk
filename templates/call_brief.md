---
id: call_brief
audience: internal
when: a top 50 account is overdue, or an account reaches 45 days (the day 45 email says Dana will call)
to: Dana Ruiz
note: built to be read in 60 seconds before dialling; every line comes from the record
---
Subject: Call brief: {{company}}, {{invoice_ref}}

Hi Dana,

Why: {{why_line}}
Call: {{to_name}}, {{contact_role}}, {{to_email}}. Phone: not in our records; {{account_manager}} (account manager) may have it.{{stale_note}}
Owed:
{{invoice_block}}
History: {{history_line}}
Watch for: {{tickets_line}}

Open with: "Hi {{first_name}}, this is Dana Ruiz, VP Finance at Ledgerline. I'm calling about {{invoice_word}} {{invoice_ref}}. I wanted to check it reached the right person and whether anything on our side is holding it up."

If cash timing is the problem: a payment plan of up to 90 days is yours to approve. If they say the invoice is wrong: stop there and log it as a dispute; Marcus and Ana pick it up. A follow-up email (post_call) is drafted if you want one.
