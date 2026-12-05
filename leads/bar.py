"""Pull-the-link bar (decision 8): when auto-booked links go back behind Jules.

Input: one row per auto-booked call
    call_id, booked_at, meeting_at (when the call is held), mark ('fit' | 'not_fit' | None), marked_at,
    mark_type (optional reason on a not-fit: 'student', 'vendor', 'existing_customer', 'competitor', 'spam', 'other')

At any moment t:
  * a call marked at or before t counts as its mark;
  * a call still unmarked unmarked_days after its MEETING counts as NOT-FIT (accepted, Maya 09:13): skipped marks
    trip the bar instead of hiding it. Renata gets that list daily (unmarked_list);
  * a not-fit with no type is treated as zero tolerance until the AE adds a type (fail-safe, REVIEW_J B3): it may be
    a booked student, vendor or existing customer, so it switches links off; it also goes on the "add a type" list;
  * links are OFF from the first moment any not-fit marked as a zero-tolerance type (or untyped) exists, or more than
    max_not_fit of the last `window` decided calls are not-fit.
  * after Renata turns links back on at `since`, the bar counts every call DECIDED (marked, or past its unmarked
    deadline) at or after `since`, whenever it was booked (REVIEW_J B2): a call booked before her "on" and marked
    student after it still trips the bar.
The bar is evaluated at every event (each mark, each unmarked deadline), so `first_trip` is the exact moment.
Once off, links stay off until Renata turns them back on (marks.py logs it). All counting is DuckDB SQL.
"""
from __future__ import annotations

import datetime as dt

import duckdb
import pandas as pd

COLS = ["call_id", "lead_id", "booked_at", "meeting_at", "mark", "marked_at", "mark_type"]

EVAL_SQL = """
WITH st0 AS (   -- each call's state at each evaluation time t, and when it was decided
  SELECT e.t, c.call_id, c.meeting_at, c.booked_at, c.mark_type,
    CASE WHEN c.mark IS NOT NULL AND c.marked_at <= e.t THEN c.mark
         WHEN c.meeting_at + to_days(CAST($unmarked_days AS INTEGER)) <= e.t THEN 'not_fit_unmarked' END state,
    CASE WHEN c.mark IS NOT NULL AND c.marked_at <= e.t THEN c.marked_at
         ELSE c.meeting_at + to_days(CAST($unmarked_days AS INTEGER)) END decided_at
  FROM times e JOIN calls c ON c.booked_at <= e.t),
st AS (SELECT * FROM st0 WHERE state IS NULL OR decided_at >= CAST($since AS TIMESTAMP)),
win AS (
  SELECT * FROM st WHERE state IS NOT NULL
  QUALIFY row_number() OVER (PARTITION BY t ORDER BY meeting_at DESC, call_id DESC) <= $window),
w AS (SELECT t, count(*) decided_in_window, count(*) FILTER (WHERE state IN ('not_fit', 'not_fit_unmarked')) not_fit_in_window
      FROM win GROUP BY 1),
z AS (SELECT t, count(*) FILTER (WHERE state = 'not_fit_unmarked') unmarked_counted_not_fit,
             count(*) FILTER (WHERE state = 'not_fit' AND (mark_type IS NULL OR list_contains($zero, mark_type))) zero_tolerance_hits,
             count(*) FILTER (WHERE state = 'not_fit' AND list_contains($zero, mark_type)) zero_typed,
             count(*) FILTER (WHERE state = 'not_fit' AND mark_type IS NULL) not_fit_without_type
      FROM st GROUP BY 1)
SELECT times.t, coalesce(decided_in_window, 0) decided_in_window, coalesce(not_fit_in_window, 0) not_fit_in_window,
  coalesce(unmarked_counted_not_fit, 0) unmarked_counted_not_fit, coalesce(zero_tolerance_hits, 0) zero_tolerance_hits,
  coalesce(not_fit_without_type, 0) not_fit_without_type,
  coalesce(zero_tolerance_hits, 0) > 0 OR coalesce(not_fit_in_window, 0) > $max_not_fit tripped,
  CASE WHEN zero_typed > 0 THEN 'zero tolerance: a student, vendor or existing customer was booked'
       WHEN zero_tolerance_hits > 0 THEN 'zero tolerance: a not-fit with no type counts as a student, vendor or existing customer until the AE adds a type'
       WHEN not_fit_in_window > $max_not_fit THEN 'more than ' || CAST($max_not_fit AS VARCHAR) || ' not-fit in the last ' || CAST($window AS VARCHAR) || ' calls'
  END trip_reason
FROM times LEFT JOIN w USING (t) LEFT JOIN z USING (t) ORDER BY times.t
"""

EVENTS_SQL = """
SELECT DISTINCT t FROM (
  SELECT marked_at t FROM calls WHERE marked_at IS NOT NULL
  UNION ALL SELECT meeting_at + to_days(CAST($unmarked_days AS INTEGER)) FROM calls
  UNION ALL SELECT CAST($until AS TIMESTAMP))
WHERE t >= CAST($since AS TIMESTAMP) AND t <= CAST($until AS TIMESTAMP)
"""


