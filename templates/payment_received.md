---
id: payment_received
audience: customer
when: optional thank-you once a payment is confirmed against an invoice that had a reminder
sender: the desk owner (config desk_owner and desk_owner_schedule; Priya Nair now)
---
Subject: Thank you, we have your payment for Ledgerline {{invoice_word}} {{invoice_ref}}

Hi {{first_name}},

Thank you, we've received payment for the following {{invoice_word}} for {{company}}:

{{invoice_block}}

There's nothing more you need to do. If you'd like a receipt sent to someone else on your team, just reply with their email address.

Thanks,
{{sender_name}}
Ledgerline Billing
billing@ledgerline.com
