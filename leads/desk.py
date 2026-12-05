"""Run the Lead Desk on one day's leads: bar state, lanes, shadow labels, drafts in outbox/leads/<day>/. Nothing is sent.

    ../.venv/bin/python -I leads/desk.py --day 2026-10-30

Every run reads the AEs' marks (tool/state/leads_marks.db) and the bar first. If the bar has tripped, every lead
that arrived from that moment on that would have had a link is held for Jules, with the reason shown, until Renata
turns links back on (marks.owner_on). In supervised mode, links still waiting for Jules's click are held too.
While Jules is out (config [jules] jules_out), links pause: every new inbound lead that would have gone to Jules (link
or held for her) gets an acknowledgement draft naming her return date (the next working day if it is a weekend);
existing customers get none, they go to their account manager or Support as decision 5 says (REVIEW_K M7). The cover
AE of the week the desk runs (not the week the lead arrived) gets a daily list file of the leads that passed every
check. A link whose rendered reply fails the price or dash check is held too.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import drafts  # noqa: E402
import marks  # noqa: E402
import partners  # noqa: E402
import rules  # noqa: E402
import shadow  # noqa: E402


def finalize(df: pd.DataFrame) -> pd.DataFrame:
    """Render every link reply; one that breaks the reply rules (price words or dashes typed into a form field)
    is held for Jules instead of drafted."""
    df = df.copy()
    for i in df.index[df.lane == "link"]:
        try:
            drafts.link_reply(df.loc[i].to_dict())
        except ValueError as e:
            df.loc[i, ["lane", "reason", "assignee"]] = ["hold_for_jules", f"reply would break the rules ({e}): Jules writes it", "Jules Tan"]
    return df


def pull_unclicked(df: pd.DataFrame, st: dict, approved: pd.DataFrame, off_reason: str) -> pd.DataFrame:
    """REVIEW_J B1: in supervised mode nothing goes until Jules clicks, so when links are off at the moment the
    queue is read, every link still waiting for her click, from any earlier day, becomes a hold. A link she
    clicked before the trip stays a link (it already went)."""
    q = duckdb.connect()
    try:
        q.register("d", df)
        q.register("a", approved)
        return q.execute("""SELECT d.* REPLACE (
              CASE WHEN d.lane = 'link' AND a.lead_id IS NULL THEN 'hold_for_jules' ELSE d.lane END AS lane,
              CASE WHEN d.lane = 'link' AND a.lead_id IS NULL THEN $why ELSE d.reason END AS reason,
              CASE WHEN d.lane = 'link' AND a.lead_id IS NULL THEN 'Jules Tan' ELSE d.assignee END AS assignee)
            FROM d LEFT JOIN (SELECT DISTINCT lead_id FROM a WHERE CAST(a."at" AS TIMESTAMP) < CAST($off AS TIMESTAMP)) a
              ON a.lead_id = d.lead_id
            ORDER BY d.created_at, d.lead_id""", {"why": off_reason, "off": str(st["off_from"])}).df()
    finally:
        q.close()


def cover_ae(cfg: dict, day) -> str | None:
    """Renata's cover AE for the week of `day` (config [cover_ae], keyed by the week's Monday). The desk passes the
    run day, so weekend leads worked on Monday go to this week's cover AE (REVIEW_K minor 5)."""
    monday = (pd.Timestamp(day) - pd.Timedelta(days=pd.Timestamp(day).weekday())).date()
    return cfg.get("cover_ae", {}).get(str(monday))


def jules_out_lanes(df: pd.DataFrame, back: str, cover: str | None) -> pd.DataFrame:
    """Jules out (Maya 11:11): every lead that would get a link is held, and goes on the cover AE's daily list."""
    who = cover or "no cover AE named for this week (Renata names one)"
    why = (f"Jules is out until {back}: links are paused; acknowledgement sent with {back} as the reply date; "
           f"on the cover AE's daily list ({who})")
    df = df.copy()
    df["cover_list"] = df.lane == "link"
    df.loc[df.cover_list, ["lane", "reason", "assignee"]] = ["hold_for_jules", why, "Jules Tan"]
    return df


