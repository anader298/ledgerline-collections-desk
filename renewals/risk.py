"""Renewal Desk (Part 2 slice): renewal risk bands and the facts for each brief.

Read-only on tool/build/collections.duckdb (workstream A's data layer). All math
is SQL; Python only passes the as-of date and joins in Part 1's ticket rules.

No look-ahead: for a morning `as_of`, the latest usage month used is the last
COMPLETE month before as_of; renewals are contract terms in force on as_of
whose term_end falls in (as_of, as_of + horizon]; tickets, invoices and NPS are
those dated on or before as_of.

    from renewals import risk
    df = risk.renewals_due("2026-10-31")
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd

TOOL = Path(__file__).resolve().parents[1]
DB = TOOL / "build" / "collections.duckdb"
AS_OF_DEFAULT = dt.date(2026, 10, 31)
sys.path.insert(0, str(TOOL / "collections"))

# Bands from part2/sql/r01_renewal_backtest.sql (use 3 months before term end).
RED_BELOW, AMBER_BELOW = 0.50, 0.70
# part2/sql/r10_false_alarms.sql rule 5 and EVAL_PART2_Q2.md: a red whose seat use fell 10+ points in 3 months
FALL_POINTS = 0.10

RENEWALS_SQL = """
WITH p AS (SELECT CAST(? AS DATE) AS as_of, CAST(? AS INTEGER) AS horizon),
last_month AS (SELECT CAST(date_trunc('month', as_of) - INTERVAL 1 MONTH AS DATE) AS m FROM p),
um AS (SELECT * REPLACE (CAST(month || '-01' AS DATE) AS month) FROM raw.product_usage_monthly),
terms AS (   -- the term in force on as_of that ends inside the horizon
  SELECT k.customer_id, k.term_start, k.term_end, k.plan, k.seats, k.arr
  FROM raw.customers_contracts k, p
  WHERE k.term_start <= p.as_of AND k.term_end > p.as_of
    AND k.term_end <= p.as_of + p.horizon AND k.arr > 0),
cust AS (
  SELECT c.customer_id, c.name, c.account_manager, c.status, c.churn_date
  FROM raw.customers_customers c, p
  WHERE c.signup_date <= p.as_of AND (c.churn_date IS NULL OR c.churn_date > p.as_of)),
u AS (SELECT u.* FROM um u, last_month WHERE u.month = last_month.m),
u3 AS (   -- utilisation three months earlier: the 10-point usage-fall signal (part2/sql/r10_false_alarms.sql)
  SELECT u.customer_id, u.active_users*1.0/nullif(u.seats_licensed,0) util3
  FROM um u, last_month WHERE u.month = CAST(last_month.m - INTERVAL 3 MONTH AS DATE)),
u6 AS (   -- utilisation six months earlier, for the trend
  SELECT u.customer_id, u.active_users*1.0/nullif(u.seats_licensed,0) util6
  FROM um u, last_month WHERE u.month = CAST(last_month.m - INTERVAL 6 MONTH AS DATE)),
nps AS (
  SELECT n.customer_id, min(n.score) nps_min, max(n.responded_on) nps_last
  FROM raw.support_nps_responses n, p
  WHERE n.responded_on <= p.as_of AND n.responded_on > p.as_of - 365 GROUP BY 1),
tk AS (
  SELECT t.customer_id,
    count(*) FILTER (WHERE t.resolved_at IS NULL OR t.resolved_at::DATE > p.as_of) open_tickets,
    count(*) FILTER (WHERE t.created_at::DATE > p.as_of - 90) tickets_90d
  FROM raw.support_tickets t, p WHERE t.created_at::DATE <= p.as_of GROUP BY 1)
