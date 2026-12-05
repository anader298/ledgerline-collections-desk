"""Re-watch when the desk owner returns (Maya, 4 Dec 2026, MAYA_LOG 08:53 to 08:54; monday_brief_detail.md).

Owner returns. When config desk_owner_schedule hands the desk back to someone who ran it before (Priya Nair after her
leave), every template that was on auto-send the day before goes back on the returning owner's click until the later
of config rewatch_working_days (5) working days and config rewatch_min_sends (1) send of that template. Working days
are Monday to Friday, not a desk holiday (config desk_holidays) and not a holiday week (graduation_excluded_weeks: a
quiet Christmas week cannot hand back a template nobody watched). Sends are read from the action log through
graduation.sends, from the day of the return up to yesterday (today's clicks are still waiting for the release); a
send in a holiday week counts as seen, but the holiday week's days do not count towards the 5.
  * Sent unchanged: once the window is over the template comes off the click again and keeps its graduation count. With
    config rewatch_needs_dana_signoff (true; the brief: "comes off again with Dana's sign-off") it waits for Dana's
    click first (rewatch_signed_off).
  * Edited: it stays on the click and starts a fresh count (4 clean weeks AND 30 clean sends, then Dana's sign-off):
    the next morning check logs auto_reverted by "system (re-watch)", which restarts the graduation run.
  * The window ends at Dana's sign-off (or, with rewatch_needs_dana_signoff false, at its end date). An edit after
    that is an ordinary edit, not a re-watch edit: it does not revert the template (REVIEW_K M4).
  * Desk-wide automatic mode (Dana's supervised switch off, desk_wide=True): there are no per-template auto_on rows,
    so every template in config graduation_templates counts as graduated for the re-watch and every one of its sends
    waits for the returning owner's click until Dana signs it off; an edited one waits for her sign-off too, since
    desk-wide mode keeps no per-template count to restart (REVIEW_K M5).

Cover by a backup (Ravi Quill). He re-watches only the first day's sends, and only if he has not run the desk in
config rewatch_cover_gap_days (60) days: on that day, and that day only, every graduated template waits for his click.
His first page load that day logs rewatch_cover (item rewatch:cover:<day>), which is what the release reads.

Counts of sends come from graduation.sends (DuckDB over the action log); the working-day arithmetic is date logic on
config dates (desk_calendar).
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import desk_calendar  # noqa: E402
import graduation  # noqa: E402

REVERT_USER = "system (re-watch)"
SIGNOFF = "rewatch_signed_off"
COVER = "rewatch_cover"
KEY = "rewatch:"
COLS = ["template_id", "returned_on", "owner", "from_owner", "start", "day5", "first_send", "ends", "working_day",
        "sends_seen", "edits", "first_edit_invoice", "first_edit_d", "signed_off", "state", "on_click", "status"]


def settings(cfg: dict | None) -> dict:
    cfg = cfg or {}
    return {"days": int(cfg.get("rewatch_working_days", 5)), "min_sends": int(cfg.get("rewatch_min_sends", 1)),
            "gap": int(cfg.get("rewatch_cover_gap_days", 60)),
            "signoff": bool(cfg.get("rewatch_needs_dana_signoff", True))}


def latest_return(as_of, cfg: dict | None) -> dict | None:
    """The last owner change on or before as_of, if it was a return (None when the last change was not one)."""
    as_of = desk_calendar._d(as_of)
    past = [c for c in desk_calendar.owner_changes(cfg) if c["on"] <= as_of]
    return past[-1] if past and past[-1]["is_return"] else None


def _working_days_between(a: dt.date, b: dt.date, cfg) -> int:
    """Working days (holiday weeks off) from a to b, both included."""
    n, d = 0, a
    while d <= b:
        n += desk_calendar.is_working_day(d, cfg, holiday_weeks_off=True)
        d += dt.timedelta(days=1)
    return n


def windows(as_of, alog: pd.DataFrame | None, cfg: dict | None, desk_wide: bool = False) -> pd.DataFrame:
    """One row per template in the re-watch of the latest return (empty when there is none). desk_wide: Dana's
    desk-wide automatic mode is on (supervised off), so every eligible template counts as graduated."""
    as_of = desk_calendar._d(as_of)
    ret = latest_return(as_of, cfg)
    if not ret:
        return pd.DataFrame(columns=COLS)
    s = settings(cfg)
    st_before = graduation.state(ret["on"] - dt.timedelta(days=1), alog)
    if desk_wide:
        grads = list(graduation.eligible_templates(cfg))
    else:
        grads = [t for t in (st_before[st_before.last_action == "auto_on"].template_id.tolist() if len(st_before) else [])
                 if t in graduation.eligible_templates(cfg)]
    if not grads:
        return pd.DataFrame(columns=COLS)
    start = desk_calendar.nth_working_day(ret["on"], 1, cfg, holiday_weeks_off=True)
    day5 = desk_calendar.nth_working_day(ret["on"], s["days"], cfg, holiday_weeks_off=True)
    snd = graduation.sends(as_of, alog)
    a = graduation._alog(alog)
    st_now = graduation.state(as_of, alog)
    m = duckdb.connect()
    try:
        m.register("snd", snd)
        m.register("a", a)
        m.register("st", st_now)
        m.register("t", pd.DataFrame({"template_id": grads}))
        rows = m.execute("""
            SELECT t.template_id,
                   count(s.d) FILTER (WHERE s.is_clean OR s.is_edit) AS sends_seen,
                   count(s.d) FILTER (WHERE s.is_edit) AS edits,
                   min(s.d) FILTER (WHERE s.is_clean OR s.is_edit) AS first_send,
                   arg_min(s.invoice_id, s.d) FILTER (WHERE s.is_edit) AS first_edit_invoice,
                   min(s.d) FILTER (WHERE s.is_edit) AS first_edit_d,
                   (SELECT count(*) FROM a WHERE a.action = $signoff AND a.item_key = $key || t.template_id || ':' || $start
                      AND CAST(CAST(a.ts AS TIMESTAMP) AS DATE) <= $d) > 0 AS signed_off,
                   (SELECT min(CAST(CAST(a.ts AS TIMESTAMP) AS DATE)) FROM a WHERE a.action = $signoff
                      AND a.item_key = $key || t.template_id || ':' || $start
                      AND CAST(CAST(a.ts AS TIMESTAMP) AS DATE) <= $d) AS signed_off_on,
                   coalesce((SELECT last_action FROM st WHERE st.template_id = t.template_id), '') AS last_action,
                   (SELECT last_d FROM st WHERE st.template_id = t.template_id) AS last_d
            FROM t LEFT JOIN snd s ON s.template_id = t.template_id AND s.d >= $ret_on AND s.d < $d
            GROUP BY t.template_id ORDER BY t.template_id""",
                         dict(start=start, ret_on=ret["on"], d=as_of, signoff=SIGNOFF, key=KEY)).df()
    finally:
        m.close()
    out = []
    for r in rows.itertuples():
        first_send = pd.Timestamp(r.first_send).date() if pd.notna(r.first_send) else None
        ends = max(day5, first_send) if first_send and int(r.sends_seen) >= s["min_sends"] else None
        wd = _working_days_between(start, as_of, cfg) if as_of >= start else 0
        last_d = pd.Timestamp(r.last_d).date() if pd.notna(r.last_d) else None
        # REVIEW_K M4: only an edit inside the window counts; the window ends at Dana's sign-off (or at `ends` when no
        # sign-off is needed). An edit after it is an ordinary edit and reverts nothing.
        signed_on = pd.Timestamp(r.signed_off_on).date() if pd.notna(r.signed_off_on) else None
        first_edit = pd.Timestamp(r.first_edit_d).date() if pd.notna(r.first_edit_d) else None
        if not int(r.edits) or first_edit is None:
            edited = False
        elif signed_on:
            edited = first_edit < signed_on          # sends on the sign-off day go at the release, after her click
        elif not s["signoff"] and ends is not None:
            edited = first_edit <= ends
        else:
            edited = True
        edits = int(r.edits) if edited else 0
        auto = desk_wide or r.last_action == "auto_on"
        if edited and desk_wide:
            # no per-template count in desk-wide mode: an edited template waits on the click for Dana's sign-off
            state = ("watching" if ends is None or as_of <= ends else
                     "done" if bool(r.signed_off) else "waiting for Dana")
        elif edited and r.last_action == "auto_on" and last_d and last_d > first_edit:
            state = "done"          # edited, then earned a fresh count and Dana's sign-off again
        elif edited:
            state = "edited"
        elif not auto:
            state = "not on auto-send"
        elif ends is None or as_of <= ends:
            state = "watching"
        elif s["signoff"] and not bool(r.signed_off):
            state = "waiting for Dana"
        else:
            state = "done"
        on_click = state in ("watching", "waiting for Dana", "edited")
        name = r.template_id.replace("_", " ")
        if state == "watching":
            status = (f"on {ret['to_owner'].split()[0]}'s click: working day {min(wd, s['days'])} of {s['days']}, "
                      f"{int(r.sends_seen)} send{'s' if int(r.sends_seen) != 1 else ''} seen"
                      + ("" if int(r.sends_seen) >= s["min_sends"] else f" (needs {s['min_sends']})"))
        elif state == "edited":
            status = (f"edited ({r.first_edit_invoice} on {pd.Timestamp(r.first_edit_d):%d %b}): stays on the click, "
                      "fresh count of 4 clean weeks and 30 clean sends, then Dana's sign-off")
        elif state == "waiting for Dana" and edited:
            status = (f"edited ({r.first_edit_invoice} on {pd.Timestamp(r.first_edit_d):%d %b}) in desk-wide "
                      "automatic mode: stays on the click until Dana signs it off")
        else:
            status = {"waiting for Dana": "sent unchanged: comes off the click with Dana's sign-off, count kept",
                      "done": "sent unchanged: back on auto-send, count kept",
                      "not on auto-send": f"{name} is no longer on auto-send"}[state]
        out.append(dict(template_id=r.template_id, returned_on=ret["on"], owner=ret["to_owner"],
                        from_owner=ret["from_owner"], start=start, day5=day5, first_send=first_send, ends=ends,
                        working_day=wd, sends_seen=int(r.sends_seen), edits=edits,
                        first_edit_invoice=r.first_edit_invoice if edited else None,
                        first_edit_d=r.first_edit_d if edited else None,
                        signed_off=bool(r.signed_off), state=state, on_click=on_click, status=status))
    return pd.DataFrame(out, columns=COLS)


def reverts_due(as_of, alog: pd.DataFrame | None, cfg: dict | None, desk_wide: bool = False) -> pd.DataFrame:
    """Templates edited during the re-watch that are still on auto-send: each gets auto_reverted (a fresh count).
    Desk-wide mode has no per-template auto_on to revert: nothing is due (the edited template waits for Dana)."""
    if desk_wide:
        return pd.DataFrame(columns=COLS)
    w = windows(as_of, alog, cfg)
    if not len(w):
        return w
    st = graduation.state(as_of, alog)
    on = set(st[st.last_action == "auto_on"].template_id) if len(st) else set()
    return w[(w.state == "edited") & w.template_id.isin(on)].reset_index(drop=True)


def cover_needs_rewatch(as_of, user, alog: pd.DataFrame | None, cfg: dict | None) -> bool:
    """A backup (config backup_users) covering on as_of who logged no action in the gap days before it: today's sends
    of graduated templates wait for his click. His own actions earlier today do not count (the first day stays one)."""
    as_of = desk_calendar._d(as_of)
    u = str(user or "").strip().lower()
    names = [str(b.get("name", "")).lower() for b in (cfg or {}).get("backup_users") or []]
    if not u or not any(u == n or u == n.split()[0] for n in names):
        return False
    full = next(n for n in names if u == n or u == n.split()[0])
    a = graduation._alog(alog)
    m = duckdb.connect()
    try:
        m.register("a", a)
        n = m.execute("""SELECT count(*) FROM a WHERE lower("user") = $u
                         AND CAST(CAST(ts AS TIMESTAMP) AS DATE) >= CAST($d AS DATE) - CAST($gap AS INTEGER)
                         AND CAST(CAST(ts AS TIMESTAMP) AS DATE) < CAST($d AS DATE)""",
                      dict(u=full, d=as_of, gap=settings(cfg)["gap"])).fetchone()[0]
    finally:
        m.close()
    return n == 0


def cover_day(as_of, alog: pd.DataFrame | None) -> str | None:
    """Who is re-watching today as a cover (logged rewatch_cover on as_of), or None."""
    a = graduation._alog(alog)
    d = str(desk_calendar._d(as_of))
    hit = a[(a.action == COVER) & (a.item_key == f"{KEY}cover:{d}")]
    return str(hit.iloc[-1]["user"]) if len(hit) else None


def on_click(as_of, alog: pd.DataFrame | None, cfg: dict | None, desk_wide: bool = False) -> list[str]:
    """Graduated templates that must wait for a click today: the returning owner's re-watch, or every graduated
    template on a backup's first cover day (every eligible template in desk-wide automatic mode)."""
    w = windows(as_of, alog, cfg, desk_wide)
    out = set(w[w.on_click].template_id) if len(w) else set()
    if cover_day(as_of, alog):
        out |= set(graduation.eligible_templates(cfg) if desk_wide else graduation.auto_templates(as_of, alog))
    return sorted(out)


