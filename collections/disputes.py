"""Disputes to fix: the handoff from Support to Finance (Maya, 4 Dec 2026, MAYA_LOG 08:47 to 08:51; part3/sql d01 to d09).

The rule, rules only (no AI):
  * A billing ticket is a ticket that names one of the customer's unpaid invoices (INV-nnnnn in its subject or body).
    The Zendesk category is not used: 3 of the 11 solved disputes in the analysis are filed as How-to or have none.
  * When every ticket naming the invoice is solved and the invoice is unchanged (no credit note or fix logged, no
    reissue logged as "replaced by", no payment applied or matched, still unpaid in the ledger), the invoice goes onto
    "Disputes to fix" for the desk owner on the next working morning after the first solve (Priya Nair; Marcus Bell from
    1 Mar 2027: config desk_owner_schedule, read by desk_calendar.owner_on).
  * It runs on a clock of config dispute_clock_days (14). Day 1 is the handoff morning. Past day 14 it goes to Dana Ruiz
    as well (a builder proposal for Dana: Maya named the 14-day clock, not an escalation).
  * Start-up batch (REVIEW_K M3; Maya 08:51: "the start-up backlog is simply her job done the new way, and Dana's time
    should stay on the top-50 calls"). From go-live (config dispute_go_live, Mon 7 Dec 2026) every item that was already
    waiting on the go-live morning is backlog: owned by the desk owner on go-live (Priya Nair, config
    dispute_backlog_owner overrides), its clock starts on go-live day (day 1), not on the old ticket date, and it does
    not go to Dana for being past day 14 (only top 50 does). Disputes handed over after go-live run on the normal clock.
    Before go-live (the 31 Oct replay) nothing changes.
  * A top-50 account goes to Dana as well from day one.
  * Who may mark one fixed (REVIEW_K M2, check_fix, called server-side by queue_data.fix_dispute): the desk owner that
    day (Priya; Marcus from March), the item's own owner (the backlog stays Priya's) and Dana. An off-list promise
    needs Maya (people.coo) or the Head of Sales (people.head_of_sales) recorded as the approver, whatever the fix
    (Maya 08:48: "the Head of Sales and I will decide that").
  * A ticket that points to a promise outside the price list is flagged "off-list promise" for the COO (Maya) and the
    Head of Sales (Renata Kowalczyk), whether or not the ticket is solved. Off the list means a discount above
    config dispute_max_list_discount_pct (10: "Account executives may discount up to 10% on a first-year contract")
    or any multi-year discount ("Multi-year discounts are not offered"), both from docs/pricing_and_packaging.md.
  * Likely cause (part3/sql/d09), by keywords on the ticket text, first match wins: customer detail (tax, VAT,
    address), promise (waived, discount, offered, agreed, told us, sales rep, account manager), product change
    (cancelled, downgrade, seats, users, merge, monthly, module, deactivated, left).

A ticket solved twice (the same ticket in the export twice, or a second ticket on the same invoice) gives one item:
the clock runs from the first solve, every ticket id is listed, and a second ticket still open sends the invoice back
to Support (off the queue) until it is solved too; the clock is not restarted.

The morning run sees tickets created and solved before config morning_cutoff_hour (08:00) on as_of, like the rest of
the desk. tickets_through=None reads the whole export instead (what part3/sql/d01 and d06 read).

Every count, sum, date difference and flag is DuckDB; Python only passes frames and config values in.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import desk_calendar  # noqa: E402

FIX_ACTION = "dispute_fixed"
FIX_KINDS = ("credit note issued", "reissued", "invoice stands, customer told")
KEY = "dispute:"
CAUSES = ("product change", "promise", "customer detail")

CAUSE_SQL = r"""CASE
  WHEN regexp_matches(x, '\b(vat|sales tax|tax|reverse charge|billing address|address)\b') THEN 'customer detail'
  WHEN regexp_matches(x, 'waiv|discount|promis|offered|as agreed|agreed at|told us|sales rep|account manager')
    THEN 'promise'
  WHEN regexp_matches(x, 'cancel|downgrad|\bseats?\b|\busers\b|merge|monthly|module|switched off|deactivat|\bleft\b')
    THEN 'product change'
  ELSE 'unclear: read the ticket' END"""

QUEUE_SQL = r"""
WITH p AS (SELECT CAST($d AS DATE) AS d, CAST($cutoff AS TIMESTAMP) AS cutoff),
i AS (SELECT * FROM inv WHERE is_unpaid_ledger),
t AS (SELECT t.*, list_distinct(regexp_extract_all(coalesce(t.subject, '') || ' ' || coalesce(t.body, ''), 'INV-\d{{5}}'))
                    AS named
      FROM tix t, p WHERE CAST(t.created_at AS TIMESTAMP) < p.cutoff),
