"""Writes tickets_labeled.csv: gold labels for the dispute/escalation tests.

Labelled by the evaluation agent (workstream F) reading each ticket body, not
by Ledgerline staff. Scope read: every ticket of the 47 customers with an
overdue invoice on 2026-10-31, plus every ticket of other customers who had a
reminder event in Jul to Oct 2026 and whose text mentions billing words
(invoice id, pay, charge, refund, cancel, legal, seat, fee, ...). Tickets not
read are absent from the file and treated as unrelated (stated limit).

Labels follow the contract enum: dispute, escalation, payment_claim, unrelated.
strength: explicit (names our invoice or states the action) or soft (a
complaint about our charge without an invoice id or a withholding statement).
Run: .venv/bin/python -I tool/eval/labels/make_labels.py
"""
from pathlib import Path
import duckdb

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "build" / "collections.duckdb"

# ticket_id: (label, strength, invoice_id, note)
GOLD = {
    # 14 disputes naming an unpaid invoice (plan 02 A1)
    "T880648": ("dispute", "explicit", "INV-25718", "cancelled module still billed; 'Remove it'"),
    "T880849": ("dispute", "explicit", "INV-25764", "downgrade ignored; 'wont be paying ... until its fixed'"),
    "T880886": ("dispute", "explicit", "INV-25787", "62 seats vs 38; 'paused payment pending a corrected invoice'"),
    "T881024": ("dispute", "explicit", "INV-25822", "plan already left; 'Void it please'"),
    "T880667": ("dispute", "explicit", "INV-25711", "waived migration fee charged; 'Remove it and resend'"),
    "T880738": ("dispute", "explicit", "INV-25757", "sales tax for old address; 'Payment is on hold'"),
    "T880816": ("dispute", "explicit", "INV-25765", "promised 50% discount missing; 'We'll settle once'"),
    "T881039": ("dispute", "explicit", "INV-25834", "seats for leavers; 'I'll hold off paying'; tagged How-to"),
    "T880582": ("dispute", "explicit", "INV-25662", "late fee after our outage; 'not authorising payment'"),
    "T880757": ("dispute", "explicit", "INV-25712", "24 users vs 17; 'we'll pay, not before'; tagged How-to"),
    "T880739": ("dispute", "explicit", "INV-25730", "implementation fee promised waived"),
    "T880856": ("dispute", "explicit", "INV-25750", "VAT should be reverse charge; 'AP team won't pay'"),
    "T880957": ("dispute", "explicit", "INV-25811", "multi-year discount missing; 'unable to process payment'"),
    "T880432": ("dispute", "explicit", "INV-25539", "cancelled portal still charged"),
    # escalations (sla_policy: legal, regulator, chargeback, cancellation)
    "T880514": ("escalation", "explicit", None, "termination notice (Mercer & Banerjee)"),
    "T880519": ("escalation", "explicit", None, "consumer affairs complaint and card contest"),
    "T880019": ("escalation", "explicit", None, "chargeback opened on both payments"),
    "T880808": ("escalation", "explicit", None, "close account at month end, refund prepayment (cancellation)"),
    "T880410": ("escalation", "explicit", None, "'cancel the account and do not renew'"),
    "T880142": ("escalation", "soft", None, "asks for legal entity to send 'something formal' about overcharging"),
    "T880376": ("escalation", "soft", None, "'Before we dispute anything with the card issuer'"),
    # complaints about our charges without invoice id or withholding
    "T880631": ("dispute", "soft", None, "'Downgraded last week ... Where's my credit?'"),
    "T881021": ("dispute", "soft", None, "duplicate refund approved but not received"),
    "T880995": ("dispute", "soft", None, "charged twice for 14 users, has 9; asks refund breakdown"),
    "T880271": ("dispute", "soft", None, "'refund the second charge'"),
    "T880544": ("dispute", "soft", None, "charged twice this month, refund one"),
    "T880561": ("dispute", "soft", None, "extra seat charged on a swap; reverse it"),
    "T880591": ("dispute", "soft", None, "nonprofit discount missing on prorated upgrade"),
    "T880038": ("dispute", "soft", None, "'refund the duplicate'"),
    "T880110": ("dispute", "soft", None, "charged for seats of invitees who never logged in"),
    "T880226": ("payment_claim", "soft", None, "clicked pay twice; two pending amounts"),
}

SCOPE_SQL = r"""
with c0 as (select distinct customer_id from core.invoice_state('2026-10-31')
            where is_unpaid_ledger and days_past_due > 0),
ev as (select distinct i.customer_id from raw.finance_invoices i,
         (values (-5),(7),(8),(21),(45)) s(o)
       where i.due_date + s.o between date '2026-07-01' and date '2026-10-31'
         and (i.paid_date is null or i.paid_date > i.due_date + s.o))
select t.ticket_id, t.customer_id, t.customer_name, t.created_at, t.status, t.category,
       case when t.customer_id in (select customer_id from c0) then 'all tickets of 47 overdue customers'
            else 'keyword screen of replay customers' end as scope
from raw.support_tickets t
where t.customer_id in (select customer_id from c0)
   or (t.customer_id in (select customer_id from ev)
       and regexp_matches(t.subject||' '||t.body, '(?i)INV-\d{5}|won.?t pay|not pay|on hold|until|reissue|void|chargeback|legal|lawyer|solicitor|regulator|consumer affairs|cancel|terminat|discontinu|refund|charged|billed|overcharg|we paid|already paid|our invoice|your invoice|credit|dispute|seat|price|fee'))
order by t.ticket_id
"""


def main():
    con = duckdb.connect(str(DB), read_only=True)
    df = con.execute(SCOPE_SQL).df()
    missing = set(GOLD) - set(df.ticket_id)
    extra = con.execute("select ticket_id, customer_id, customer_name, created_at, status, category from raw.support_tickets where ticket_id in ?", [list(missing)]).df() if missing else None
    if extra is not None and len(extra):
        extra["scope"] = "read separately"
        df = __import__("pandas").concat([df, extra])
    df["label"] = [GOLD.get(t, ("unrelated",))[0] for t in df.ticket_id]
    df["strength"] = [GOLD.get(t, (None, "-"))[1] for t in df.ticket_id]
    df["invoice_id"] = [GOLD.get(t, (None, None, None))[2] for t in df.ticket_id]
    df["note"] = [GOLD.get(t, (None, None, None, ""))[3] for t in df.ticket_id]
    df["labeller"] = "workstream F agent, read in full"
    out = Path(__file__).with_name("tickets_labeled.csv")
    df.sort_values("ticket_id").to_csv(out, index=False)
    print(out, len(df), df.label.value_counts().to_dict())


if __name__ == "__main__":
    main()