SELECT t.customer_id, cu.name customer_name, cu.account_manager, t.plan, t.term_end renewal_date,
  date_diff('day', p.as_of, t.term_end) days_to_renewal, t.arr, t.seats,
  u.seats_licensed, u.active_users, round(u.active_users*1.0/nullif(u.seats_licensed,0), 3) util,
  round(u6.util6, 3) util_6m_ago, round(u3.util3, 3) util_3m_ago,
  -- r10 rule 5: seat use fell 10+ points over 3 months (NULL when the 3-month history is missing: unknown)
  CASE WHEN u.customer_id IS NULL OR u3.customer_id IS NULL THEN NULL
       ELSE u3.util3 - round(u.active_users*1.0/nullif(u.seats_licensed,0), 3) >= {fall} - 1e-9 END fell_10pt, u.logins, u.uses_retainers, u.uses_milestones, u.uses_client_portal,
  u.accounting_integration, nps.nps_min, coalesce(tk.open_tickets,0) open_tickets,
  coalesce(tk.tickets_90d,0) tickets_90d,
  CASE WHEN u.customer_id IS NULL THEN 'unknown'
       WHEN u.active_users*1.0/nullif(u.seats_licensed,0) < {red} THEN 'red'
       WHEN u.active_users*1.0/nullif(u.seats_licensed,0) < {amber} THEN 'amber'
       ELSE 'green' END band,
  coalesce(nps.nps_min <= 6, false) nps_detractor,
  (SELECT m FROM last_month) usage_month, p.as_of
