"""Crossed-payment note (COO, 2026-12-04): "payment received, thank you; our reminder crossed with your payment,
please ignore it". Courtesy variant (COO follow-up, 2026-12-04): when the payment crossed a courtesy note (sent
before the due date), the note is a plain thank-you for paying, with no "please ignore our reminder" line
(template payment_crossed_courtesy). A reminder counts as a courtesy note when its rule was SEND_COURTESY or it went
out before the invoice's due date; anything later is an overdue reminder and keeps the "crossed with your payment"
wording.

When a receipt is matched to an invoice (applied in the ledger, an auto-band bank match, or Marcus's confirmed
match) and a reminder on that invoice went out in the 3 days before the payment arrived (config
crossed_note_window_days), the tool offers one short note in the softened payment_crossed template (D's
payment_received, softened), checked by the tone guard. Like every customer email it is queued for the 17:00
release: one click for Marcus in supervised mode, queued by auto mode otherwise. At the release it goes out as
action crossed_note_sent, which the engine does not count as a reminder. Once per invoice. Never for a top 50
account (Dana's) and never to a missing contact.

    import crossed
    rows = crossed.candidates(as_of, con, alog, cands)    # one row per invoice owed a note, with its template_id
    subj, body, ok, flags = crossed.draft(row, inv_rows)  # rendered in that variant, tone-guarded

Every predicate and date difference is DuckDB; Python only fills the template.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

TEMPLATE_ID = "payment_crossed"                     # after an overdue reminder: "crossed with your payment"
COURTESY_TEMPLATE_ID = "payment_crossed_courtesy"   # after a courtesy note: a plain thank-you for paying
TEMPLATES = {"courtesy": COURTESY_TEMPLATE_ID, "overdue": TEMPLATE_ID}
NOTE_SENT = "crossed_note_sent"
KEY_PREFIX = "crossed:"
SEND_ACTIONS = ("approved", "edited_and_approved", "sent_on_click", "batch_approved", "auto_sent")
# a note is closed for good once queued, sent or set aside
DONE_ACTIONS = ("queued_for_release", NOTE_SENT, "review_dismissed", "skipped", "done", "dropped_at_release")
COLS = ["invoice_id", "payment_id", "received_date", "reminder_date", "reminder_kind", "template_id", "matched_how",
        "item_key"]

CROSSED_SQL = """
WITH p AS (SELECT CAST($d AS DATE) AS d),
al AS (SELECT * FROM alog WHERE CAST(ts AS DATE) <= (SELECT d FROM p)),
-- reminders that went out (the release logs the approval action with the invoice id); notes themselves excluded
rem AS (SELECT a.invoice_id, CAST(a.ts AS DATE) AS s,
               -- courtesy: the courtesy rule, or any reminder that went out before the due date (pre-due)
               coalesce(split_part(coalesce(a.item_key, ''), ':', 3) = 'SEND_COURTESY'
                        OR CAST(a.ts AS DATE) < CAST(due.due_date AS DATE), FALSE) AS pre_due
        FROM al a LEFT JOIN due USING (invoice_id)
        WHERE list_contains($send_actions, a.action) AND a.invoice_id IS NOT NULL
          AND coalesce(a.item_key, '') NOT LIKE 'crossed:%'),
-- receipts the tool knows belong to an invoice, as an 08:00 run on d sees them (received before d)
matched AS (
  SELECT y.invoice_id, y.payment_id, CAST(y.received_date AS DATE) AS r, 'applied in the ledger' AS how
  FROM pay y, p
  WHERE y.invoice_id IS NOT NULL AND CAST(y.received_date AS DATE) < p.d
    AND y.applied_date IS NOT NULL AND CAST(y.applied_date AS DATE) <= p.d
  UNION ALL
  SELECT c.invoice_id, c.payment_id, CAST(c.received_date AS DATE), 'auto match at the bank'
  FROM cands c, p WHERE c.band = 'auto' AND c.is_top AND c.invoice_id IS NOT NULL AND CAST(c.received_date AS DATE) < p.d
  UNION ALL
  SELECT a.invoice_id, y.payment_id, CAST(y.received_date AS DATE), 'match confirmed by ' || coalesce(a."user", 'Marcus')
  FROM al a JOIN pay y ON y.payment_id = substr(a.item_key, 6)
  WHERE a.action = 'match_confirmed' AND a.item_key LIKE 'rcpt:%' AND a.invoice_id IS NOT NULL),
x AS (SELECT invoice_id, arg_min(payment_id, r) AS payment_id, min(r) AS received_date, arg_min(how, r) AS how
      FROM matched GROUP BY 1),
done AS (SELECT DISTINCT substr(item_key, 9) AS invoice_id FROM al
         WHERE item_key LIKE 'crossed:%' AND list_contains($done_actions, action))
