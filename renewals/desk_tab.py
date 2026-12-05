"""Data for the read-only Renewals (pilot) tab in the Collections Desk app.

Pilot (COO, 2026-12-04): held back from account managers until collections runs cleanly; Dana's view only,
behind config renewals_tab_enabled. The tab sends and changes nothing; ensure() writes the two build files (and
brief.main its local briefs in outbox/renewals/, which nothing sends).

Every number is a DuckDB query over build/out/renewals_desk.parquet (renewals/brief.py) and
build/out/renewals_replay.parquet (renewals/replay.py); run.sh builds both on a fresh clone.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import brief  # noqa: E402
import replay  # noqa: E402
import risk  # noqa: E402

DESK = brief.TABLE
REPLAY = replay.OUT

REPLAY_SQL = """
SELECT count(*) FILTER (WHERE churned) AS churned,
       count(*) FILTER (WHERE churned AND band = 'red') AS churned_caught_red,
       count(*) FILTER (WHERE band = 'green') AS green,
       count(*) FILTER (WHERE band = 'green' AND churned) AS green_churned,
       count(*) FILTER (WHERE band = 'red') AS red_flags,
       count(*) FILTER (WHERE band = 'red' AND NOT churned) AS red_renewed,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt IS NOT NULL) AS red_with_3m_history,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt) AS fell_10pt_flagged,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt AND churned) AS fell_10pt_churned,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt AND NOT churned) AS fell_10pt_false_alarms,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt IS NULL) AS red_no_history,
       count(*) FILTER (WHERE band = 'red' AND churned AND fell_10pt IS NOT NULL AND NOT fell_10pt) AS red_churned_no_fall,
       count(*) FILTER (WHERE band = 'amber' AND fell_10pt) AS amber_fell,
       count(*) FILTER (WHERE band = 'amber' AND fell_10pt AND churned) AS amber_fell_churned,
       count(*) FILTER (WHERE band = 'green' AND fell_10pt) AS green_fell,
       count(*) FILTER (WHERE band = 'green' AND fell_10pt AND churned) AS green_fell_churned,
       count(*) FILTER (WHERE band = 'red') AS red,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt) AS red_fell,
       count(*) FILTER (WHERE band = 'red' AND fell_10pt AND churned) AS red_fell_churned,
       min(as_of) AS first_morning, max(as_of) AS last_morning
FROM r
"""

DESK_SQL = """
SELECT customer_name, account_manager, band, renewal_date, days_to_renewal, arr, seats_licensed, active_users, util,
       util_3m_ago, fell_10pt, overdue_n, overdue_amt, disputes_n, escalations_n, open_tickets, next_step
FROM d
WHERE ($am IS NULL OR account_manager = $am)
ORDER BY CASE band WHEN 'red' THEN 0 WHEN 'unknown' THEN 1 WHEN 'amber' THEN 2 ELSE 3 END, arr DESC
"""


def desk(as_of) -> tuple[pd.DataFrame, str]:
    """(table, source). The built file when it was built for this as_of, else risk.desk run live (same code)."""
    as_of = dt.date.fromisoformat(str(as_of))
    if DESK.exists():
        d = pd.read_parquet(DESK)
        if len(d) and "fell_10pt" in d.columns and pd.Timestamp(d.as_of.iloc[0]).date() == as_of:
            return d, f"build/out/{DESK.name}"
    return risk.desk(as_of), f"live renewals/risk.desk({as_of})"


def rows(d: pd.DataFrame, account_manager: str | None = None) -> pd.DataFrame:
    """Renewals in the next 90 days, red first, then ARR; optional account manager filter."""
    c = duckdb.connect()
    try:
        c.register("d", d)
        return c.execute(DESK_SQL, dict(am=account_manager)).df()
    finally:
        c.close()


def managers(d: pd.DataFrame) -> list[str]:
    c = duckdb.connect()
    try:
        c.register("d", d)
        return list(c.execute("SELECT DISTINCT account_manager FROM d WHERE account_manager IS NOT NULL "
                              "ORDER BY 1").df().account_manager)
    finally:
        c.close()


def band_counts(d: pd.DataFrame) -> pd.DataFrame:
    c = duckdb.connect()
    try:
        c.register("d", d)
        return c.execute("""SELECT band, count(*) AS renewals, sum(arr) AS arr,
                                   count(*) FILTER (WHERE fell_10pt) AS fell_10pt
                            FROM d GROUP BY 1
                            ORDER BY CASE band WHEN 'red' THEN 0 WHEN 'unknown' THEN 1 WHEN 'amber' THEN 2 ELSE 3 END""").df()
    finally:
        c.close()


def replay_box() -> tuple[dict | None, str]:
    """The replay numbers (28 of 35 churned caught, 0 of 166 green churned, 41 of 69 flags renewed, and the
    10-point signal) read from build/out/renewals_replay.parquet. None if it has not been built."""
    if not REPLAY.exists():
        return None, f"build/out/{REPLAY.name} missing: run renewals/replay.py --no-report"
    r = pd.read_parquet(REPLAY)
    if "fell_10pt" not in r.columns:
        return None, f"build/out/{REPLAY.name} predates the 10-point signal: run renewals/replay.py --no-report"
    c = duckdb.connect()
    try:
        c.register("r", r)
        return c.execute(REPLAY_SQL).df().iloc[0].to_dict(), f"build/out/{REPLAY.name}"
    finally:
        c.close()


def ensure(as_of) -> list[str]:
    """Build what the tab reads if it is missing or predates the 10-point signal (run.sh calls this, so a fresh
    clone shows the tab): renewals/brief.py --as-of <as_of> and renewals/replay.py --no-report."""
    done = []
    ok = DESK.exists() and "fell_10pt" in pd.read_parquet(DESK).columns
    if not ok:
        brief.main(["--as-of", str(as_of)])
        done.append(str(DESK))
    ok = REPLAY.exists() and "fell_10pt" in pd.read_parquet(REPLAY).columns
    if not ok:
        replay.main(["--no-report"])
        done.append(str(REPLAY))
    return done


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--as-of", default=str(risk.AS_OF_DEFAULT))
    a = ap.parse_args()
    for x in ensure(a.as_of):
        print(f"built {x}")
