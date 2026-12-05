---
id: am_notice
audience: internal
when: before finance contacts an account (policy: tell the account manager first)
to: the account manager
sender: the desk owner (config desk_owner and desk_owner_schedule; Priya Nair now)
---
Subject: FYI: payment reminder to {{company}} queued

Hi {{am_first_name}},

Policy says finance tells you before contacting one of your accounts, so here it is. Collections Desk has queued the {{stage_label}} to {{to_name}} ({{to_email}}) at {{company}} for:

{{invoice_block}}

If you know a reason not to send it (a complaint, a conversation in progress, a change you agreed), reply to me today and I'll hold it.

Thanks,
{{sender_name}}