-- one row per (invoice, ticket): a ticket in the export twice counts once, solved at its first solve before the cut-off
n AS (SELECT i.invoice_id, t.ticket_id, min(CAST(t.created_at AS TIMESTAMP)) AS created_at,
             min(CAST(t.resolved_at AS TIMESTAMP)) FILTER (WHERE CAST(t.resolved_at AS TIMESTAMP) < p.cutoff) AS solved_at,
             any_value(t.subject) AS subject, any_value(t.body) AS body, any_value(t.assignee) AS assignee,
             any_value(t.category) AS category
      FROM i JOIN t ON t.customer_id = i.customer_id AND list_contains(t.named, i.invoice_id), p
      GROUP BY 1, 2),
d AS (SELECT invoice_id, count(*) AS n_tickets,
             string_agg(ticket_id, ', ' ORDER BY created_at) AS ticket_ids,
             count(*) FILTER (WHERE solved_at IS NULL) AS n_open,
             min(solved_at) AS first_solved_at,
             arg_min(ticket_id, solved_at) FILTER (WHERE solved_at IS NOT NULL) AS solved_ticket,
             arg_min(assignee, solved_at) FILTER (WHERE solved_at IS NOT NULL) AS solved_by,
             arg_min(subject, created_at) AS subject, CAST(min(created_at) AS DATE) AS ticket_on,
             lower(string_agg(coalesce(subject, '') || ' ' || coalesce(body, ''), ' ' ORDER BY created_at)) AS x
      FROM n GROUP BY 1),
-- what changed the invoice since: a fix logged on the queue (credit note, reissue, invoice stands), a reissue logged
-- as "replaced by", a payment applied in the ledger or matched by Marcus
al AS (SELECT * FROM alog, p WHERE CAST(CAST(ts AS TIMESTAMP) AS DATE) <= p.d),
fx AS (SELECT invoice_id, arg_max(note, ts) AS how, max(CAST(CAST(ts AS TIMESTAMP) AS DATE)) AS on_d
       FROM al WHERE action = $fix AND item_key LIKE $key || '%' GROUP BY 1),
rp AS (SELECT invoice_id, arg_max(note, ts) AS how, max(CAST(CAST(ts AS TIMESTAMP) AS DATE)) AS on_d
       FROM al WHERE action = 'invoice_replaced' GROUP BY 1),
pd_ AS (SELECT y.invoice_id, min(CAST(y.applied_date AS DATE)) AS on_d FROM pay y, p
        WHERE y.invoice_id IS NOT NULL AND y.applied_date IS NOT NULL AND CAST(y.applied_date AS DATE) <= p.d GROUP BY 1
        UNION ALL
        SELECT invoice_id, min(CAST(CAST(ts AS TIMESTAMP) AS DATE)) FROM al
        WHERE action = 'match_confirmed' AND invoice_id IS NOT NULL GROUP BY 1),
