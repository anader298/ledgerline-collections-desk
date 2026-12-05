"""Monday renewal brief, one per account manager, plus the table the desk lane reads.

    .venv/bin/python -I tool/renewals/brief.py [--as-of 2026-10-31]

Writes build/out/renewals_desk.parquet (all managers) and
outbox/renewals/<as_of>_<manager>.md. Nothing is sent to anyone.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import risk  # noqa: E402

TOOL = HERE.parent
TABLE = TOOL / "build" / "out" / "renewals_desk.parquet"
BRIEFS = TOOL / "outbox" / "renewals"

# Rates from part2/EVAL_PART2.md (tool/renewals/replay.py, part2/sql/r08_replay_summary.sql).
WHY = {
    "red": "Under half the seats are in use. In the replay, 41% of red renewals churned.",
    "amber": "Half to 70% of seats in use. In the replay, 5% of amber renewals churned.",
    "green": "70% or more of seats in use. In the replay, no green renewal churned.",
    "unknown": "No usage data for last month, so the desk can't score it. Treat it as a check, not a green.",
}


def money(x) -> str:
    return f"${x:,.0f}"


def account_block(r: dict) -> str:
    lines = [f"### {r['customer_name']} ({r['plan']}, {money(r['arr'])} ARR), renews {r['renewal_date']:%d %b %Y}, in {int(r['days_to_renewal'])} days",
             f"**{r['band'].upper()}.** {WHY[r['band']]}"]
    if r["util"] is not None and not pd.isna(r["util"]):
        trend = ""
        if r["util_6m_ago"] is not None and not pd.isna(r["util_6m_ago"]):
            trend = f" (six months earlier: {r['util_6m_ago']:.0%})"
        lines.append(f"- Use in {r['usage_month']:%B}: {int(r['active_users'])} of {int(r['seats_licensed'])} seats active, {r['util']:.0%}{trend}.")
        unused = risk._unused(r)
        if unused:
            lines.append(f"- Not using: {', '.join(unused)}.")
    if r["overdue_n"]:
        lines.append(f"- From Collections Desk: {int(r['overdue_n'])} overdue invoice(s), {money(r['overdue_amt'])}, oldest {int(r['oldest_days'])} days. Check the Held view before the call: a payment may already be waiting to be matched.")
    if r["disputes_n"]:
        q = (r.get("last_dispute_quote") or "").strip().replace("\n", " ")[:160]
        inv = f" on {r['last_dispute_invoice']}" if r.get("last_dispute_invoice") else ""
        st = r.get("last_dispute_ticket_status") or "open"
        note = " Support marked the ticket solved, but the invoice is still unpaid, so it is not settled." if st == "solved" else ""
        lines.append(f"- Billing dispute{inv} (ticket {r.get('last_dispute_ticket')}, {st}): \"{q}\".{note}")
    if r.get("escalations_n"):
        lines.append(f"- Open escalation ticket {r.get('last_escalation_ticket')} (legal, chargeback or cancellation): Head of Support owns it.")
    if r["open_tickets"]:
        lines.append(f"- Open support tickets: {int(r['open_tickets'])}.")
    if r["nps_detractor"]:
        lines.append(f"- Gave an NPS score of {int(r['nps_min'])} in the past year.")
    lines.append(f"- **Next step:** {r['next_step']}")
    return "\n".join(lines)


def brief_for(df: pd.DataFrame, manager: str, as_of: dt.date) -> str:
    mine = df[df.account_manager == manager]
    counts = mine.band.value_counts()
    head = (f"# Renewals for {manager}, week of {as_of:%d %b %Y}\n\n"
            f"{len(mine)} renewals in the next 90 days, {money(mine.arr.sum())} ARR: "
            f"{counts.get('red', 0)} red, {counts.get('unknown', 0)} unknown, {counts.get('amber', 0)} amber, {counts.get('green', 0)} green. "
            "Red first, then by size. The desk suggests a step; you decide. It never contacts a customer.\n")
    act = mine[(mine.band.isin(["red", "unknown"])) | (mine.disputes_n > 0) | (mine.escalations_n > 0) | (mine.overdue_n > 0) | (mine.nps_detractor)]
    rest = mine.drop(act.index)
    body = "\n\n".join(account_block(r) for r in act.to_dict("records"))
    tail = ""
    if len(rest):
        tail = "\n\n## No action needed beyond the normal renewal\n\n" + "\n".join(
            f"- {r['customer_name']}: {r['band']}, {r['util']:.0%} use, {money(r['arr'])}, renews {r['renewal_date']:%d %b}. {r['next_step']}"
            for r in rest.to_dict("records"))
    return head + "\n" + body + tail + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=str(risk.AS_OF_DEFAULT))
    ap.add_argument("--horizon", type=int, default=90)
    a = ap.parse_args(argv)
    as_of = dt.date.fromisoformat(a.as_of)
    df = risk.desk(as_of, a.horizon)
    TABLE.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(TABLE)
    BRIEFS.mkdir(parents=True, exist_ok=True)
    for m in sorted(df.account_manager.dropna().unique()):
        p = BRIEFS / f"{as_of}_{m.replace(' ', '_')}.md"
        p.write_text(brief_for(df, m, as_of))
        print(p)
    print(df.groupby("band").agg(accounts=("customer_id", "count"), arr=("arr", "sum")).to_string())


if __name__ == "__main__":
    main()
