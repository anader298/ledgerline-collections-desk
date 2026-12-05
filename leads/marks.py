"""Account executives' marks on auto-booked calls, and the link switch. State in tool/state/leads_marks.db (SQLite).

Tables (append-only except calls):
  calls(call_id, lead_id, ae, booked_at, meeting_at)                       one row per auto-booked call
  marks(call_id, mark, mark_type, who, marked_at)                          one click: fit or not_fit, plus an optional type;
                                                                           the latest mark per call counts
  link_switch(at, who, action, reason)                                      'off' (written by the bar, or Renata) and
                                                                           'on' (Renata only); every change is logged
  jules_rejections(lead_id, reason, who, at)                                Jules rejecting a held lead must give a reason
  link_approvals(lead_id, ae, who, at, draft)                               supervised mode: Jules's click on a drafted link

Name checks are server-side (here, not only greyed-out buttons): only the call's AE marks it, only Jules approves
or rejects, only Renata turns links back on. NOT authentication: the app has a demo identity selector, so the
checks stop mistakes, not an impostor.

The desk calls state() on every run, and so does every mark and every approval. It runs the bar on every call
decided since Renata last turned links on (whenever it was booked), and if it trips records an 'off' event at the
exact moment. Links stay off until owner_on() is called by Renata.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
DB = HERE.parent / "state" / "leads_marks.db"
MARKS = ("fit", "not_fit")

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (call_id TEXT PRIMARY KEY, lead_id TEXT, ae TEXT, booked_at TEXT NOT NULL, meeting_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS marks (call_id TEXT NOT NULL REFERENCES calls(call_id), mark TEXT NOT NULL, mark_type TEXT,
                                  who TEXT NOT NULL, marked_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS link_switch (at TEXT NOT NULL, who TEXT NOT NULL, action TEXT NOT NULL CHECK (action IN ('on','off')), reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS link_approvals (lead_id TEXT NOT NULL, ae TEXT, who TEXT NOT NULL, at TEXT NOT NULL, draft TEXT);
CREATE TABLE IF NOT EXISTS referring_partners (lead_id TEXT NOT NULL, partner TEXT NOT NULL CHECK (length(trim(partner)) > 0),
                                               who TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jules_rejections (lead_id TEXT NOT NULL, reason TEXT NOT NULL CHECK (length(trim(reason)) > 0), who TEXT NOT NULL, at TEXT NOT NULL);
"""


def same_person(a, b) -> bool:
    """Full name, any case, spaces trimmed. A first name alone is not enough."""
    norm = lambda x: " ".join(str(x or "").split()).lower()  # noqa: E731
    return bool(norm(a)) and norm(a) == norm(b)


def require(user, who: str, what: str) -> str:
    if not same_person(user, who):
        raise PermissionError(f"only {who} {what}")
    return who


def _ts(x) -> str:
    return str(pd.Timestamp(x))


def connect(path: str | Path = DB) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.executescript(SCHEMA)
    return con


def book(con, call_id, lead_id, ae, booked_at, meeting_at) -> None:
    con.execute("INSERT INTO calls VALUES (?,?,?,?,?)", (call_id, lead_id, ae, _ts(booked_at), _ts(meeting_at)))
    con.commit()


def mark(con, cfg: dict, call_id, mark: str, who: str, at, mark_type: str | None = None) -> None:
    """The AE's one click. A type is optional and only goes with not_fit. Only after the meeting (REVIEW_K M6, Maya
    11:10 to 11:12: the proof is the AEs' judgement of calls they have had; a mark before the call is not one)."""
    if mark not in MARKS:
        raise ValueError(f"mark must be one of {MARKS}")
    if mark_type is not None and (mark != "not_fit" or mark_type not in cfg["bar"]["mark_types"]):
        raise ValueError(f"type goes only with not_fit and must be one of {cfg['bar']['mark_types']}")
    row = con.execute("SELECT ae, meeting_at FROM calls WHERE call_id = ?", (call_id,)).fetchone()
    if not row:
        raise KeyError(f"unknown call {call_id}")
    who = require(who, row[0], "marks this call (it is their meeting)")
    if pd.Timestamp(at) < pd.Timestamp(row[1]):
        raise ValueError(f"the meeting is at {pd.Timestamp(row[1]):%a %d %b %H:%M}: mark the call after it has happened")
    con.execute("INSERT INTO marks VALUES (?,?,?,?,?)", (call_id, mark, mark_type, who, _ts(at)))
    con.commit()
    state(con, cfg, at)   # evaluate the bar at the mark, so a later re-mark cannot undo a trip (REVIEW_J minor 1)


def calls_df(con, since=None) -> pd.DataFrame:
    """Calls with their latest mark, in bar.frame() columns. `since` filters on booking time and is for reports only:
    the bar takes every call and restarts its window by decision time (REVIEW_J B2)."""
    df = pd.read_sql_query("""
        SELECT c.call_id, c.lead_id, c.booked_at, c.meeting_at, m.mark, m.marked_at, m.mark_type
        FROM calls c LEFT JOIN (
          SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY call_id ORDER BY marked_at DESC, rowid DESC) rn FROM marks)
          WHERE rn = 1) m USING (call_id)
        WHERE c.booked_at >= ? ORDER BY c.booked_at""", con, params=(_ts(since) if since is not None else "0000",))
    return df


def log(con) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM link_switch ORDER BY at, rowid", con)


def _last(con, action=None):
    q = "SELECT at, who, action, reason FROM link_switch" + (" WHERE action = ?" if action else "") + " ORDER BY at DESC, rowid DESC LIMIT 1"
    return con.execute(q, (action,) if action else ()).fetchone()


