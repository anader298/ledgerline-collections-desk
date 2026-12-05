"""Data and actions for the Lead Desk (SAL-1) tab in the Collections Desk app.

The tab shows Jules's queue for one day, the account executives' fit / not-fit marks, the bar, Renata's switch,
a read-only replay box and the Backlog panel. Actions write only to state/leads_marks.db (marks.py) and local
draft files in outbox/leads/ (drafts.py). Nothing is sent: the app has no mail or calendar connection.

Name checks are server-side in marks.py (only the call's AE marks, only Jules approves or rejects, only Renata turns
links back on). The sidebar is a demo identity selector, not authentication.

Every count, share and median here is a DuckDB query.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))  # appended, not prepended: renewals/ also has a replay.py
import bar  # noqa: E402
import desk  # noqa: E402
import drafts  # noqa: E402
import marks  # noqa: E402
import partners  # noqa: E402
import rules  # noqa: E402

REPLAY_PATH = HERE / "replay.py"


def _replay():
    """leads/replay.py under its own module name, so it never collides with renewals/replay.py."""
    if "leads_replay" not in sys.modules:
        spec = importlib.util.spec_from_file_location("leads_replay", REPLAY_PATH)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["leads_replay"] = mod
        spec.loader.exec_module(mod)
    return sys.modules["leads_replay"]


def people(cfg: dict | None = None) -> list[str]:
    """Names for the demo identity selector: Jules, the four AEs, Renata. Reads the names without validating the bar
    and never raises: a bad edit to leads/config.toml must not take down the Collections screens (REVIEW_J M4)."""
    try:
        if cfg is None:
            import tomllib  # noqa: PLC0415
            cfg = tomllib.loads(rules.CONFIG.read_text())
        r = cfg["routing"]
        return [str(x) for x in (cfg["people"]["sdr"], *r["small_team"], *r["large_team"], cfg["bar"]["owner"])]
    except Exception:  # noqa: BLE001
        return []


def go_live(cfg: dict) -> str:
    return str(cfg["mode"].get("go_live_note") or cfg["mode"].get("go_live") or "not set")


def _sql(query: str, params: dict | None = None, **frames) -> pd.DataFrame:
    c = duckdb.connect()
    try:
        for k, v in frames.items():
            c.register(k, v)
        return c.execute(query, params or {}).df()
    finally:
        c.close()


def lead_days(as_of) -> pd.DataFrame:
    """Days with inbound leads up to as_of, newest first (the tab's day picker)."""
    con = rules.connect()
    try:
        return con.execute("""SELECT CAST(created_at AS DATE) AS day, count(*) AS leads FROM sales.leads
                              WHERE CAST(created_at AS DATE) <= CAST($d AS DATE) GROUP BY 1 ORDER BY 1 DESC""",
                           {"d": str(as_of)}).df()
    finally:
        con.close()


def queue(day, marks_db=None, cfg: dict | None = None, at=None) -> tuple[pd.DataFrame, dict]:
    """The desk's lanes for one day (desk.run_day, no files written), judged at `at`: the moment Jules is looking
    (REVIEW_J B1), so a trip this morning pulls yesterday's unclicked links. Default: now."""
    at = pd.Timestamp(at) if at is not None else pd.Timestamp.now().floor("s")
    df, _, st = desk.run_day(str(day), write=False, marks_db=marks_db or marks.DB, cfg=cfg, at=at)
    return df, st


LANE_SQL = """
SELECT lane, count(*) AS leads FROM q GROUP BY 1
ORDER BY CASE lane WHEN 'link' THEN 0 WHEN 'hold_for_jules' THEN 1 WHEN 'route_to_account_manager' THEN 2
                   WHEN 'reject_with_reason' THEN 3 ELSE 4 END"""

QUEUE_SQL = """
SELECT q.lead_id, strftime(q.created_at, '%H:%M') AS at, q.first_name || ' ' || q.last_name AS name, q.company,
       q.job_title, q.company_size_reported AS size, q.source_form AS form, q.reason, q.assignee, q.referring_partner,
       a.who AS approved_by, a.at AS approved_at, j.reason AS jules_reason, j.who AS rejected_by
FROM q LEFT JOIN (SELECT * FROM a QUALIFY row_number() OVER (PARTITION BY lead_id ORDER BY a."at") = 1) a ON a.lead_id = q.lead_id
LEFT JOIN (SELECT * FROM j QUALIFY row_number() OVER (PARTITION BY lead_id ORDER BY j."at" DESC) = 1) j ON j.lead_id = q.lead_id
WHERE q.lane = $lane ORDER BY q.created_at"""


def lanes(df: pd.DataFrame) -> pd.DataFrame:
    return _sql(LANE_SQL, q=df[["lead_id", "lane"]])


def lane_rows(df: pd.DataFrame, lane: str, marks_db=None) -> pd.DataFrame:
    """One lane with Jules's approvals and rejections from the state db joined on."""
    con = marks.connect(marks_db or marks.DB)
    try:
        a, j = marks.approvals(con), marks.rejections(con)
    finally:
        con.close()
    cols = ["lead_id", "created_at", "first_name", "last_name", "company", "job_title", "company_size_reported",
            "source_form", "lane", "reason", "assignee", "referring_partner"]
    return _sql(QUEUE_SQL, {"lane": lane}, q=df[cols], a=a.astype(str), j=j.astype(str))


def sending_paused() -> bool:
    """The app-wide "Sending on" switch (collections/queue_data.py). Off stops Lead Desk approvals too (REVIEW_J M2).
    Unreadable counts as off: fail safe."""
    try:
        if str(HERE.parent / "collections") not in sys.path:
            sys.path.append(str(HERE.parent / "collections"))
        import queue_data  # noqa: PLC0415
        return bool(queue_data.setting("sending_paused"))
    except Exception:  # noqa: BLE001
        return True


def meeting_after(at) -> pd.Timestamp:
    """Demo booking: the next weekday at 10:00 after the approval (REVIEW_J M3: from the click, not the lead)."""
    return (pd.Timestamp(at).normalize() + pd.offsets.BDay(1)) + pd.Timedelta(hours=10)


def approve(lead: dict, who: str, at, marks_db=None, cfg: dict | None = None, outbox=None,
            book: bool = True, paused: bool | None = None) -> Path | None:
    """Jules's click in supervised mode. Server-side, at the moment of the click (REVIEW_J B1): the lead's lane is
    recomputed now (bar, Jules out, price check), and marks.approve_link refuses unless it is still a link, sending
    is on, Jules is in, the bar is on and it was not approved before. Then: log it, write the local draft, and (demo
    only) book the call so the AE can mark it. In production HubSpot Meetings writes the booking; here the meeting
    is the next weekday at 10:00 after the click."""
    cfg = cfg or rules.load_config()
    at = pd.Timestamp(at)
    db = marks_db or marks.DB
    day = str(pd.Timestamp(lead["created_at"]).date())
    now_df, _ = queue(day, marks_db=db, cfg=cfg, at=at)
    row = now_df[now_df.lead_id == lead["lead_id"]]
    if row.empty:
        raise PermissionError(f"lead {lead['lead_id']} is not in the desk's queue for {day}")
    cur = row.iloc[0].to_dict()
    paused = sending_paused() if paused is None else paused
    con = marks.connect(db)
    try:
        text = drafts.link_reply(cur) if cur["lane"] == "link" else ""
        marks.approve_link(con, cfg, cur["lead_id"], cur["assignee"], who, at, text, lane=cur["lane"],
                           sending_paused=paused)
        if book:
            marks.book(con, f"C-{cur['lead_id']}", cur["lead_id"], cur["assignee"], at, meeting_after(at))
    finally:
        con.close()
    return drafts.write(cur, day, supervised=False, outbox=outbox or drafts.OUTBOX)


def reject(lead_id, reason: str, who: str, at, marks_db=None, cfg: dict | None = None,
           source_form: str | None = None) -> None:
    """Jules rejects a held lead with a reason. A partner referral needs its referring partner recorded first."""
    cfg = cfg or rules.load_config()
    con = marks.connect(marks_db or marks.DB)
    try:
        form = source_form if source_form is not None else partners._source_form(lead_id)
        if form == partners.FORM and not partners.partner_of(con, lead_id):
            raise ValueError("record the referring partner first (required on every partner referral)")
        marks.jules_reject(con, lead_id, reason, who, at, cfg=cfg)
    finally:
        con.close()


def record_partner(lead_id, partner: str, who: str, at, marks_db=None, cfg: dict | None = None,
                   source_form: str | None = None) -> None:
    cfg = cfg or rules.load_config()
    con = marks.connect(marks_db or marks.DB)
    try:
        partners.record(con, cfg, lead_id, partner, who, at, source_form=source_form)
    finally:
        con.close()


def partner_pipeline(marks_db=None) -> pd.DataFrame:
    return partners.pipeline(marks_db or marks.DB)


CALLS_SQL = """
SELECT c.call_id, c.lead_id, c.ae, c.meeting_at, m.mark, m.mark_type, m.who AS marked_by, m.marked_at
FROM c LEFT JOIN (SELECT * FROM m QUALIFY row_number() OVER (PARTITION BY call_id ORDER BY marked_at DESC) = 1) m USING (call_id)
WHERE $ae IS NULL OR lower(c.ae) = lower($ae)
ORDER BY c.meeting_at DESC"""


def lead_names(lead_ids) -> pd.DataFrame:
    """lead_id, the person's name and the company, for showing a booked call as "Company (Person)"."""
    ids = [str(x) for x in lead_ids if x is not None and not pd.isna(x)]
    if not ids:
        return pd.DataFrame({"lead_id": pd.Series(dtype=str), "name": pd.Series(dtype=str),
                             "company": pd.Series(dtype=str)})
    con = rules.connect()
    try:
        return con.execute("""SELECT lead_id, first_name || ' ' || last_name AS name, company FROM sales.leads
                              WHERE list_contains($ids, lead_id)""", {"ids": ids}).df()
    finally:
        con.close()


def calls(ae: str | None = None, marks_db=None) -> pd.DataFrame:
    """Booked calls with their latest mark; ae filters to one AE's meetings."""
    con = marks.connect(marks_db or marks.DB)
    try:
        c = pd.read_sql_query("SELECT * FROM calls", con)
        m = pd.read_sql_query("SELECT * FROM marks", con)
    finally:
        con.close()
    if not len(m):
        m = pd.DataFrame(columns=["call_id", "mark", "mark_type", "who", "marked_at"], dtype=str)
    return _sql(CALLS_SQL, {"ae": ae}, c=c, m=m)


def mark(call_id, mark_: str, who: str, at, mark_type: str | None = None, marks_db=None,
         cfg: dict | None = None) -> None:
    cfg = cfg or rules.load_config()
    con = marks.connect(marks_db or marks.DB)
    try:
        marks.mark(con, cfg, call_id, mark_, who, at, mark_type or None)
    finally:
        con.close()


def bar_status(at, marks_db=None, cfg: dict | None = None) -> dict:
    """links_on, reason, the bar's own counts at `at` (bar.snapshot, the same SQL and the same window as the trip, so
    the panel and the bar never disagree), unmarked and untyped lists, the proven state, and the log."""
    cfg = cfg or rules.load_config()
    b = cfg["bar"]
    at = pd.Timestamp(at)
    con = marks.connect(marks_db or marks.DB)
    try:
        st = marks.state(con, cfg, at)
        pr = marks.proven(con, cfg, at)
        since = marks.since_on(con)
        c = marks.calls_df(con)
        lg = marks.log(con)
    finally:
        con.close()
    snap = bar.snapshot(c, at, b, since) if len(c) else {}
    counts = {"decided": int(snap.get("decided_in_window", 0)), "not_fit": int(snap.get("not_fit_in_window", 0)),
              "unmarked_counted": int(snap.get("unmarked_counted_not_fit", 0)),
              "zero_tolerance": int(snap.get("zero_tolerance_hits", 0))}
    return {**st, **counts, "window": int(b["window"]), "max_not_fit": int(b["max_not_fit"]),
            "unmarked": bar.unmarked_list(c, at, b), "needs_type": bar.needs_type(c), "log": lg,
            "owner": b["owner"], "proven": pr, "since_on": since}


def links_back_on(who: str, at, note: str, marks_db=None, cfg: dict | None = None) -> None:
    """Only Renata (server-side check in marks.owner_on). Logged with her note."""
    cfg = cfg or rules.load_config()
    con = marks.connect(marks_db or marks.DB)
    try:
        marks.owner_on(con, cfg, who, at, note)
    finally:
        con.close()


# ------------------------------------------------------------------ replay box
HEADLINE_SQL = """
SELECT scenario, median_hours, p90_hours, answered FROM fr
WHERE leads = 'answered by desk' AND scenario IN ('desk, supervised (Jules clicks each link)', 'today, same leads')"""


def replay_box(cfg: dict | None = None) -> tuple[dict | None, str]:
    """EVAL_SAL1 headline from build/out/leads_replay.parquet, with the replay's own SQL (Q['first_response'],
    Q['bad_range'])."""
    rp = _replay()
    if not rp.OUT.exists():
        return None, f"build/out/{rp.OUT.name} missing: run leads/replay.py --no-report"
    cfg = cfg or rules.load_config()
    j = cfg["jules"]
    c = duckdb.connect()
    try:
        c.register("raw", pd.read_parquet(rp.OUT))
        c.execute(rp.R_SQL.format(start=j["start_hour"], end=j["end_hour"], first=j["start_hour"] + 1))
        c.register("fr", c.execute(rp.Q["first_response"]).df())
        h = c.execute(HEADLINE_SQL).df()
        br = c.execute(rp.Q["bad_range"]).df().iloc[0].to_dict()
    finally:
        c.close()
    sup = h[h.scenario.str.startswith("desk")].iloc[0]
    today = h[h.scenario.str.startswith("today")].iloc[0]
    return {"sup_median": float(sup.median_hours), "sup_p90": float(sup.p90_hours),
            "today_median": float(today.median_hours), "today_p90": float(today.p90_hours),
            "answered": int(sup.answered), **{k: (float(v) if "pct" in k else int(v)) for k, v in br.items()}}, \
        f"build/out/{rp.OUT.name}"


# ------------------------------------------------------------------ backlog (SAL1_SPEC "Jules's freed hours")
# Same definition as part3/sql/s07_never_answered.sql, last query: never answered since Jan, not a customer domain,
# not a repeat within 30 days, no seller title, size 20+, still open, partner referral or event scan.
BACKLOG_SQL = """
WITH l AS (SELECT *, lower(split_part(email,'@',2)) dom FROM sales.leads WHERE created_at >= DATE '2026-01-01'),
cust_dom AS (SELECT DISTINCT lower(split_part(email,'@',2)) dom FROM customers.contacts),
n AS (SELECT l.*,
  dom IN (SELECT dom FROM cust_dom) is_cust,
  EXISTS (SELECT 1 FROM l l2 WHERE l2.email=l.email AND l2.created_at < l.created_at AND l.created_at - l2.created_at < INTERVAL 30 DAY) is_repeat,
  regexp_matches(lower(coalesce(job_title,'')), 'account executive|partnership|business development|sales|marketing|seo|agency|growth') seller,
  company_size_reported IN ('20-49','50-199','200-499','500+') size_ok,
  date_diff('day', created_at, (SELECT max(created_at) FROM sales.leads)) age_days
  FROM l WHERE first_response_at IS NULL)
SELECT lead_id, source_form, CAST(created_at AS DATE) AS created, age_days, first_name || ' ' || last_name AS name,
       company, job_title, company_size_reported AS size, status
FROM n WHERE NOT is_cust AND NOT is_repeat AND NOT seller AND size_ok
  AND status IN ('Unresponsive','Nurture','Working') AND source_form IN ('partner_referral','event_scan')
ORDER BY source_form DESC, created DESC"""


def backlog(marks_db=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(the leads with their referring partner, counts by source with a total)."""
    con = rules.connect()
    try:
        b = con.execute(BACKLOG_SQL).df()
    finally:
        con.close()
    b = partners.attach(b.assign(reason=""), marks_db).drop(columns="reason") if len(b) else b
    counts = _sql("""SELECT coalesce(source_form, 'total') AS source, count(*) AS leads,
                            count(*) FILTER (WHERE age_days <= 90) AS under_90_days
                     FROM b GROUP BY ROLLUP(source_form) ORDER BY source_form IS NULL, leads DESC""", b=b)
    return b, counts


def backlog_by_partner(b: pd.DataFrame) -> pd.DataFrame:
    """Partner referrals in the backlog grouped by referring partner; "not recorded" is its own group, last."""
    return _sql("""SELECT referring_partner, count(*) AS leads, count(*) FILTER (WHERE age_days <= 90) AS under_90_days
                   FROM b WHERE source_form = 'partner_referral' GROUP BY 1
                   ORDER BY referring_partner = $nr, leads DESC, referring_partner""", {"nr": partners.NOT_RECORDED}, b=b)


BACKLOG_BAR = ("5 opportunities from these leads within six weeks, each confirmed by Renata as real. If the bar is not "
               "met, Jules stops and moves to outbound on best-customer lookalikes.")


def ensure() -> list[str]:
    """Build what the tab reads if it is missing (run.sh calls this on a fresh clone)."""
    rp = _replay()
    built = []
    if not rp.OUT.exists():
        built.append(str(rp.save_lanes()))
    marks.connect(marks.DB).close()
    return built


if __name__ == "__main__":
    print("\n".join(ensure()) or "leads outputs present")
