---
id: payment_crossed_courtesy
audience: customer
when: a receipt is matched to an invoice that got a courtesy note (before the due date) in the 3 days before the payment arrived (COO, 2026-12-04). A plain thank-you for paying; no "please ignore our reminder" line, because a courtesy note asks for nothing to be ignored. Goes through the 17:00 release; one click for Marcus in supervised mode.
sender: the desk owner (config desk_owner and desk_owner_schedule; Priya Nair now)
---
Subject: Thank you, we have your payment for Ledgerline {{invoice_word}} {{invoice_ref}}

Hi {{first_name}},

Thank you for paying, we've received payment for the following {{invoice_word}} for {{company}}:

{{invoice_block}}

There's nothing more you need to do. We appreciate it.

Thanks,
{{sender_name}}
Ledgerline Billing
billing@ledgerline.com