# REVIEW_K M7: only leads that would have gone to Jules. Existing customers (route_to_account_manager) never get a
# sales reply (decision 5); their account manager or Support answers, and will not wait for Jules's return.
ACK_LANES = ("link", "hold_for_jules")


def run_day(day: str, rr_offset: dict | None = None, write: bool = True, marks_db=marks.DB, outbox=drafts.OUTBOX,
            cfg: dict | None = None, at=None):
    """One day's lanes. `at` is the moment the queue is read (the tab passes the click time); the default is the end
    of `day`, as in the replay. The bar, Jules out and the proven state are all judged at `at`."""
    cfg = cfg or rules.load_config()
    at = pd.Timestamp(at) if at is not None else pd.Timestamp(day) + pd.Timedelta(hours=23, minutes=59, seconds=59)
    mcon = marks.connect(marks_db)
    try:
        st = marks.state(mcon, cfg, at)
        pr = marks.proven(mcon, cfg, at)
        approved = marks.approvals(mcon)[["lead_id", "at"]]
    finally:
        mcon.close()
    # Jules's click comes off only when config says so AND the bar is proven on 20 marked calls (never calendar time)
    supervised = bool(cfg["mode"]["supervised"]) or not pr["proven"]
    st = {**st, "supervised": supervised, "proven": pr}
    con = rules.connect()
    df = rules.classify(con, f"SELECT * FROM sales.leads WHERE CAST(created_at AS DATE) = DATE '{day}'",
                        cfg=cfg, rr_offset=rr_offset, links_off_from=st["off_from"], off_reason=st["reason"] or "")
    con.close()
    df = finalize(df)
    if not st["links_on"] and supervised:
        df = pull_unclicked(df, st, approved.astype(str),
                            f"links are paused by the bar since {st['off_from']} ({st['reason']}): not clicked before "
                            f"the trip, so Jules sends it herself until {cfg['bar']['owner']} turns links back on")
    back = marks.jules_out(cfg, at)
    st["jules_out_until"] = back
    cover = cover_ae(cfg, at.date())
    if back:
        df = jules_out_lanes(df, drafts._reply_label(back), cover)
    elif "cover_list" not in df:
        df["cover_list"] = False
    df = partners.attach(shadow.attach(df), marks_db)
    paths = []
    if write:
        for lead in df.to_dict("records"):
            p = drafts.write(lead, day, supervised=supervised, outbox=outbox)
            if p:
                paths.append(p)
        if back:
            new = df[df.source_form.isin(cfg["gate"]["inbound_forms"]) & df.lane.isin(ACK_LANES)]
            paths += [drafts.write_ack(lead, day, back, outbox=outbox) for lead in new.to_dict("records")]
            paths.append(drafts.write_cover_list(cover, day, df[df.cover_list].to_dict("records"), back,
                                                 outbox=outbox))
    return df, paths, st


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="2026-10-30")
    ap.add_argument("--rr-small", type=int, default=0, help="under-200 round robin position from the previous run")
    ap.add_argument("--rr-large", type=int, default=0, help="200+ round robin position from the previous run")
    ap.add_argument("--dry-run", action="store_true", help="classify only, write no files")
    a = ap.parse_args(argv)
    df, paths, st = run_day(a.day, {"small": a.rr_small, "large": a.rr_large}, write=not a.dry_run)
    print("links on" if st["links_on"] else f"LINKS OFF since {st['off_from']}: {st['reason']}")
    if st["jules_out_until"]:
        print(f"Jules is out until {st['jules_out_until']}: links paused, acknowledgements and the cover list written")
    q = duckdb.connect(); q.register("d", df)
    print(q.sql("SELECT lane, count(*) n FROM d GROUP BY 1 ORDER BY 2 DESC"))
    print(q.sql("SELECT lead_id, company, job_title, company_size_reported, lane, assignee, reason FROM d ORDER BY lane, created_at"))
    print(f"{len(paths)} files in {drafts.OUTBOX / a.day}")


if __name__ == "__main__":
    main()
