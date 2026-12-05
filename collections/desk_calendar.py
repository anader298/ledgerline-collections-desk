"""Who runs the desk on a day, and which days are working days (dispute handoff and re-watch, Maya 4 Dec 2026).

    owner_on(d, cfg)         config desk_owner, changed by the dated desk_owner_schedule (latest entry on or before d)
    owner_changes(cfg)       every dated change of desk owner, with whether it is a return (the new owner ran the
                             desk before: Priya after her leave), which is what starts a re-watch
    is_working_day(d, cfg)   Monday to Friday and not in config desk_holidays; with holiday_weeks=True the weeks in
                             graduation_excluded_weeks (21 and 28 Dec 2026) are not working days either, so a re-watch
                             does not finish in a week Maya said should not count

Pure date logic, no numbers shown on a screen come from here.
"""
from __future__ import annotations

import datetime as dt


def _d(x) -> dt.date:
    return x if isinstance(x, dt.date) and not isinstance(x, dt.datetime) else dt.date.fromisoformat(str(x)[:10])


def schedule(cfg: dict | None) -> list[tuple[dt.date, str]]:
    """The dated entries of desk_owner_schedule, oldest first."""
    out = []
    for e in (cfg or {}).get("desk_owner_schedule") or []:
        if e and e.get("from") and e.get("name"):
            out.append((_d(e["from"]), str(e["name"]).strip()))
    return sorted(out)


def first_owner(cfg: dict | None) -> str:
    return str((cfg or {}).get("desk_owner") or "Marcus Bell").strip()


def owner_on(d, cfg: dict | None) -> str:
    """The desk owner on day d: the latest schedule entry on or before d; before the first one, desk_owner."""
    d = _d(d)
    name = first_owner(cfg)
    for f, n in schedule(cfg):
        if f <= d:
            name = n
    return name


def owner_changes(cfg: dict | None) -> list[dict]:
    """Every change of owner in the schedule: {on, from_owner, to_owner, is_return}. An entry naming the owner already
    in charge is not a change. is_return: the new owner ran the desk before (desk_owner or an earlier entry)."""
    out, cur, seen = [], first_owner(cfg), {first_owner(cfg).lower()}
    for f, n in schedule(cfg):
        if n.lower() == cur.lower():
            continue
        out.append({"on": f, "from_owner": cur, "to_owner": n, "is_return": n.lower() in seen})
        seen.add(n.lower())
        cur = n
    return out


def holidays(cfg: dict | None) -> set[dt.date]:
    return {_d(x) for x in (cfg or {}).get("desk_holidays") or []}


def holiday_weeks(cfg: dict | None) -> set[dt.date]:
    out = set()
    for w in (cfg or {}).get("graduation_excluded_weeks") or []:
        w = _d(w)
        out.add(w - dt.timedelta(days=w.weekday()))
    return out


def is_working_day(d, cfg: dict | None, holiday_weeks_off: bool = False) -> bool:
    d = _d(d)
    if d.weekday() >= 5 or d in holidays(cfg):
        return False
    return not (holiday_weeks_off and (d - dt.timedelta(days=d.weekday())) in holiday_weeks(cfg))


def next_working_day(d, cfg: dict | None, holiday_weeks_off: bool = False) -> dt.date:
    """The first working day after d."""
    d = _d(d) + dt.timedelta(days=1)
    while not is_working_day(d, cfg, holiday_weeks_off):
        d += dt.timedelta(days=1)
    return d


def nth_working_day(start, n: int, cfg: dict | None, holiday_weeks_off: bool = False) -> dt.date:
    """The n-th working day counting start as day 1 when it is a working day (else the next working day is day 1)."""
    d = _d(start)
    if not is_working_day(d, cfg, holiday_weeks_off):
        d = next_working_day(d, cfg, holiday_weeks_off)
    for _ in range(n - 1):
        d = next_working_day(d, cfg, holiday_weeks_off)
    return d
