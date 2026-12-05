---
id: failed_card
audience: customer
when: card invoice, after the third automatic retry has failed (the billing engine retries 3 times over 7 days and emails the client each time; this tool stays silent inside that window)
sender: the desk owner (config desk_owner and desk_owner_schedule; Priya Nair now)
---
Subject: Your card payment for Ledgerline {{invoice_word}} {{invoice_ref}} didn't go through

Hi {{first_name}},

We tried to charge the card on file for {{company}} three times between {{retry_start}} and {{retry_end}}, and the payment did not go through, so the {{invoice_word}} below {{is_are}} still open:

{{invoice_block}}

You should have had an email from our billing system after each attempt. This is usually an expired card, a changed billing address, or the bank blocking the charge.

The quickest fix is to pay with the payment link on the invoice email using a card that works. If you'd rather pay by bank transfer this time, the remittance details are on the invoice and in Ledgerline under Settings > Billing engine.

If you think the charge itself is wrong, reply here and I'll look into it.

Thanks,
{{sender_name}}
Ledgerline Billing
billing@ledgerline.com
