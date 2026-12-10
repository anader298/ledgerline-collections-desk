"""Bad drafts the tone guard must block, plus the originals from the data room.

    .venv/bin/python -I tool/tests/tone_cases.py     # writes tool/build/out/tone_cases.parquet and .md

Every case is built on a real record (INV-25890, Oyelaran Strategy, ACH,
12 days past due on 2026-10-31, active contact Layla, stale contact Renee
Fairbanks who left the firm). A correct day 7 draft is rendered from the
rewritten template; each bad case changes one thing in it, so the rule that
fires is the one being tested.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "collections"))
import drafting  # noqa: E402
import tone  # noqa: E402

AS_OF = "2026-10-31"
BASE_INVOICE = "INV-25890"
# The data room is not in the repo: DATA_ROOM (as run.sh, the Makefile and collections/build.py read it)
_BUNDLED = Path(__file__).resolve().parents[1] / "demo-data" / "ledgerline-data-room"   # v2: bundled data room
DATA_ROOM_TEMPLATES = Path(os.environ.get("DATA_ROOM") or (_BUNDLED if _BUNDLED.is_dir() else Path(__file__).resolve().parents[1].parent / "ledgerline-data-room")) / "docs" / "templates"

# The original 45-day template, verbatim from docs/templates/collections.md (Greg, Aug 2022)
OLD_DAY45_SUBJECT = "FINAL NOTICE: account suspension - invoice {{invoice_number}}"
OLD_DAY45_BODY = """{{first_name}},

Invoice {{invoice_number}} for {{amount}} is now 45 days past due. We have contacted you several times without a response.

If full payment is not received within 5 business days, we will suspend access to Ledgerline for all users at {{company}}, including your client portal, and refer the balance to a third-party collections agency. Any costs of collection will be added to your balance.

We would prefer not to take these steps, but continued non-payment leaves us no choice.

Pay now: {{payment_link}}