FROM terms t JOIN cust cu USING (customer_id) CROSS JOIN p
LEFT JOIN u USING (customer_id) LEFT JOIN u3 USING (customer_id) LEFT JOIN u6 USING (customer_id)
LEFT JOIN nps USING (customer_id) LEFT JOIN tk USING (customer_id)
""".format(red=RED_BELOW, amber=AMBER_BELOW, fall=FALL_POINTS)

BAND_ORDER = {"red": 0, "unknown": 1, "amber": 2, "green": 3}


def connect(db: str | Path = DB):
    return duckdb.connect(str(db), read_only=True)


def _date(d) -> dt.date:
    return dt.date.fromisoformat(str(d)[:10]) if d is not None else AS_OF_DEFAULT


def renewals_due(as_of=AS_OF_DEFAULT, horizon: int = 90, con=None) -> pd.DataFrame:
    """One row per account renewing in (as_of, as_of + horizon], with its band and brief facts."""
    as_of = _date(as_of)
    own = con is None
    con = con or connect()
    try:
        df = con.execute(RENEWALS_SQL, [as_of, horizon]).df()
    finally:
        if own:
            con.close()
    return df


def collections_context(as_of=AS_OF_DEFAULT, con=None) -> pd.DataFrame:
    """Part 1 facts per customer on as_of: overdue invoices and invoice disputes found by the rules reader.

    Uses Part 1's own as-of views (core_views) and its pure rule reader, so the
    account manager sees what Collections Desk sees. AI is never called here.
    """
    import core_views
    from ticket_signals import rule_signals
    as_of = _date(as_of)
    own = con is None
    con = con or core_views.connect()
    try:
        inv = core_views.invoice_state(as_of, con)
        tix = core_views.tickets(as_of, con)
    finally:
        if own:
            con.close()
    sig = rule_signals(tix)
    sig = sig[sig.signal.isin(["dispute", "escalation"])]
    overdue = inv[inv.is_overdue.astype(bool)]
    unpaid = inv[inv.is_unpaid_ledger.astype(bool)]
    q = duckdb.connect()
    q.register("overdue", overdue[["customer_id", "invoice_id", "amount", "days_past_due"]])
    q.register("unpaid", unpaid[["invoice_id"]])
    q.register("sig", sig[["customer_id", "ticket_id", "invoice_id", "signal", "evidence_quote"]])
    q.register("tix", tix[["ticket_id", "created_at", "status_asof"]])
    # A dispute is live while the invoice it names is still unpaid: Maya's rule is that a solved
    # ticket does not release the hold until Finance confirms the fix. A dispute that names no
    # invoice is live only while its ticket is open. An escalation (legal, chargeback, cancellation)
    # is live while its ticket is open and goes to the Head of Support, not to Collections.
    out = q.execute("""
      WITH s AS (SELECT s.*, t.created_at, t.status_asof,
                   lower(coalesce(t.status_asof,'')) NOT IN ('solved','closed','resolved') AS ticket_open
                 FROM sig s JOIN tix t USING (ticket_id)),
      live AS (SELECT * FROM s WHERE
                 (signal='dispute' AND invoice_id IS NOT NULL AND invoice_id IN (SELECT invoice_id FROM unpaid))
              OR (signal='dispute' AND invoice_id IS NULL AND ticket_open)
              OR (signal='escalation' AND ticket_open)),
      o AS (SELECT customer_id, count(*) overdue_n, sum(amount) overdue_amt, max(days_past_due) oldest_days
            FROM overdue GROUP BY 1),
      d AS (SELECT customer_id,
                   count(DISTINCT coalesce(invoice_id, ticket_id)) FILTER (WHERE signal='dispute') disputes_n,
                   count(*) FILTER (WHERE signal='escalation') escalations_n,
                   arg_max(evidence_quote, created_at) FILTER (WHERE signal='dispute') last_dispute_quote,
                   arg_max(ticket_id, created_at) FILTER (WHERE signal='dispute') last_dispute_ticket,
                   arg_max(invoice_id, created_at) FILTER (WHERE signal='dispute') last_dispute_invoice,
                   arg_max(status_asof, created_at) FILTER (WHERE signal='dispute') last_dispute_ticket_status,
                   arg_max(ticket_id, created_at) FILTER (WHERE signal='escalation') last_escalation_ticket
            FROM live GROUP BY 1)
      SELECT coalesce(o.customer_id, d.customer_id) customer_id,
             coalesce(overdue_n,0) overdue_n, coalesce(overdue_amt,0) overdue_amt, oldest_days,
             coalesce(disputes_n,0) disputes_n, coalesce(escalations_n,0) escalations_n,
             last_dispute_quote, last_dispute_ticket, last_dispute_invoice, last_dispute_ticket_status,
             last_escalation_ticket
      FROM o FULL JOIN d USING (customer_id)""").df()
    q.close()
    return out


def _unused(r) -> list[str]:
    """Modules the account is not using. The usage flags are booleans in the data layer."""
    return [n for n, k in (("retainers", "uses_retainers"), ("milestones", "uses_milestones"),
                           ("client portal", "uses_client_portal")) if r.get(k) is False or r.get(k) == "no"]


def next_step(r) -> str:
    """One suggested step, by rule. A person decides; the desk never contacts the customer."""
    unused = _unused(r)
    if r.get("escalations_n", 0) > 0:
        return ("Open escalation ticket (legal, chargeback or cancellation): talk to the Head of Support "
                "before any renewal contact.")
    if r.get("disputes_n", 0) > 0:
        return ("Billing dispute still unresolved: get the corrected invoice to the customer first "
                "(Collections Desk is holding reminders on this account), then book the renewal call.")
    if r["band"] == "unknown":
        return "No usage data for last month: check the account in the admin panel before the call."
    if r["band"] == "red":
        idle = int(r["seats_licensed"] - r["active_users"])
        step = (f"Adoption call: {int(r['active_users'])} of {int(r['seats_licensed'])} seats active. "
                "Ask who stopped logging in and why.")
        if unused:
            step += f" Offer a session on {unused[0]}."
        step += (f" If the {idle} idle seats are not coming back, a smaller renewal may keep the account; "
                 "that is a pricing call for you and your manager.")
        return step
    if r.get("nps_detractor"):
        return "Follow up on their low NPS score before sending the renewal offer."
    if r["band"] == "green" and r["util"] is not None and r["util"] >= 0.9:
        return "Near seat limit: open an expansion conversation with the renewal."
    if r.get("overdue_n", 0) > 0:
        return "Renew as normal; mention the overdue invoice so it is settled before the new term."
    return "Renew as normal."


def desk(as_of=AS_OF_DEFAULT, horizon: int = 90) -> pd.DataFrame:
    """Renewals due, joined to Part 1 context, ranked red first then by ARR, with one next step each."""
    r = renewals_due(as_of, horizon)
    c = collections_context(as_of)
    df = r.merge(c, on="customer_id", how="left")
    for col in ("overdue_n", "overdue_amt", "disputes_n", "escalations_n"):
        df[col] = df[col].fillna(0)
    df["next_step"] = [next_step(x) for x in df.to_dict("records")]
    df["band_rank"] = df.band.map(BAND_ORDER)
    return df.sort_values(["band_rank", "arr"], ascending=[True, False]).drop(columns="band_rank").reset_index(drop=True)


if __name__ == "__main__":
    d = desk()
    print(d.groupby("band").agg(accounts=("customer_id", "count"), arr=("arr", "sum")))
    print(d.head(10)[["customer_name", "account_manager", "band", "util", "arr", "renewal_date", "overdue_amt", "disputes_n", "next_step"]].to_string())