ch AS (SELECT invoice_id, string_agg(how, '; ') AS changed_by FROM (
         SELECT invoice_id, 'fixed: ' || how AS how FROM fx
         UNION ALL SELECT invoice_id, 'reissued: ' || how FROM rp
         UNION ALL SELECT invoice_id, 'payment on ' || strftime(min(on_d), '%d %b') FROM pd_ GROUP BY 1) GROUP BY 1),
-- working days for the handoff: Monday to Friday, not a desk holiday
cal AS (SELECT CAST(g AS DATE) AS w FROM generate_series(DATE '2026-01-01', DATE '2028-12-31', INTERVAL 1 DAY) s(g)
        WHERE isodow(g) <= 5 AND CAST(g AS DATE) NOT IN (SELECT CAST(h AS DATE) FROM hol)),
base0 AS (
  SELECT i.invoice_id, i.customer_id, i.customer_name, i.amount, i.is_top50, i.is_overdue, i.days_past_due,
         i.account_manager, d.n_tickets, d.ticket_ids, d.n_open, d.solved_ticket, d.solved_by, d.subject,
         d.ticket_on, CAST(d.first_solved_at AS DATE) AS solved_on, ch.changed_by, d.x,
         (SELECT min(w) FROM cal WHERE w > CAST(d.first_solved_at AS DATE)) AS first_handoff_on
  FROM d JOIN i USING (invoice_id) LEFT JOIN ch USING (invoice_id)),
-- the start-up batch: from go-live, an item already waiting on the go-live morning starts its clock on go-live day
base AS (
  SELECT b.*, coalesce(p.d >= CAST($go_live AS DATE) AND b.first_handoff_on <= CAST($go_live AS DATE), FALSE) AS backlog,
         CASE WHEN p.d >= CAST($go_live AS DATE) AND b.first_handoff_on <= CAST($go_live AS DATE)
              THEN CAST($go_live AS DATE) ELSE b.first_handoff_on END AS handoff_on
  FROM base0 b, p),
f AS (
  SELECT b.*, {cause} AS cause,
         list_max(list_transform(regexp_extract_all(b.x, '(\d{{1,3}})\s*%\s*(?:off|discount|multi-year|reduction)', 1),
                                 lambda v: CAST(v AS INTEGER))) AS pct_named,
         regexp_matches(b.x, 'multi-year discount|multi year discount') AS multi_year
  FROM base b)
SELECT f.invoice_id, f.customer_id, f.customer_name, f.amount, f.is_top50, f.is_overdue, f.days_past_due,
       f.account_manager, f.n_tickets, f.ticket_ids, f.solved_ticket, f.solved_by, f.ticket_on, f.solved_on, f.subject,
       f.handoff_on, f.first_handoff_on, f.backlog, f.cause, f.changed_by,
       CASE WHEN f.changed_by IS NOT NULL THEN 'fixed'
            WHEN f.n_open > 0 THEN 'with Support'
            WHEN f.handoff_on > p.d THEN 'arrives ' || strftime(f.handoff_on, '%a %d %b')
            ELSE 'to fix' END AS state,
       f.changed_by IS NULL AND f.n_open = 0 AS solved_unchanged,
       CASE WHEN f.changed_by IS NULL AND f.n_open = 0 AND f.handoff_on <= p.d
            THEN CAST(p.d - f.handoff_on AS INTEGER) + 1 END AS clock_day,
       CAST($clock AS INTEGER) AS clock_days,
       CASE WHEN f.backlog THEN CAST($backlog_owner AS VARCHAR) ELSE CAST($owner AS VARCHAR) END AS owner,
       f.is_top50 AS dana_from_day_one,
       coalesce(CAST(p.d - f.handoff_on AS INTEGER) + 1 > CAST($clock AS INTEGER), FALSE)
         AND f.changed_by IS NULL AND f.n_open = 0 AS over_clock,
       coalesce(CAST(p.d - f.handoff_on AS INTEGER) + 1 > CAST($clock AS INTEGER), FALSE)
         AND f.changed_by IS NULL AND f.n_open = 0 AND NOT f.backlog AS past_clock,
       f.cause = 'promise' AND (coalesce(f.pct_named, 0) > CAST($max_pct AS INTEGER) OR f.multi_year) AS off_list,
       CASE WHEN f.cause <> 'promise' THEN NULL
            WHEN f.multi_year THEN 'a multi-year discount: "Multi-year discounts are not offered"'
            WHEN coalesce(f.pct_named, 0) > CAST($max_pct AS INTEGER)
              THEN 'a ' || f.pct_named || '% discount: account executives may discount up to ' || $max_pct
                   || '% on a first-year contract' END AS off_list_why
