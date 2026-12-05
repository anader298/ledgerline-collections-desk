"""Replay the Renewal Desk on every month end and score it against what happened.

For each month end from 2025-06-30 to 2026-08-31 (in practice the last morning
that can be scored is 2026-05-31), run risk.renewals_due(as_of)
exactly as the desk would that morning (no look-ahead). Each renewal (customer,
term end) is scored once, the first morning it appears; renewals first seen
less than 60 days out (the first morning only) are dropped, so every score is 60 to 90 days ahead.
Outcome: the customer churned between term_end - 31 and term_end + 62 days.
Only renewals whose outcome window closes by 2026-10-31 (the end of the data)
are scored. Writes part2/EVAL_PART2.md and build/out/renewals_replay.parquet.

    .venv/bin/python -I tool/renewals/replay.py
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import risk  # noqa: E402

TOOL = HERE.parent
OUT = TOOL / "build" / "out" / "renewals_replay.parquet"
REPORT = TOOL.parent / "part2" / "EVAL_PART2.md"
DATA_END = dt.date(2026, 10, 31)


def month_ends(start: dt.date, end: dt.date):
    d = start
    while d <= end:
        yield d
        nxt = (d.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        d = (nxt + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)


def run() -> pd.DataFrame:
    con = risk.connect()
    frames = [risk.renewals_due(a, 90, con) for a in month_ends(dt.date(2025, 6, 30), dt.date(2026, 8, 31))]
    q = duckdb.connect()
    q.register("seen", pd.concat(frames, ignore_index=True))
    q.register("cust", con.execute("SELECT customer_id, status, churn_date, churn_reason FROM raw.customers_customers").df())
    con.close()
    df = q.execute("""
      WITH first AS (SELECT * FROM seen QUALIFY row_number() OVER (PARTITION BY customer_id, renewal_date ORDER BY as_of) = 1)
      SELECT f.*, c.churn_reason,
        (c.status = 'churned' AND CAST(c.churn_date AS DATE) BETWEEN CAST(f.renewal_date AS DATE) - 31 AND CAST(f.renewal_date AS DATE) + 62) AS churned
      FROM first f JOIN cust c USING (customer_id)
      WHERE CAST(f.renewal_date AS DATE) + 62 <= DATE '2026-10-31' AND f.days_to_renewal >= 60""").df()
    q.close()
    return df


SUMMARY_SQL = """
SELECT band, count(*) renewals, count(*) FILTER (WHERE churned) churned,
  round(100.0*count(*) FILTER (WHERE churned)/count(*),1) churn_pct,
  sum(arr) arr, coalesce(sum(arr) FILTER (WHERE churned),0) arr_lost,
  round(100.0*coalesce(sum(arr) FILTER (WHERE churned),0)/sum(sum(arr) FILTER (WHERE churned)) OVER (),1) share_of_arr_lost
FROM r GROUP BY 1 ORDER BY CASE band WHEN 'red' THEN 0 WHEN 'unknown' THEN 1 WHEN 'amber' THEN 2 ELSE 3 END
"""
MISSES_SQL = """
SELECT customer_name, plan, band, util, arr, renewal_date, as_of AS seen_on, churn_reason
FROM r WHERE churned AND band <> 'red' ORDER BY arr DESC
"""
HEADLINE_SQL = """
SELECT count(*) renewals, count(*) FILTER (WHERE churned) churned,
  count(*) FILTER (WHERE churned AND band='red') caught_red,
  coalesce(sum(arr) FILTER (WHERE churned),0) arr_lost,
  coalesce(sum(arr) FILTER (WHERE churned AND band='red'),0) arr_caught,
  count(*) FILTER (WHERE band='red') flagged_red,
  count(*) FILTER (WHERE band='red' AND NOT churned) red_renewed,
  min(as_of) first_morning, max(as_of) last_morning
FROM r
"""

# The 10-point usage fall (risk.FALL_POINTS), with its caveat (review I, M7): picked on these same reds
FALL_SQL = """
SELECT count(*) FILTER (WHERE band = 'red') AS red,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt IS NULL) AS red_no_history,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt) AS red_fell,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt AND churned) AS red_fell_churned,
       count(*) FILTER (WHERE band = 'red' AND churned AND fell_10pt IS NOT NULL AND NOT fell_10pt) AS red_churned_no_fall,
       count(*) FILTER (WHERE band = 'amber' AND fell_10pt) AS amber_fell,
       count(*) FILTER (WHERE band = 'amber' AND fell_10pt AND churned) AS amber_fell_churned,
       count(*) FILTER (WHERE band = 'green' AND fell_10pt) AS green_fell,
       count(*) FILTER (WHERE band = 'green' AND fell_10pt AND churned) AS green_fell_churned