def frame(calls) -> pd.DataFrame:
    """Calls as a DataFrame: accepts a DataFrame, dicts, or 7-tuples in COLS order."""
    df = calls.copy() if isinstance(calls, pd.DataFrame) else pd.DataFrame(list(calls), columns=COLS)
    for c in COLS:
        if c not in df:
            df[c] = None
    df = df[COLS].copy()
    for c in ("booked_at", "meeting_at", "marked_at"):
        df[c] = pd.to_datetime(df[c])
    df["meeting_at"] = df.meeting_at.fillna(df.booked_at)
    for c in ("mark", "mark_type", "lead_id"):
        df[c] = df[c].astype("object").where(df[c].notna(), None)
    return df


EPOCH = "1970-01-01 00:00:00"


def _params(bar: dict, since=None) -> dict:
    return {"window": int(bar["window"]), "max_not_fit": int(bar["max_not_fit"]),
            "unmarked_days": int(bar["unmarked_days"]), "zero": list(bar["zero_tolerance"]),
            "since": str(pd.Timestamp(since)) if since is not None else EPOCH}


def _eval(calls, times: pd.DataFrame, bar: dict, since=None) -> pd.DataFrame:
    q = duckdb.connect()
    q.register("calls", frame(calls))
    q.register("times", times)
    out = q.execute(EVAL_SQL, _params(bar, since)).df()
    q.close()
    return out


def daily(calls, start, end, bar: dict) -> pd.DataFrame:
    """One row per day, evaluated at 23:59:59: window counts, tripped, and links_on (off from the first trip on)."""
    days = pd.date_range(str(start), str(end), freq="D")
    times = pd.DataFrame({"t": days + pd.Timedelta(hours=23, minutes=59, seconds=59)})
    df = _eval(calls, times, bar)
    df.insert(0, "d", df.t.dt.date)
    df["links_on"] = ~df.tripped.cummax()
    return df.drop(columns="t")


def snapshot(calls, t, bar: dict, since=None) -> dict:
    """The bar's counts at one moment (the tab's panel uses this, so the panel and the bar never disagree)."""
    return _eval(calls, pd.DataFrame({"t": [pd.Timestamp(t)]}), bar, since).iloc[0].to_dict()


def first_trip(calls, since, until, bar: dict) -> tuple[pd.Timestamp | None, str | None]:
    """The exact moment links go off and why, checked at every mark and every unmarked deadline in [since, until].
    Only calls decided at or after `since` count (Renata's "on" restarts the window by decision time)."""
    q = duckdb.connect()
    q.register("calls", frame(calls))
    times = q.execute(EVENTS_SQL, {"unmarked_days": int(bar["unmarked_days"]), "since": str(since), "until": str(until)}).df()
    q.close()
    if times.empty:
        return None, None
    ev = _eval(calls, times, bar, since)
    t = ev[ev.tripped]
    if t.empty:
        return None, None
    return pd.Timestamp(t.iloc[0].t), t.iloc[0].trip_reason


def off_since(calls, start, end, bar: dict) -> tuple[dt.date | None, str | None]:
    """The first day links go off and why, or (None, None) if the bar held."""
    t, why = first_trip(calls, f"{start} 00:00:00", f"{end} 23:59:59", bar)
    return (t.date(), why) if t is not None else (None, None)


def unmarked_list(calls, as_of, bar: dict) -> pd.DataFrame:
    """Renata's daily list: calls still unmarked past the deadline (meeting + unmarked_days) by the end of `as_of`."""
    q = duckdb.connect()
    q.register("calls", frame(calls))
    df = q.execute("""SELECT call_id, lead_id, meeting_at FROM calls
        WHERE (mark IS NULL OR CAST(marked_at AS DATE) > CAST($d AS DATE))
          AND meeting_at + to_days(CAST($n AS INTEGER)) < CAST(CAST($d AS DATE) AS TIMESTAMP) + INTERVAL 1 DAY
        ORDER BY meeting_at""", {"d": str(as_of), "n": int(bar["unmarked_days"])}).df()
    q.close()
    return df


def proven(calls, at, bar: dict, since=None) -> dict:
    """Has the bar held long enough to take Jules's click off? Only MARKED calls count: at least `window` (20) calls
    marked fit or not-fit at or before `at`, since Renata last turned links on, with the bar on. Elapsed calendar time
    never counts, an unmarked call that passed its deadline is not a mark, and a mark made before the meeting is not
    a judgement of the call (REVIEW_K M6; marks.mark refuses one too)."""
    q = duckdb.connect()
    q.register("calls", frame(calls))
    n = q.execute("""SELECT count(*) FROM calls WHERE mark IS NOT NULL AND marked_at <= CAST($at AS TIMESTAMP)
                     AND marked_at >= CAST($since AS TIMESTAMP) AND marked_at >= meeting_at""",
                  {"at": str(pd.Timestamp(at)), "since": str(pd.Timestamp(since)) if since is not None else EPOCH}).fetchone()[0]
    q.close()
    return {"proven": int(n) >= int(bar["window"]), "marked": int(n), "needed": int(bar["window"])}


def needs_type(calls) -> pd.DataFrame:
    """Not-fit marks with no type: the AE is asked for one. Until then each counts as zero tolerance."""
    q = duckdb.connect()
    q.register("calls", frame(calls))
    df = q.execute("SELECT call_id, lead_id, marked_at FROM calls WHERE mark = 'not_fit' AND mark_type IS NULL ORDER BY marked_at").df()
    q.close()
    return df
