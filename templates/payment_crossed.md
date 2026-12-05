---
id: payment_crossed
audience: customer
when: a receipt is matched to an invoice that got a reminder in the 3 days before the payment arrived (COO, 2026-12-04). D's payment_received template, softened. Goes through the 17:00 release; one click for Marcus in supervised mode.
sender: the desk owner (config desk_owner and desk_owner_schedule; Priya Nair now)
---
Subject: Thank you, we have your payment for Ledgerline {{invoice_word}} {{invoice_ref}}

Hi {{first_name}},

Thank you, we've received payment for the following {{invoice_word}} for {{company}}:

{{invoice_block}}

Our reminder of {{reminder_date}} crossed with your payment, so please ignore it. Sorry for the extra email. There's nothing more you need to do.

Thanks,
{{sender_name}}
Ledgerline Billing
billing@ledgerline.com
