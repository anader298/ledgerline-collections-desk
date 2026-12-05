"""SAL-1 Lead Desk: the rules that put every lead in one lane. No AI, no form text.

Read-only on dataroom.duckdb (sales.leads, customers.contacts, customers.customers, sales.opportunities).
All matching, counting and the round robin are DuckDB SQL; Python only loads config and passes parameters.

Lanes (first match wins, in this order):
  route_to_account_manager  existing customer (exact contact email, then non-freemail domain or subdomain, then company
                            name), never a sales reply
  repeat                    same email in the previous repeat_window_days
  hold_for_jules            not an inbound form (Jules works it as today)
  reject_with_reason        throwaway inbox, academic domain, competitor, seller title, student title, below size floor
  hold_for_jules            personal email, no size, no title, founder title on an unknown domain, links paused (bar
                            tripped or switched off), no AE free
  link                      everything else: an instant booking link drafted to outbox/leads/ (Jules clicks it in supervised mode)

No look-ahead: a customer counts only between signup_date and churn_date; a repeat or a known domain counts only
from leads created before this one (and an opportunity created before it).

    import rules
    cfg = rules.load_config()
    df = rules.classify(rules.connect(), "SELECT * FROM sales.leads WHERE created_at >= DATE '2026-10-01'")
"""
from __future__ import annotations

import datetime as dt
import tomllib
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent
DB = TOOL.parent / "dataroom.duckdb"
CONFIG = HERE / "config.toml"

LANES = ("link", "hold_for_jules", "route_to_account_manager", "reject_with_reason", "repeat")

# The bar as Maya and Anthony wrote it (decision 8). In month one Renata may tighten, never loosen.
BAR_BASELINE = {"window": 20, "max_not_fit": 2, "unmarked_days": 2,
                "zero_tolerance": {"student", "vendor", "existing_customer"}}


def load_config(path: str | Path | None = None) -> dict:
    cfg = tomllib.loads(Path(path or CONFIG).read_text())
    check_bar(cfg["bar"])
    check_jules(cfg)
    return cfg


def check_jules(cfg: dict) -> None:
    """Jules out needs a return date (the acknowledgement promises a reply on it); cover AEs must be AEs."""
    j = cfg.get("jules", {})
    cfg.setdefault("cover_ae", {})
    if j.get("jules_out"):
        until = str(j.get("jules_out_until", "") or "")
        if not until:
            raise ValueError("jules_out = true needs jules_out_until (her first day back, YYYY-MM-DD)")
        dt.date.fromisoformat(until)
    aes = set(cfg["routing"]["small_team"]) | set(cfg["routing"]["large_team"])
    for week, ae in cfg["cover_ae"].items():
        if dt.date.fromisoformat(str(week)).weekday() != 0:
            raise ValueError(f"cover_ae week {week} must be a Monday")
        if ae not in aes:
            raise ValueError(f"cover_ae {ae} for week {week} is not an account executive")


def in_month_one(bar: dict, today: dt.date | None = None) -> bool:
    """Month one runs until 30 days after launch_date. No launch_date yet means not launched: the guard is on."""
    launch = str(bar.get("launch_date", "") or "")
    if not launch:
        return True
    return (today or dt.date.today()) < dt.date.fromisoformat(launch) + dt.timedelta(days=30)


def check_bar(bar: dict, today: dt.date | None = None) -> None:
    """Refuse a bar looser than the baseline in month one (Renata may tighten, never loosen).

    The window is fixed at 20 calls in month one: a longer window with a proportional count (40 and 4) would let
    3 not-fit in the last 20 through, so it counts as loosening."""
    if not in_month_one(bar, today):
        return
    b = BAR_BASELINE
    looser = []
    if bar["window"] != b["window"]:
        looser.append("the window must stay at the last 20 calls in month one")
    if bar["max_not_fit"] > b["max_not_fit"]:
        looser.append("more not-fit calls allowed than 1 in 10 over a rolling 20")
    if bar["unmarked_days"] > b["unmarked_days"]:
        looser.append("unmarked calls wait longer than 2 days before counting as not-fit")
    if not b["zero_tolerance"] <= set(bar["zero_tolerance"]):
        looser.append("zero tolerance list drops student, vendor or existing customer")
    if looser:
        raise ValueError("Bar is looser than the baseline in month one (Renata may only tighten): " + "; ".join(looser))