FROM f, p
ORDER BY (f.changed_by IS NULL AND f.n_open = 0) DESC, f.amount DESC
"""

SUMMARY_SQL = """
SELECT count(*) AS n_disputed, coalesce(sum(amount), 0) AS disputed_amount,
       count(*) FILTER (WHERE is_overdue) AS n_overdue, coalesce(sum(amount) FILTER (WHERE is_overdue), 0) AS overdue_amount,
       count(*) FILTER (WHERE solved_unchanged) AS n_solved_unchanged,
       coalesce(sum(amount) FILTER (WHERE solved_unchanged), 0) AS solved_unchanged_amount,
       count(*) FILTER (WHERE state = 'to fix') AS n_to_fix, coalesce(sum(amount) FILTER (WHERE state = 'to fix'), 0) AS to_fix_amount,
       count(*) FILTER (WHERE state = 'with Support') AS n_with_support,
       count(*) FILTER (WHERE state = 'fixed') AS n_fixed,
       count(*) FILTER (WHERE state LIKE 'arrives%') AS n_arriving,
       count(*) FILTER (WHERE state = 'to fix' AND backlog) AS n_backlog,
       count(*) FILTER (WHERE state = 'to fix' AND (dana_from_day_one OR past_clock)) AS n_to_dana,
       count(*) FILTER (WHERE state = 'to fix' AND past_clock) AS n_past_clock,
       count(*) FILTER (WHERE state = 'to fix' AND dana_from_day_one) AS n_top50,
       coalesce(sum(amount) FILTER (WHERE is_top50), 0) AS top50_amount,
       count(*) FILTER (WHERE off_list) AS n_off_list,
       median(date_diff('day', ticket_on, CAST($d AS DATE))) FILTER (WHERE solved_unchanged) AS median_days_since_ticket,
       median(date_diff('day', ticket_on, solved_on)) FILTER (WHERE solved_unchanged) AS median_days_to_solve