def state(con, cfg: dict, at) -> dict:
    """Are links on at `at`? Runs the bar on every call decided since Renata last turned links on, whenever it was
    booked (a call booked before her "on" and marked student after it still trips the bar); logs a trip once."""
    import bar  # noqa: PLC0415
    at = pd.Timestamp(at)
    last = _last(con)
    if last and last[2] == "off" and pd.Timestamp(last[0]) <= at:
        return {"links_on": False, "off_from": pd.Timestamp(last[0]), "reason": last[3]}
    on = _last(con, "on")
    since = pd.Timestamp(on[0]) if on else pd.Timestamp("1970-01-01")
    calls = calls_df(con)
    if calls.empty:
        return {"links_on": True, "off_from": None, "reason": None}
    t, why = bar.first_trip(calls, since, at, cfg["bar"])
    if t is None:
        return {"links_on": True, "off_from": None, "reason": None}
    con.execute("INSERT INTO link_switch VALUES (?,?,?,?)", (_ts(t), "bar", "off", why))
    con.commit()
    return {"links_on": False, "off_from": t, "reason": why}


def owner_on(con, cfg: dict, who: str, at, note: str) -> None:
    """Only Renata turns links back on. The window restarts from this moment. Server-side (REVIEW_K minors 1 and 2):
    the bar is evaluated at `at` first, so a trip nobody has loaded the page for is logged before her "on"; an "on"
    while links are already on is refused (it would reset the window, a loosening); and it is refused while any call
    is past its marking deadline unmarked, so those calls are marked and counted before the window restarts."""
    import bar  # noqa: PLC0415
    who = require(who, cfg["bar"]["owner"], "can turn links back on")
    if not note or not note.strip():
        raise ValueError("say why links are coming back")
    if state(con, cfg, at)["links_on"]:
        raise ValueError("links are already on: nothing to turn back on (an 'on' now would restart the window)")
    late = bar.unmarked_list(calls_df(con), pd.Timestamp(at), cfg["bar"])
    late = late[pd.to_datetime(late.meeting_at) + pd.Timedelta(days=int(cfg["bar"]["unmarked_days"]))
                <= pd.Timestamp(at)]
    if len(late):
        raise ValueError(f"{len(late)} call(s) past the marking deadline are still unmarked "
                         f"({', '.join(map(str, late.call_id))}): the AEs mark them first, then links can come back")
    con.execute("INSERT INTO link_switch VALUES (?,?,?,?)", (_ts(at), who, "on", note))
    con.commit()


def since_on(con):
    on = _last(con, "on")
    return pd.Timestamp(on[0]) if on else None


def proven(con, cfg: dict, at) -> dict:
    """The click can come off only after 20 MARKED calls since Renata last turned links on, with the bar on.
    Never elapsed calendar time (Maya 11:11)."""
    import bar  # noqa: PLC0415
    st = state(con, cfg, at)
    p = bar.proven(calls_df(con), at, cfg["bar"], since_on(con))
    return {**p, "proven": bool(p["proven"] and st["links_on"])}


def jules_out(cfg: dict, at) -> str | None:
    """Jules out (config [jules] jules_out, until jules_out_until): links pause. Returns her return date or None."""
    j = cfg["jules"]
    if not j.get("jules_out"):
        return None
    until = str(j.get("jules_out_until", "") or "")
    if not until:
        return "unknown"
    return until if pd.Timestamp(at).normalize() < pd.Timestamp(until) else None


def approve_link(con, cfg: dict, lead_id, ae, who: str, at, draft: str = "", *, lane: str,
                 sending_paused: bool = False) -> None:
    """Supervised mode: Jules's click on one drafted link. Checked here at the moment of the click, not when the lead
    arrived (REVIEW_J B1): only Jules; only a lead in the link lane now; not while sending is off app-wide (M2);
    not while Jules is out; not while the bar is off at `at`; never twice. Nothing is sent from this demo."""
    who = require(who, cfg["people"]["sdr"], "approves booking links in supervised mode")
    if lane != "link":
        raise PermissionError(f"lead {lead_id} is not in the link lane now ({lane}); it cannot get a booking link")
    if sending_paused:
        raise PermissionError("sending is off app-wide (the sidebar switch): no link is approved until it is back on")
    back = jules_out(cfg, at)
    if back:
        raise PermissionError(f"Jules is out until {back}: links are paused")
    st = state(con, cfg, at)
    if not st["links_on"]:
        raise PermissionError(f"links are off since {st['off_from']} ({st['reason']}); the lead is held for Jules "
                              f"until {cfg['bar']['owner']} turns links back on")
    if con.execute("SELECT 1 FROM link_approvals WHERE lead_id = ?", (lead_id,)).fetchone():
        raise PermissionError(f"lead {lead_id} is already approved")
    con.execute("INSERT INTO link_approvals VALUES (?,?,?,?,?)", (lead_id, ae, who, _ts(at), draft))
    con.commit()


def approvals(con) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM link_approvals ORDER BY at, rowid", con)


def rejections(con) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM jules_rejections ORDER BY at, rowid", con)


def jules_reject(con, lead_id, reason: str, who: str, at, cfg: dict | None = None) -> None:
    """Decision 6 for Jules's own calls on held leads: no rejection without a reason. Only Jules (config read if
    not given, so the CLI path checks the name too)."""
    if cfg is None:
        import rules  # noqa: PLC0415
        cfg = rules.load_config()
    who = require(who, cfg["people"]["sdr"], "rejects held leads")
    if not reason or not reason.strip():
        raise ValueError("a rejection needs a reason")
    con.execute("INSERT INTO jules_rejections VALUES (?,?,?,?)", (lead_id, reason.strip(), who, _ts(at)))
    con.commit()