BUILD_DB = TOOL / "build" / "collections.duckdb"
# The same CSVs, as loaded by collections/build.py, under the names the desk's SQL uses.
VIEWS = {"sales.leads": "raw.sales_leads", "sales.opportunities": "raw.sales_opportunities",
         "customers.contacts": "raw.customers_contacts", "customers.customers": "raw.customers_customers"}


def connect(db: str | Path | None = None):
    """Read-only. The case's dataroom.duckdb when it is there (the spec's SQL ran on it). On a fresh clone of the
    tool repo it is not, so fall back to build/collections.duckdb (built by run.sh from the same data room CSVs):
    an in-memory database attaches it read-only and exposes sales.* and customers.* as views."""
    db = Path(db) if db else (DB if DB.exists() else BUILD_DB)
    if db.resolve() != BUILD_DB.resolve():
        return duckdb.connect(str(db), read_only=True)
    con = duckdb.connect()
    con.execute(f"ATTACH '{db}' AS cdb (READ_ONLY)")
    for schema in ("sales", "customers"):
        con.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    for view, table in VIEWS.items():
        con.execute(f"CREATE VIEW {view} AS SELECT * FROM cdb.{table}")
    return con


def _rx(items: list[str]) -> str:
    """One RE2 alternation from a config list ('' never matches)."""
    return "(" + "|".join(items) + ")" if items else "a^"