SELECT x.invoice_id, x.payment_id, x.received_date, max(rem.s) AS reminder_date,
       -- the reminder the payment crossed is the latest one in the window
       CASE WHEN arg_max(rem.pre_due, rem.s) THEN 'courtesy' ELSE 'overdue' END AS reminder_kind,
       CASE WHEN arg_max(rem.pre_due, rem.s) THEN $tpl_courtesy ELSE $tpl_overdue END AS template_id,
       x.how AS matched_how, 'crossed:' || x.invoice_id AS item_key
FROM x JOIN rem ON rem.invoice_id = x.invoice_id
                AND rem.s BETWEEN x.received_date - CAST($win AS INTEGER) AND x.received_date, p
WHERE x.received_date >= p.d - CAST($offer AS INTEGER)
  AND (CAST($include_done AS BOOLEAN) OR x.invoice_id NOT IN (SELECT invoice_id FROM done))
GROUP BY x.invoice_id, x.payment_id, x.received_date, x.how
ORDER BY x.invoice_id
"""


def window_days(cfg: dict | None) -> tuple[int, int]:
    cfg = cfg or {}
    return int(cfg.get("crossed_note_window_days", 3)), int(cfg.get("crossed_note_offer_days", 7))


def candidates(as_of, con, alog: pd.DataFrame, cands: pd.DataFrame | None = None, cfg: dict | None = None,
               include_done: bool = False) -> pd.DataFrame:
    """Invoices owed a crossed-payment note on the morning of as_of. include_done=True also returns notes already
    queued (the release uses it to confirm the match still stands)."""
    as_of = dt.date.fromisoformat(str(as_of))
    win, offer = window_days(cfg)
    alog = alog.copy() if alog is not None and len(alog) else pd.DataFrame({"ts": pd.Series(dtype=str)})
    for c in ("invoice_id", "action", "user", "note", "item_key"):
        if c not in alog.columns:
            alog[c] = pd.Series([None] * len(alog), dtype=object)
    for c in ("ts", "invoice_id", "action", "user", "note", "item_key"):
        alog[c] = alog[c].astype(object).where(alog[c].notna(), None)
    if cands is None or not len(cands) or "is_top" not in cands.columns:
        cands = pd.DataFrame({"invoice_id": pd.Series(dtype=str), "payment_id": pd.Series(dtype=str),
                              "band": pd.Series(dtype=str), "is_top": pd.Series(dtype=bool),
                              "received_date": pd.Series(dtype="datetime64[ns]")})
    pay = con.execute("""SELECT payment_id, invoice_id, received_date, applied_date FROM raw.finance_payments
                         WHERE received_date < CAST(? AS DATE)""", [as_of]).df()
    due = con.execute("SELECT invoice_id, due_date FROM raw.finance_invoices").df()
    m = duckdb.connect()
    try:
        m.register("alog", alog[["ts", "invoice_id", "action", "user", "note", "item_key"]])
        m.register("cands", cands[["invoice_id", "payment_id", "band", "is_top", "received_date"]])
        m.register("pay", pay)
        m.register("due", due)
        return m.execute(CROSSED_SQL, dict(d=as_of, send_actions=list(SEND_ACTIONS), done_actions=list(DONE_ACTIONS),
                                           win=win, offer=offer, include_done=include_done,
                                           tpl_courtesy=COURTESY_TEMPLATE_ID, tpl_overdue=TEMPLATE_ID)).df()[COLS]
    finally:
        m.close()


def template_for(row) -> str:
    """payment_crossed_courtesy when the payment crossed a courtesy note (row reminder_kind 'courtesy'), else
    payment_crossed. A row without reminder_kind gets the overdue wording."""
    kind = row.get("reminder_kind") if hasattr(row, "get") else None
    return TEMPLATES.get(kind if isinstance(kind, str) else "overdue", TEMPLATE_ID)


def draft(row, inv_rows: pd.DataFrame) -> tuple[str, str, bool, str]:
    """Render the crossed-payment note for one invoice (inv_rows: its invoice_state row) in the variant that fits
    the reminder it crossed (template_for), and run the tone guard. Returns subject, body, tone_pass, flags."""
    import drafting  # noqa: PLC0415
    import tone  # noqa: PLC0415
    rows = inv_rows.head(1).copy()
    g = SimpleNamespace(total_amount=float(rows.amount.iloc[0]))
    vals = drafting.base_values(rows, g, with_days=False, as_of=row.get("as_of", row.get("received_date")))
    rd = pd.Timestamp(row["reminder_date"])
    vals["reminder_date"] = drafting.fmt_date(rd)
    subj, body = drafting.render(drafting.load_template(template_for(row)), vals)
    ctx = drafting.guard_ctx(rows, g, extra_dates=[rd.date(), pd.Timestamp(row["received_date"]).date()])
    flags = tone.check(subj, body, ctx)
    return subj, body, not flags, "; ".join(map(str, flags))
