"""Measured time on the desk (v2, 10 Dec 2026; reviewer feedback: "the 23 to 2.05 hours figure rests on assumed
minutes per item").

The person running the queue presses Start when they begin and Stop when they finish. Each stopped session is one
line in state/time_log.jsonl: who, start, end, minutes, and how many queue actions they logged in between (from the
action log). Minutes per item then comes from real sessions, replacing the assumed minutes in the 1.62 h a week
estimate once there are enough of them.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG = HERE.parent / "state" / "time_log.jsonl"
NOT_ITEMS = ("signed_in", "signed_out")


def _rows() -> list[dict]:
    try:
        return [json.loads(l) for l in LOG.read_text().splitlines() if l.strip()]
    except FileNotFoundError:
        return []


def items_between(actions, user: str, start: str, end: str) -> int:
    """Queue actions `user` logged from start to end (ISO wall-clock times, the action log's logged_at)."""
    if actions is None or not len(actions):
        return 0
    a = actions[(actions.user == user) & (~actions.action.isin(NOT_ITEMS))]
    return int(((a.logged_at >= start) & (a.logged_at <= end)).sum())


def stop(user: str, start: str, actions, now: dt.datetime | None = None) -> dict:
    end = (now or dt.datetime.now()).isoformat(timespec="seconds")
    minutes = round((dt.datetime.fromisoformat(end) - dt.datetime.fromisoformat(start)).total_seconds() / 60, 1)
    row = {"user": user, "start": start, "end": end, "minutes": minutes,
           "items": items_between(actions, user, start, end)}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps(row) + "\n")
    return row


def summary(days: int = 7, now: dt.datetime | None = None) -> dict:
    """Totals for the last `days` days across everyone: sessions, minutes, items, minutes per item (None if no items)."""
    since = ((now or dt.datetime.now()) - dt.timedelta(days=days)).isoformat(timespec="seconds")
    rs = [r for r in _rows() if r["start"] >= since]
    mins = sum(r["minutes"] for r in rs)
    items = sum(r["items"] for r in rs)
    return {"sessions": len(rs), "minutes": round(mins, 1), "items": items,
            "per_item": round(mins / items, 1) if items else None}