CLASSIFY_SQL = """
WITH c AS (
  SELECT x.*, lower(trim(coalesce(x.email, ''))) em, lower(split_part(trim(coalesce(x.email, '')), '@', 2)) dom,
         lower(trim(coalesce(x.job_title, ''))) t,
         regexp_replace(lower(coalesce(x.company, '')), '[^a-z0-9]', '', 'g') co,
         sb.lb size_lb
  FROM ({cand}) x LEFT JOIN size_bands sb ON sb.band = x.company_size_reported),
hist AS (SELECT lead_id, lower(trim(email)) em, lower(split_part(trim(email), '@', 2)) dom, created_at, opportunity_id FROM ({hist})),
cust AS (   -- every way a lead can be an existing customer: contact domains, website, contact emails, company name
  SELECT cu.customer_id, cu.name, cu.account_manager, cu.signup_date, cu.churn_date,
         lower(split_part(k.email, '@', 2)) dom, lower(k.email) em,
         regexp_replace(lower(cu.name), '[^a-z0-9]', '', 'g') co
  FROM customers.customers cu JOIN ({contacts}) k USING (customer_id)
  UNION ALL
  SELECT customer_id, name, account_manager, signup_date, churn_date,
         lower(regexp_replace(website, '^(https?://)?(www\\.)?', '')), NULL,
         regexp_replace(lower(name), '[^a-z0-9]', '', 'g')
  FROM customers.customers WHERE website IS NOT NULL),
custk AS (   -- a freemail or throwaway domain on a contact is never a customer's domain (only the exact email counts)
  SELECT *, coalesce(list_contains($freemail, split_part(dom, '.', 1)) OR list_contains($disposable, split_part(dom, '.', 1)), true) free_dom
  FROM cust),
cmr AS (
  SELECT c.lead_id, k.customer_id, k.name, k.account_manager,
    CASE WHEN c.em <> '' AND c.em = k.em THEN 1
         WHEN NOT k.free_dom AND c.dom = k.dom THEN 2
         WHEN NOT k.free_dom AND c.dom LIKE '%.' || k.dom THEN 3
         WHEN c.co <> '' AND c.co = k.co THEN 4 END prio
  FROM c JOIN custk k
    ON k.signup_date <= CAST(c.created_at AS DATE)
   AND (k.churn_date IS NULL OR k.churn_date > CAST(c.created_at AS DATE))
   AND ((c.em <> '' AND c.em = k.em) OR (NOT k.free_dom AND (c.dom = k.dom OR c.dom LIKE '%.' || k.dom))
        OR (c.co <> '' AND c.co = k.co))),
cm AS (   -- best match first: exact contact email, then domain, then subdomain, then company name
  SELECT lead_id, name cust_name, account_manager cust_am,
         CASE prio WHEN 1 THEN 'contact email' WHEN 2 THEN 'email domain' WHEN 3 THEN 'subdomain' ELSE 'company name' END cm_by
  FROM cmr QUALIFY row_number() OVER (PARTITION BY lead_id ORDER BY prio, customer_id) = 1),
rep AS (
  SELECT c.lead_id, max(h.created_at) prev_at FROM c JOIN hist h
    ON h.em = c.em AND h.lead_id <> c.lead_id AND h.created_at < c.created_at
   AND h.created_at > c.created_at - to_days(CAST($repeat_days AS INTEGER))
  GROUP BY 1),
known AS (   -- a domain is known once one of its earlier leads became an opportunity before this lead
  SELECT DISTINCT c.lead_id FROM c JOIN hist h ON h.dom = c.dom AND h.created_at < c.created_at
  JOIN sales.opportunities o ON o.opportunity_id = h.opportunity_id AND o.created_date < CAST(c.created_at AS DATE)),
f AS (
  SELECT c.*, cm.cust_name, cm.cust_am, cm.cm_by, rep.prev_at, known.lead_id IS NOT NULL known_domain,
    c.source_form IN (SELECT unnest($inbound)) inbound,
    list_contains($freemail, split_part(c.dom, '.', 1)) freemail,
    list_contains($disposable, split_part(c.dom, '.', 1)) disposable,
    regexp_matches(c.dom, $academic) academic,
    regexp_extract(c.co || ' ' || c.dom, $competitor) competitor,
    regexp_extract(c.t, $seller) seller,
    regexp_matches(c.t, $founder) founder,
    regexp_matches(c.t, $student) student_title,
    coalesce(c.created_at >= CAST($off_from AS TIMESTAMP), false) c_off
  FROM c LEFT JOIN cm USING (lead_id) LEFT JOIN rep USING (lead_id) LEFT JOIN known USING (lead_id)),
g AS (
  SELECT f.*,
    CASE
      WHEN cust_name IS NOT NULL THEN 'route_to_account_manager'
      WHEN prev_at IS NOT NULL THEN 'repeat'
      WHEN NOT inbound THEN 'hold_for_jules'
      WHEN disposable OR academic OR competitor <> '' OR seller <> '' OR student_title THEN 'reject_with_reason'
      WHEN em NOT LIKE '%_@_%._%' THEN 'reject_with_reason'
      WHEN freemail OR size_lb IS NULL OR t = '' THEN 'hold_for_jules'
      WHEN size_lb < $floor THEN 'reject_with_reason'
      WHEN founder AND NOT known_domain THEN 'hold_for_jules'
      WHEN NOT $links_on OR c_off THEN 'hold_for_jules'
      ELSE 'link' END lane,
    CASE
      WHEN cust_name IS NOT NULL THEN 'existing customer: ' || cust_name || ' (matched by ' ||
        cm_by || '); account manager, never a sales reply'
      WHEN prev_at IS NOT NULL THEN 'same email submitted ' || strftime(prev_at, '%Y-%m-%d %H:%M') || ', inside ' || CAST($repeat_days AS VARCHAR) || ' days'
      WHEN NOT inbound THEN 'not an inbound form (' || coalesce(source_form, 'none') || '): Jules works it as today'
      WHEN disposable THEN 'throwaway email inbox (spam): ' || dom
      WHEN academic THEN 'student or academic email domain: ' || dom
      WHEN competitor <> '' THEN 'competitor: ' || competitor
      WHEN seller <> '' THEN 'seller title (vendor pitch): ' || job_title
      WHEN student_title THEN 'student or researcher title: ' || job_title
      WHEN em NOT LIKE '%_@_%._%' THEN 'email address is not valid'
      WHEN freemail THEN 'personal email address (' || dom || '): Jules checks the company first'
      WHEN size_lb IS NULL THEN 'company size not given: Jules checks the company first'
      WHEN t = '' THEN 'no job title: Jules checks who this is first'
      WHEN size_lb < $floor THEN 'below the size floor: reported ' || company_size_reported || ', floor ' || CAST($floor AS VARCHAR)
      WHEN founder AND NOT known_domain THEN 'founder-type title (' || job_title || ') on a domain we have not seen before: one-minute Jules check'
      WHEN NOT $links_on THEN 'links are switched off in config: Jules sends it herself'
      WHEN c_off THEN 'links are paused by the bar since ' || $off_from || ' (' || $off_reason || '): Jules sends it herself until Renata turns links back on'
      ELSE 'passes every rule' END reason
  FROM f),
rr AS (   -- round robin among the AEs not marked out, in arrival order, per size team
  SELECT lead_id, CASE WHEN size_lb >= $large_from THEN $large ELSE $small END team,
         row_number() OVER (PARTITION BY size_lb >= $large_from ORDER BY created_at, lead_id) - 1
           + CASE WHEN size_lb >= $large_from THEN $rr_large ELSE $rr_small END rn
  FROM g WHERE lane = 'link')
SELECT g.* EXCLUDE (lane, reason, cm_by, c_off),
  CASE WHEN g.lane = 'link' AND len(rr.team) = 0 THEN 'hold_for_jules' ELSE g.lane END lane,
  CASE WHEN g.lane = 'link' AND len(rr.team) = 0 THEN 'no account executive available (all marked out): Jules assigns it'
       ELSE g.reason END reason,
  CASE WHEN g.lane = 'route_to_account_manager' THEN g.cust_am
       WHEN g.lane = 'link' AND len(rr.team) > 0 THEN rr.team[(rr.rn % len(rr.team)) + 1]
       WHEN g.lane IN ('hold_for_jules', 'repeat') THEN 'Jules Tan' END assignee
FROM g LEFT JOIN rr USING (lead_id)
ORDER BY g.created_at, g.lead_id
"""