FROM q
"""


def _cfg_values(cfg: dict | None) -> dict:
    cfg = cfg or {}
    return {"clock": int(cfg.get("dispute_clock_days", 14)),
            "max_pct": int(cfg.get("dispute_max_list_discount_pct", 10)),
            "cutoff_hour": int(cfg.get("morning_cutoff_hour", 8)),
            "go_live": go_live(cfg)}


GO_LIVE = "2026-12-07"   # collections goes live Monday 7 December 2026 (MAYA_LOG 11:14, leads/README.md)


def go_live(cfg: dict | None) -> dt.date:
    return dt.date.fromisoformat(str((cfg or {}).get("dispute_go_live") or GO_LIVE)[:10])


def backlog_owner(cfg: dict | None) -> str:
    """Who owns the start-up batch: config dispute_backlog_owner, else the desk owner on go-live (Priya Nair)."""
    return str((cfg or {}).get("dispute_backlog_owner") or desk_calendar.owner_on(go_live(cfg), cfg)).strip()


def people(cfg: dict | None) -> dict:
    p = (cfg or {}).get("people") or {}
    return {"vp_finance": p.get("vp_finance", "Dana Ruiz"), "coo": p.get("coo", "Maya Lindqvist"),
            "head_of_sales": p.get("head_of_sales", "Renata Kowalczyk")}


def _norm(x) -> str:
    return " ".join(str(x or "").split()).lower()


def fixers(as_of, cfg: dict | None, row_owner: str | None = None) -> list[str]:
    """Who may mark a dispute fixed on as_of: the desk owner that day, the item's own owner (the start-up batch stays
    with Priya after March) and Dana (people.vp_finance). Full names."""
    out = [desk_calendar.owner_on(as_of, cfg)]
    if row_owner and str(row_owner).strip():
        out.append(str(row_owner).strip())
    out.append(people(cfg)["vp_finance"])
    return list(dict.fromkeys(out))


def check_fix(user, row, how: str, as_of, cfg: dict | None, approver: str | None = None) -> str | None:
    """Server-side check before a dispute is marked fixed (REVIEW_K M2). Raises ValueError with the reason; returns
    the approver's full name for an off-list promise (None otherwise). Full name, any case, spaces trimmed: a first
    name alone is not enough. NOT authentication (the app has a demo identity selector)."""
    if how not in FIX_KINDS:
        raise ValueError(f"say how it was fixed: one of {', '.join(FIX_KINDS)}")
    row = dict(row) if row is not None else {}
    ok = fixers(as_of, cfg, row.get("owner"))
    if not _norm(user) or _norm(user) not in {_norm(x) for x in ok}:
        raise ValueError(f"only {' or '.join(ok)} can mark a dispute fixed (signed in as {str(user or '').strip() or 'nobody'})")
    if bool(row.get("off_list")):
        p = people(cfg)
        allowed = [p["coo"], p["head_of_sales"]]
        if _norm(approver) not in {_norm(x) for x in allowed}:
            raise ValueError(f"an off-list promise is decided by {allowed[0]} or {allowed[1]}: record which of them "
                             "approved it before marking it fixed")
        return next(x for x in allowed if _norm(x) == _norm(approver))
    return None


def _alog(alog: pd.DataFrame | None) -> pd.DataFrame:
    cols = ["ts", "invoice_id", "action", "user", "note", "item_key"]
    a = alog.copy() if alog is not None and len(alog) else pd.DataFrame({c: pd.Series(dtype=object) for c in cols})
    for c in cols:
        if c not in a.columns:
            a[c] = None
        a[c] = a[c].astype(object).where(a[c].notna(), None)
    return a[cols]


def queue(as_of, inv: pd.DataFrame, tix: pd.DataFrame, pay: pd.DataFrame | None = None,
          alog: pd.DataFrame | None = None, cfg: dict | None = None, tickets_through=None) -> pd.DataFrame:
    """Every disputed unpaid invoice on as_of with its state: 'to fix' (on the queue), 'with Support' (a ticket naming
    it is still open), 'arrives <day>' (solved, handed over on a later morning), 'fixed' (changed since).

    inv: core.invoice_state(as_of). tix: tickets with ticket_id, customer_id, created_at, resolved_at, subject, body,
    assignee, category. pay: payments with invoice_id, applied_date. tickets_through: a timestamp; default the morning
    cut-off on as_of; the string 'export' for the whole export."""
    as_of = dt.date.fromisoformat(str(as_of)[:10])
    v = _cfg_values(cfg)
    if tickets_through is None:
        cutoff = dt.datetime.combine(as_of, dt.time(v["cutoff_hour"]))
    elif str(tickets_through) == "export":
        cutoff = dt.datetime(9999, 1, 1)
    else:
        cutoff = pd.Timestamp(tickets_through).to_pydatetime()
    pay = pay if pay is not None and len(pay) else pd.DataFrame({"invoice_id": pd.Series(dtype=object),
                                                                 "applied_date": pd.Series(dtype="datetime64[ns]")})
    hol = pd.DataFrame({"h": pd.Series(sorted(desk_calendar.holidays(cfg)), dtype="datetime64[ns]")})
    tix = tix.copy()
    for c in ("assignee", "category"):
        if c not in tix.columns:
            tix[c] = None
    m = duckdb.connect()
    try:
        for k, df in (("inv", inv), ("tix", tix[["ticket_id", "customer_id", "created_at", "resolved_at", "subject",
                                                  "body", "assignee", "category"]]),
                      ("pay", pay[["invoice_id", "applied_date"]]), ("alog", _alog(alog)), ("hol", hol)):
            m.register(k, df)
        return m.execute(QUEUE_SQL.format(cause=CAUSE_SQL),
                         dict(d=as_of, cutoff=cutoff, fix=FIX_ACTION, key=KEY, clock=v["clock"],
                              owner=desk_calendar.owner_on(as_of, cfg), max_pct=v["max_pct"], go_live=v["go_live"],
                              backlog_owner=backlog_owner(cfg))).df()
    finally:
        m.close()


def summary(q: pd.DataFrame, as_of) -> dict:
    m = duckdb.connect()
    try:
        m.register("q", q)
        return m.execute(SUMMARY_SQL, dict(d=dt.date.fromisoformat(str(as_of)[:10]))).df().iloc[0].to_dict()
    finally:
        m.close()


def from_db(as_of, con, alog: pd.DataFrame | None = None, cfg: dict | None = None, tickets_through=None) -> pd.DataFrame:
    """The queue from build/collections.duckdb (read-only connection)."""
    as_of = dt.date.fromisoformat(str(as_of)[:10])
    inv = con.execute("SELECT * FROM core.invoice_state(CAST(? AS DATE))", [as_of]).df()
    tix = con.execute("""SELECT ticket_id, customer_id, created_at, resolved_at, subject, body, assignee, category
                         FROM raw.support_tickets""").df()
    pay = con.execute("SELECT invoice_id, applied_date FROM raw.finance_payments WHERE invoice_id IS NOT NULL").df()
    return queue(as_of, inv, tix, pay, alog, cfg, tickets_through)


def replay(as_of, con, cfg: dict | None = None) -> dict:
    """The replay against the part3 analysis: the 08:00 morning run on as_of and the same invoices with every ticket in
    the export (what part3/sql/d01 and d06 read). Returns both summaries and the invoices that differ."""
    morning = from_db(as_of, con, None, cfg)
    export = from_db(as_of, con, None, cfg, tickets_through="export")
    m = duckdb.connect()
    try:
        m.register("a", morning)
        m.register("b", export)
        diff = m.execute("""
            SELECT b.invoice_id, b.customer_name, b.amount, b.ticket_ids, b.solved_on, b.handoff_on, b.state AS export_state,
                   coalesce(a.state, 'not seen at 08:00') AS morning_state
            FROM b LEFT JOIN a USING (invoice_id)
            WHERE a.invoice_id IS NULL OR a.solved_unchanged <> b.solved_unchanged ORDER BY b.amount DESC""").df()
    finally:
        m.close()
    return {"morning": summary(morning, as_of), "export": summary(export, as_of), "diff": diff,
            "morning_rows": morning, "export_rows": export}


def main() -> int:
    import argparse  # noqa: PLC0415

    import core_views  # noqa: PLC0415
    import engine  # noqa: PLC0415
    ap = argparse.ArgumentParser(description="Disputes to fix, and the replay against part3/sql d01 and d06.")
    ap.add_argument("--as-of", default="2026-10-31")
    a = ap.parse_args()
    con = core_views.connect()
    try:
        r = replay(a.as_of, con, engine.load_config())
    finally:
        con.close()
    for k in ("morning", "export"):
        s = r[k]
        print(f"{k:8} disputed {int(s['n_disputed'])} ${s['disputed_amount']:,.0f}; solved but unchanged "
              f"{int(s['n_solved_unchanged'])} ${s['solved_unchanged_amount']:,.0f}; to fix {int(s['n_to_fix'])}; "
              f"to Dana {int(s['n_to_dana'])}; off-list {int(s['n_off_list'])}")
    if len(r["diff"]):
        print(r["diff"].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
