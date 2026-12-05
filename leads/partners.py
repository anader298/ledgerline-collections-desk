"""Referring partner on every partner_referral lead (Maya 11:09): a required field, and pipeline by partner.

The data room has no partner name on any referral (SAL1_SPEC: "Not in the data: partner name per referral"), so every
historic partner_referral lead reads "not recorded", shown as its own group. From go-live Jules records the partner on
each referral (state/leads_marks.db, table referring_partners; the latest entry per lead counts). A held
partner_referral lead cannot be rejected until its partner is recorded (lead_tab.reject).

Pipeline by partner is one DuckDB query over sales.leads, the recorded partners and sales.opportunities.

    ../.venv/bin/python -I leads/partners.py          # pipeline by referring partner
"""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import marks  # noqa: E402
import rules  # noqa: E402

NOT_RECORDED = "not recorded"
FORM = "partner_referral"


def recorded(con) -> pd.DataFrame:
    """lead_id, partner: the latest entry per lead."""
    return pd.read_sql_query("""SELECT lead_id, partner, who, at FROM (
        SELECT *, row_number() OVER (PARTITION BY lead_id ORDER BY at DESC, rowid DESC) rn FROM referring_partners)
        WHERE rn = 1""", con)


def _source_form(lead_id) -> str | None:
    db = rules.connect()
    try:
        r = db.execute("SELECT source_form FROM sales.leads WHERE lead_id = $l", {"l": str(lead_id)}).fetchone()
    finally:
        db.close()
    return r[0] if r else None


def record(con, cfg: dict, lead_id, partner: str, who: str, at, source_form: str | None = None) -> None:
    """Jules records the referring partner. Only on a partner_referral lead, never blank or "not recorded"."""
    who = marks.require(who, cfg["people"]["sdr"], "records the referring partner")
    name = " ".join(str(partner or "").split())
    if not name or name.lower() == NOT_RECORDED or not any(ch.isalnum() for ch in name):
        raise ValueError("the referring partner is required: type the partner's name (not blank, not punctuation)")
    form = source_form if source_form is not None else _source_form(lead_id)
    if form != FORM:
        raise ValueError(f"lead {lead_id} is not a partner referral ({form})")
    con.execute("INSERT INTO referring_partners VALUES (?,?,?,?)", (str(lead_id), name, who, marks._ts(at)))
    con.commit()


def partner_of(con, lead_id) -> str | None:
    r = con.execute("SELECT partner FROM referring_partners WHERE lead_id = ? ORDER BY at DESC, rowid DESC LIMIT 1",
                    (str(lead_id),)).fetchone()
    return r[0] if r else None


def attach(df: pd.DataFrame, marks_db=None) -> pd.DataFrame:
    """Add referring_partner to a desk frame: the recorded name, "not recorded", or None for other forms. A
    partner_referral lead with no partner gets the gap added to its reason."""
    con = marks.connect(marks_db or marks.DB)
    try:
        rp = recorded(con)
    finally:
        con.close()
    q = duckdb.connect()
    try:
        q.register("d", df.assign(_rn=range(len(df))))
        q.register("rp", rp[["lead_id", "partner"]].astype(str) if len(rp) else
                   pd.DataFrame({"lead_id": pd.Series(dtype=str), "partner": pd.Series(dtype=str)}))
        out = q.execute("""SELECT d.* EXCLUDE (_rn) REPLACE (
                 CASE WHEN d.source_form = $form AND rp.partner IS NULL
                      THEN d.reason || '; referring partner not recorded: Jules adds it (required)' ELSE d.reason END AS reason),
               CASE WHEN d.source_form = $form THEN coalesce(rp.partner, $nr) END AS referring_partner
               FROM d LEFT JOIN rp ON rp.lead_id = d.lead_id ORDER BY d._rn""",
                        {"form": FORM, "nr": NOT_RECORDED}).df()
    finally:
        q.close()
    return out


PIPELINE_SQL = """
WITH l AS (SELECT lead_id, created_at, opportunity_id FROM sales.leads
           WHERE source_form = $form AND created_at >= CAST($since AS TIMESTAMP)),
p AS (SELECT l.*, coalesce(rp.partner, $nr) AS referring_partner FROM l LEFT JOIN rp USING (lead_id)),
o AS (SELECT p.*, op.stage, op.amount_arr FROM p LEFT JOIN sales.opportunities op USING (opportunity_id))
SELECT referring_partner, count(*) AS referrals,
       count(opportunity_id) AS opportunities,
       count(*) FILTER (WHERE opportunity_id IS NOT NULL AND stage NOT IN ('Closed won', 'Closed lost')) AS open_opportunities,
       coalesce(sum(amount_arr) FILTER (WHERE opportunity_id IS NOT NULL AND stage NOT IN ('Closed won', 'Closed lost')), 0)
         AS open_pipeline_arr,
       count(*) FILTER (WHERE stage = 'Closed won') AS won,
       coalesce(sum(amount_arr) FILTER (WHERE stage = 'Closed won'), 0) AS won_arr
FROM o GROUP BY 1
ORDER BY referring_partner = $nr, open_pipeline_arr DESC, referrals DESC, referring_partner"""


def pipeline(marks_db=None, since: str = "2000-01-01") -> pd.DataFrame:
    """Pipeline by referring partner, "not recorded" as its own group (last)."""
    con = marks.connect(marks_db or marks.DB)
    try:
        rp = recorded(con)[["lead_id", "partner"]]
    finally:
        con.close()
    db = rules.connect()
    try:
        db.register("rp", rp.astype(str) if len(rp) else
                    pd.DataFrame({"lead_id": pd.Series(dtype=str), "partner": pd.Series(dtype=str)}))
        return db.execute(PIPELINE_SQL, {"form": FORM, "nr": NOT_RECORDED, "since": since}).df()
    finally:
        db.close()


if __name__ == "__main__":
    print(pipeline().to_string(index=False))