def classify(con, cand: str, hist: str = "SELECT * FROM sales.leads", cfg: dict | None = None,
             links_on: bool | None = None, rr_offset: dict | None = None, size_floor: int | None = None,
             links_off_from=None, off_reason: str = "", contacts: str = "SELECT * FROM customers.contacts") -> pd.DataFrame:
    """One row per candidate lead with lane, reason and assignee. `cand` and `hist` are SQL over sales.leads columns.

    links_off_from: the moment the bar tripped (marks.state); every would-be link created at or after it is held.
    rr_offset: {"small": n, "large": m}, each team's round robin position carried from the previous run."""
    cfg = cfg or load_config()
    g, r, m = cfg["gate"], cfg["routing"], cfg["mode"]
    out = set(r.get("out", []))
    con.execute("CREATE OR REPLACE TEMP TABLE size_bands AS SELECT * FROM (VALUES " +
                ", ".join(f"('{k}', {int(v)})" for k, v in cfg["size_bands"].items()) + ") t(band, lb)")
    params = {
        "inbound": g["inbound_forms"], "freemail": g["freemail_labels"], "disposable": g["disposable_labels"],
        "academic": _rx(g["academic_domains"]), "competitor": _rx(g["competitors"]),
        "seller": _rx(g["seller_titles"]), "founder": _rx(g["founder_titles"]), "student": _rx(g["student_titles"]),
        "repeat_days": int(g["repeat_window_days"]),
        "floor": int(size_floor if size_floor is not None else g["size_floor"]),
        "links_on": bool(m["links_enabled"] if links_on is None else links_on),
        "large_from": int(r["large_from"]),
        "small": [p for p in r["small_team"] if p not in out], "large": [p for p in r["large_team"] if p not in out],
        "rr_small": int((rr_offset or {}).get("small", 0)), "rr_large": int((rr_offset or {}).get("large", 0)),
        "off_from": None if links_off_from is None else str(pd.Timestamp(links_off_from)), "off_reason": off_reason or "",
    }
    return con.execute(CLASSIFY_SQL.format(cand=cand, hist=hist, contacts=contacts), params).df()


if __name__ == "__main__":
    con = connect()
    d = classify(con, "SELECT * FROM sales.leads WHERE created_at >= DATE '2026-10-01'")
    q = duckdb.connect(); q.register("d", d)
    print(q.sql("SELECT lane, count(*) n FROM d GROUP BY 1 ORDER BY 2 DESC"))
    print(q.sql("SELECT lane, reason, count(*) n FROM d GROUP BY ALL ORDER BY 3 DESC LIMIT 25"))