def banner(as_of, alog: pd.DataFrame | None, cfg: dict | None, desk_wide: bool = False) -> str | None:
    """The "Returning owner" line for Marcus's (Priya's) screen and the graduation tracker, or None."""
    w = windows(as_of, alog, cfg, desk_wide)
    if len(w):
        recent_edit = (w.state == "edited") & (pd.to_datetime(w.first_edit_d) >= pd.Timestamp(desk_calendar._d(as_of))
                                                - pd.Timedelta(days=14))
        live = w[w.state.isin(["watching", "waiting for Dana"]) | recent_edit]
    else:
        live = w
    if not len(live):
        return None
    r0 = live.iloc[0]
    s = settings(cfg)
    first = r0.owner.split()[0]
    per = "; ".join(f"{t.replace('_', ' ')}: {st}" for t, st in zip(live.template_id, live.status))
    return (f"Returning owner: {r0.owner} took the desk back from {r0.from_owner} on {r0.returned_on:%a %d %b %Y}. "
            f"Every graduated template is on {first}'s click for {s['days']} working days or until {first} has seen "
            f"{s['min_sends']} send of it, whichever is later (holiday weeks do not count). Sent unchanged, it comes "
            f"off the click again and keeps its count; edited, it stays on the click and starts a fresh count. {per}.")


def cover_banner(as_of, user, alog: pd.DataFrame | None, cfg: dict | None, desk_wide: bool = False) -> str | None:
    who = cover_day(as_of, alog)
    if not who and not cover_needs_rewatch(as_of, user, alog, cfg):
        return None
    who = who or str(user)
    grads = graduation.eligible_templates(cfg) if desk_wide else graduation.auto_templates(as_of, alog)
    if not grads:
        return None
    return (f"Returning owner: {who} has not run the desk in {settings(cfg)['gap']} days, so today's "
            f"{', '.join(t.replace('_', ' ') for t in grads)} sends wait for his click. From tomorrow they go as before.")