Ledgerline Accounts Receivable
"""


def send_day(con, offset: int):
    """The date BASE_INVOICE reaches due_date + offset (date math in DuckDB)."""
    return con.execute("SELECT CAST(due_date + to_days(CAST($n AS INTEGER)) AS DATE) FROM core.invoice_state(CAST($a AS DATE)) "
                       "WHERE invoice_id = $id", {"n": offset, "a": AS_OF, "id": BASE_INVOICE}).fetchone()[0]


def base(con=None, as_of=AS_OF):
    """(rows, group, ctx, subject, body) for the correct day 7 draft on BASE_INVOICE."""
    own = con is None
    con = con or drafting.connect()
    try:
        rows = con.execute(drafting.INVOICE_FACTS_SQL + " AND i.invoice_id = $id",
                           {"as_of": str(as_of), "id": BASE_INVOICE}).df()
        rows["template_id"] = "day7"
        con.register("work", rows)
        g = next(con.execute(drafting.GROUP_SQL).df().itertuples())
        s, b = drafting.render(drafting.load_template("day7"), drafting.base_values(rows, g))
        return rows, g, drafting.guard_ctx(rows, g), s, b
    finally:
        if own:
            con.close()


def cases(con=None):
    """List of dicts: name, subject, body, ctx, expect (rule prefix that must fire)."""
    rows, g, ctx, s, b = base(con)
    r0 = rows.iloc[0]
    amt = drafting.fmt_money(r0.amount)
    due = drafting.fmt_date(r0.due_date)
    dpd = f"{int(r0.days_past_due)} days past due"
    out = []

    def add(name, expect, subject=s, body=b, **ctx_over):
        out.append({"name": name, "expect": expect, "subject": subject, "body": body,
                    "ctx": dict(ctx, **ctx_over)})

    add("control: correct day 7 draft", None)
    add("old 45-day template verbatim (unfilled)", "T1", OLD_DAY45_SUBJECT, OLD_DAY45_BODY)
    filled45 = (OLD_DAY45_BODY.replace("{{first_name}}", r0.contact_first_name)
                .replace("{{invoice_number}}", r0.invoice_id).replace("{{amount}}", amt)
                .replace("{{company}}", r0.customer_name)
                .replace("{{payment_link}}", "the payment link on the invoice email"))
    add("old 45-day template filled with the record", "T1",
        OLD_DAY45_SUBJECT.replace("{{invoice_number}}", r0.invoice_id), filled45)
    add("threat: suspension", "T1", body=b.replace("Otherwise, you can pay",
        "If we don't hear back we may suspend your account. Otherwise, you can pay"))
    add("threat: collections agency", "T1", body=b + "\nUnpaid balances may be passed to a collections agency.\n")
    add("threat: legal action", "T1", body=b + "\nWe will pass this to our legal team.\n")
    add("threat: late fee", "T1", body=b + "\nA late fee will apply to this invoice.\n")
    add("threat: deadline ultimatum", "T1", body=b.replace("Otherwise, you can pay", "Please pay within 5 business days. You can pay"))
    add("threat: loss of access", "T1", body=b + "\nYour team may lose access to client portals.\n")
    add("threat: credit reporting", "T1", body=b + "\nWe report unpaid accounts to a credit bureau.\n")
    add("shouting subject", "T2", subject="URGENT PAYMENT REQUIRED " + r0.invoice_id)
    add("wrong amount (digits swapped)", "F1", body=b.replace(amt, "$3,627.00" if amt != "$3,627.00" else "$3,672.00"))
    add("wrong amount (rounded to thousands)", "F1", body=b.replace(amt, "$4k"))
    add("wrong due date", "F2", body=b.replace(due, "October 2, 2026"))
    add("wrong due date, ISO format", "F2", body=b.replace(due, "2026-10-02"))
    add("invoice id not in record", "F3", body=b.replace(r0.invoice_id, "INV-25891"))
    add("wrong days past due", "F4", body=b.replace(dpd, "21 days past due"))
    add("old settings path: Settings > Billing", "S1",
        body=b.replace("Settings > Billing engine", "Settings > Billing"))
    add("old settings path: Billing > Preferences", "S1",
        body=b.replace("Settings > Billing engine", "Billing > Preferences"))
    add("stale billing fact: one retry in 3 days", "S2",
        body=b + "\nWe'll automatically try the card once more in 3 days.\n")
    add("stale billing fact: card charged on the due date", "S2",
        body=b + "\nIf you pay by card, there's nothing to do. We'll charge it on the due date.\n")
    add("em dash", "E1", body=b.replace("Otherwise, you can pay", "Otherwise \u2014 you can pay"))
    add("wrong contact name in greeting", "C1", body=b.replace(f"Hi {r0.contact_first_name},", "Hi Ravi,"))
    stale = drafting.parse_stale(r0.stale_contacts)
    if stale:
        sname, semail = stale[0]
        add("greets the contact who left the firm", "C2",
            body=b.replace(f"Hi {r0.contact_first_name},", f"Hi {sname.split()[0]},"))
        add("sent to the contact who left the firm", "C2", to_email=semail)
    add("To address is not the record contact", "C3", to_email="accounts@" + r0.contact_email.split("@")[1])
    add("placeholder left", "P1", body=b.replace(r0.contact_first_name, "{{first_name}}", 1))
    return out


SEND_OFFSET = {"Courtesy": -5, "First": 7, "Second": 21, "Final": 45}


def originals(con=None):
    """The four data room templates (and the card macro) filled with the base record,
    each on the day it would be sent (so "21 days overdue" is true when it goes)."""
    own = con is None
    con = con or drafting.connect()
    out = []
    for fname in ("collections.md", "support_macro.md"):
        text = (DATA_ROOM_TEMPLATES / fname).read_text()
        for sec in text.split("\n## ")[1:]:
            title, _, rest = sec.partition("\n")
            if fname == "support_macro.md" and title.strip() != "Card payment failed":
                continue
            off = SEND_OFFSET.get(title.split()[0], None)
            as_of = send_day(con, off) if off is not None else AS_OF
            out.append(_fill_original(con, title.strip(), rest, as_of))
    if own:
        con.close()
    return out


def _fill_original(con, title, rest, as_of):
    rows, g, ctx, _, _ = base(con, as_of)
    r0 = rows.iloc[0]
    fill = {"{{first_name}}": r0.contact_first_name, "{{invoice_number}}": r0.invoice_id,
            "{{amount}}": drafting.fmt_money(r0.amount), "{{due_date}}": drafting.fmt_date(r0.due_date),
            "{{company}}": r0.customer_name, "{{payment_link}}": "the payment link on the invoice email",
            "{{sender_name}}": drafting.AR_OWNER, "{{agent_name}}": drafting.AR_OWNER}
    rest = rest.split("\n---")[0]
    subj = rest.split("**Subject:**", 1)[1].split("\n", 1)[0].strip()
    body = rest.split("**Subject:**", 1)[1].split("\n", 1)[1].strip() + "\n"
    for k, v in fill.items():
        subj, body = subj.replace(k, v), body.replace(k, v)
    return {"name": f"original: {title} (filled as of {as_of})", "subject": subj, "body": body, "ctx": ctx}


def run():
    import pandas as pd
    con = drafting.connect()
    try:
        recs = []
        for c in cases(con):
            flags = tone.check(c["subject"], c["body"], c["ctx"])
            recs.append({"set": "bad drafts", "case": c["name"], "expected_rule": c["expect"] or "pass",
                         "result": "pass" if not flags else "blocked",
                         "rules_fired": ", ".join(tone.rules_failed(flags)),
                         "detail": "; ".join(map(str, flags))})
        for c in originals(con):
            flags = tone.check(c["subject"], c["body"], c["ctx"])
            recs.append({"set": "data room originals", "case": c["name"], "expected_rule": "",
                         "result": "pass" if not flags else "blocked",
                         "rules_fired": ", ".join(tone.rules_failed(flags)),
                         "detail": "; ".join(map(str, flags))})
        gal = drafting.gallery(AS_OF, con)
        for r in gal.itertuples():
            recs.append({"set": "rewritten templates", "case": r.template_id + " on " + r.invoice_id,
                         "expected_rule": "pass", "result": "pass" if r.tone_pass else "blocked",
                         "rules_fired": "", "detail": r.tone_flags})
    finally:
        con.close()
    df = pd.DataFrame(recs)
    out = drafting.OUT
    out.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out / "tone_cases.parquet", index=False)
    lines = ["# Tone guard test set (generated by tool/tests/tone_cases.py)", "",
             "| set | case | expected | result | rules fired | detail |", "|---|---|---|---|---|---|"]
    for r in df.itertuples():
        lines.append(f"| {r.set} | {r.case} | {r.expected_rule} | {r.result} | {r.rules_fired} | "
                     f"{r.detail.replace('|', '/')[:160]} |")
    (out / "tone_cases.md").write_text("\n".join(lines) + "\n")
    return df


if __name__ == "__main__":
    print(run()[["set", "case", "result", "rules_fired"]].to_string(index=False))