FROM r
"""


def fall_caveat(f) -> str:
    """One paragraph, every number from FALL_SQL. Never show the red result without it."""
    return (f"In-sample, not a forecast: the 10-point rule was picked from candidate rules "
            f"(part2/sql/r10_false_alarms.sql) on these same {int(f['red'])} reds. "
            f"{int(f['red_no_history'])} of them have no usage three months earlier (the first mornings), so it "
            f"could not be checked there, and {int(f['red_churned_no_fall'])} reds with history churned without the "
            f"fall. Among reds with history, {int(f['red_fell'])} fell 10+ points and "
            f"{int(f['red_fell_churned'])} churned. Outside red the flag is weak: {int(f['amber_fell_churned'])} of "
            f"{int(f['amber_fell'])} ambers that fell churned, and {int(f['green_fell_churned'])} of "
            f"{int(f['green_fell'])} greens.")


def md(df: pd.DataFrame) -> str:
    """Markdown table without the optional tabulate dependency."""
    def cell(v):
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return ""
        if hasattr(v, "strftime"):
            return v.strftime("%Y-%m-%d")
        if isinstance(v, float) and v.is_integer():
            return f"{int(v):,}"
        if isinstance(v, int) and not isinstance(v, bool):
            return f"{v:,}"
        return str(v)
    cols = list(df.columns)
    rows = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    rows += ["| " + " | ".join(cell(v) for v in r) + " |" for r in df.itertuples(index=False)]
    return "\n".join(rows)


def report(r: pd.DataFrame) -> str:
    q = duckdb.connect(); q.register("r", r)
    s, m, h = (q.execute(x).df() for x in (SUMMARY_SQL, MISSES_SQL, HEADLINE_SQL))
    f = q.execute(FALL_SQL).df().iloc[0] if "fell_10pt" in r.columns else None
    q.close()
    h0 = h.iloc[0]
    return f"""# Renewal Desk: replay on real records

Generated by `tool/renewals/replay.py`. Every month end from {h0.first_morning:%Y-%m-%d} to {h0.last_morning:%Y-%m-%d}, the desk was run as that morning (last complete usage month, tickets and NPS dated on or before it). Each renewal is scored once, the first morning it shows up; renewals first seen under 60 days out (only possible on the first morning) are left out, so every score is 60 to 90 days ahead. A renewal counts as churned if the customer left between 31 days before and 62 days after the term end. Only renewals whose outcome is known by 31 Oct 2026 are scored.

Bands: red = under {risk.RED_BELOW:.0%} of seats active, amber = {risk.RED_BELOW:.0%} to {risk.AMBER_BELOW:.0%}, green = {risk.AMBER_BELOW:.0%} and up, unknown = no usage row for that month.

## Headline

{int(h0.renewals)} renewals scored; {int(h0.churned)} churned (${int(h0.arr_lost):,} ARR). The desk had **{int(h0.caught_red)} of them in red** 60 to 90 days ahead (${int(h0.arr_caught):,}). It flagged {int(h0.flagged_red)} renewals red in total; {int(h0.red_renewed)} of those renewed anyway (the price of the warning: an account manager call that turned out not to be needed).

{md(s)}

## The 10-point usage fall (a second signal inside red)

{fall_caveat(f) if f is not None else "Not computed."}

## Misses: churned but not red

{md(m) if len(m) else "None."}

## Limits

- Usage starts May 2025, so the replay starts June 2025.
- Seat use cannot tell cause from effect: a customer that has already decided to leave also stops logging in. The flag gives 60 to 90 days, not a guarantee the account can be saved.
- No historical red/amber/green sheet exists, so the comparison with the account managers' gut call rests on the process doc's statement that most churned customers were marked green.
- Account manager is the 31 Oct 2026 value, carried back.
"""


def main(argv=None):
    import argparse  # noqa: PLC0415
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-report", action="store_true",
                    help="only write build/out/renewals_replay.parquet (run.sh on a fresh clone; the app reads it)")
    a = ap.parse_args(argv)
    r = run()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    r.to_parquet(OUT)
    if a.no_report:
        print(OUT)
        return
    REPORT.write_text(report(r))
    print(REPORT.read_text())


if __name__ == "__main__":
    main()
