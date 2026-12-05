"""Re-watch when the desk owner returns (Maya, 4 Dec 2026, MAYA_LOG 08:53 to 08:54; monday_brief_detail.md).

When the schedule hands the desk back to someone who ran it before (Priya after her leave), every graduated template
waits for her click for the later of 5 working days and 1 send of it. Sent unchanged: off the click again, count kept
(after Dana's sign-off). Edited: stays on the click, fresh count. Ravi Quill covering re-watches only his first day,
and only after about 60 days away. Uses a scratch action log; never touches tool/state or tool/outbox.
"""
import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import core_views  # noqa: E402
import desk_calendar  # noqa: E402
import engine  # noqa: E402
import graduation  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import rewatch  # noqa: E402

COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]
BASE = engine.load_config()
# Marcus from 1 Mar 2027, Priya back on Mon 7 Jun 2027
CFG = dict(BASE, desk_owner_schedule=[{"from": "2027-03-01", "name": "Marcus Bell"},
                                      {"from": "2027-06-07", "name": "Priya Nair"}])
RET = dt.date(2027, 6, 7)


def log(*rows) -> pd.DataFrame:
    return pd.DataFrame(list(rows), columns=COLS) if rows else pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})


def auto_on(day, tpl="courtesy"):
    return (f"{day}T09:00:00", None, "auto_on", "Dana Ruiz", "test", f"graduation:{tpl}")


def send(day, inv, action="sent_on_click", rule="SEND_COURTESY", user="Priya Nair"):
    return (f"{day}T10:00:00", inv, action, user, "", f"dec:{inv}:{rule}")


def w(day, *rows, cfg=CFG):
    return rewatch.windows(day, log(*rows), cfg).set_index("template_id")


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


def use_cfg(monkeypatch, cfg):
    monkeypatch.setattr(q, "_cfg", lambda: cfg)


# ================================================================ who returns
def test_only_a_return_starts_a_rewatch():
    ch = desk_calendar.owner_changes(CFG)
    assert [(c["to_owner"], c["is_return"]) for c in ch] == [("Marcus Bell", False), ("Priya Nair", True)]
    # Marcus taking over on 1 Mar is not a return: templates he graduated stay off the click
    assert not len(w("2027-03-02", auto_on("2027-02-01")))
    assert rewatch.latest_return("2027-06-06", CFG) is None
    # the config as shipped has no return date yet
    assert rewatch.latest_return("2027-12-31", BASE) is None


def test_every_graduated_template_goes_back_on_her_click():
    rows = (auto_on("2027-04-01"), auto_on("2027-04-01", "day7"))
    r = w(RET, *rows)
    assert sorted(r.index) == ["courtesy", "day7"] and r.on_click.all() and (r.state == "watching").all()
    assert r.loc["courtesy", "day5"] == dt.date(2027, 6, 11)
    assert "working day 1 of 5, 0 sends seen" in r.loc["courtesy", "status"]
    assert rewatch.on_click(RET, log(*rows), CFG) == ["courtesy", "day7"]
    # a template that was not on auto-send the day before is not part of it
    assert "failed_card" not in r.index


def test_five_working_days_when_she_sends_early():
    rows = (auto_on("2027-04-01"), send("2027-06-08", "INV-A1"))
    assert w("2027-06-11", *rows).loc["courtesy", "state"] == "watching"       # day 5
    r = w("2027-06-14", *rows).loc["courtesy"]                                 # the Monday after
    assert r.state == "waiting for Dana" and r.on_click and r.sends_seen == 1


def test_one_send_when_the_week_is_quiet():
    """Day 7 reminders run three to six a week; a quiet week cannot hand back a template she never saw."""
    rows = (auto_on("2027-04-01", "day7"),)
    assert w("2027-06-16", *rows).loc["day7", "state"] == "watching"
    seen = rows + (send("2027-06-16", "INV-B1", rule="SEND_STAGE_7"),)
    assert w("2027-06-16", *seen).loc["day7", "state"] == "watching"           # today's click waits for the release
    assert w("2027-06-17", *seen).loc["day7", "state"] == "waiting for Dana"


def test_sent_unchanged_comes_off_with_dana_and_keeps_its_count(scratch, monkeypatch):
    use_cfg(monkeypatch, CFG)
    q.log_action("2027-04-01", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    q.log_action("2027-06-08", "dec:INV-A1:SEND_COURTESY", "sent_on_click", "Priya Nair", "INV-A1")
    assert q.rewatch_on_click("2027-06-14") == ["courtesy"]
    assert "courtesy" not in q.auto_allowed("2027-06-14", supervised=True)
    with pytest.raises(ValueError):
        q.rewatch_sign_off("2027-06-14", "courtesy", "Marcus Bell")
    with pytest.raises(ValueError):
        q.rewatch_sign_off("2027-06-10", "courtesy", "Dana Ruiz")            # still watching
    q.rewatch_sign_off("2027-06-14", "courtesy", "Dana Ruiz")
    assert q.rewatch_on_click("2027-06-14") == []
    assert q.auto_allowed("2027-06-14", supervised=True) == ["courtesy"]
    st = graduation.state("2027-06-14", engine.action_log(dt.date(2027, 6, 14), q.ACTIONS_DB)).set_index("template_id")
    assert st.loc["courtesy", "last_action"] == "auto_on" and pd.isna(st.loc["courtesy", "reset_d"])   # count kept


def test_without_the_signoff_setting_it_comes_off_by_itself():
    cfg = dict(CFG, rewatch_needs_dana_signoff=False)
    r = w("2027-06-14", auto_on("2027-04-01"), send("2027-06-08", "INV-A1"), cfg=cfg).loc["courtesy"]
    assert r.state == "done" and not r.on_click


def test_edited_stays_on_the_click_and_starts_a_fresh_count(scratch, monkeypatch):
    use_cfg(monkeypatch, CFG)
    q.log_action("2027-04-01", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    q.log_action("2027-06-08", "dec:INV-E1:SEND_COURTESY", "edited_and_approved", "Priya Nair", "INV-E1")
    b = q.Bundle(dt.date(2027, 6, 9), *[pd.DataFrame()] * 10, build_meta={})
    due = q.check_rewatch(b)
    assert list(due.template_id) == ["courtesy"]
    a = q.actions().iloc[-1]
    assert (a.action, a.user, a.item_key) == ("auto_reverted", rewatch.REVERT_USER, "graduation:courtesy")
    assert "fresh count of 4 clean weeks and 30 clean sends" in a.note
    assert q.graduation_auto("2027-06-09") == []
    assert not len(q.check_rewatch(b))                                       # once only
    r = q.rewatch_rows("2027-06-20").set_index("template_id").loc["courtesy"]
    assert r.state == "edited" and r.on_click                                # even after the 5 days
    # the graduation run restarts after the revert: the weeks before it no longer count
    st = graduation.state("2027-06-20", engine.action_log(dt.date(2027, 6, 20), q.ACTIONS_DB)).set_index("template_id")
    assert pd.Timestamp(st.loc["courtesy", "reset_d"]).date() == dt.date(2027, 6, 9)
    with pytest.raises(ValueError):
        q.rewatch_sign_off("2027-06-20", "courtesy", "Dana Ruiz")


def test_holiday_week_during_the_rewatch_does_not_count():
    """Priya back Mon 21 Dec 2026: the weeks of 21 and 28 Dec are holiday weeks (graduation_excluded_weeks), so the
    five working days are 4 to 8 Jan 2027. A send she saw on 22 Dec still counts as seen."""
    cfg = dict(BASE, desk_owner_schedule=[{"from": "2026-12-07", "name": "Marcus Bell"},
                                          {"from": "2026-12-21", "name": "Priya Nair"}])
    rows = (auto_on("2026-12-14"), send("2026-12-22", "INV-H1"))
    r = w("2026-12-31", *rows, cfg=cfg).loc["courtesy"]
    assert r.start == dt.date(2027, 1, 4) and r.day5 == dt.date(2027, 1, 8)
    assert r.state == "watching" and r.sends_seen == 1 and "working day 0 of 5" in r.status
    assert w("2027-01-08", *rows, cfg=cfg).loc["courtesy", "state"] == "watching"
    assert w("2027-01-11", *rows, cfg=cfg).loc["courtesy", "state"] == "waiting for Dana"


def test_banner_names_the_rule():
    txt = rewatch.banner(RET, log(auto_on("2027-04-01")), CFG)
    assert txt.startswith("Returning owner: Priya Nair took the desk back from Marcus Bell on Mon 07 Jun 2027")
    assert "5 working days" in txt and "whichever is later" in txt and "courtesy: on Priya's click" in txt
    assert rewatch.banner("2027-06-04", log(auto_on("2027-04-01")), CFG) is None


# ================================================================ cover by Ravi Quill
def test_ravi_rewatches_his_first_day_only_after_60_days(scratch, monkeypatch):
    use_cfg(monkeypatch, BASE)
    day = dt.date(2026, 10, 30)
    q.log_action("2026-10-01", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    alog = lambda d: engine.action_log(d, q.ACTIONS_DB)  # noqa: E731
    assert not rewatch.cover_needs_rewatch(day, "Marcus Bell", alog(day), BASE)      # only a backup
    assert rewatch.cover_needs_rewatch(day, "Ravi Quill", alog(day), BASE)
    assert q.start_cover_rewatch(day, "Ravi Quill")
    assert not q.start_cover_rewatch(day, "Ravi Quill")                               # logged once
    a = q.actions().iloc[-1]
    assert (a.action, a.user, a.covering_for) == ("rewatch_cover", "Ravi Quill", "Marcus Bell")
    assert q.rewatch_on_click(day) == ["courtesy"] and "courtesy" not in q.auto_allowed(day, supervised=True)
    assert "has not run the desk in 60 days" in q.cover_rewatch_banner(day, "Ravi Quill")
    nxt = dt.date(2026, 10, 31)                                                       # his second day: as before
    assert not rewatch.cover_needs_rewatch(nxt, "Ravi Quill", alog(nxt), BASE)
    assert q.rewatch_on_click(nxt) == [] and q.auto_allowed(nxt, supervised=True) == ["courtesy"]


def test_ravi_who_ran_the_desk_recently_does_not_rewatch():
    rows = (auto_on("2026-08-01"), ("2026-09-15T10:00:00", "INV-1", "sent_on_click", "Ravi Quill", "", "dec:INV-1:SEND_COURTESY"))
    assert not rewatch.cover_needs_rewatch("2026-10-30", "Ravi Quill", log(*rows), BASE)       # 45 days ago
    assert rewatch.cover_needs_rewatch("2026-11-15", "Ravi Quill", log(*rows), BASE)           # 61 days ago


def test_ravi_cover_cancels_auto_sends_already_queued(scratch, monkeypatch):
    """A graduated send queued before Ravi's first page load that day is dropped and waits for his click."""
    use_cfg(monkeypatch, BASE)
    q.log_action("2026-10-01", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    b = q.load("2026-10-30")
    n = q.run_auto_sends(b)
    if not n:
        pytest.skip("no courtesy send passes the auto gates on 30 Oct")
    assert len(q.pending_sends("2026-10-30", "queued"))
    q.run_auto_sends(b, "Ravi Quill")
    assert not len(q.pending_sends("2026-10-30", "queued"))
    assert (q.actions().action == "auto_cancelled").sum() >= n


# ================================================================ the screens
def test_returning_owner_banner_on_marcus_screen_and_tracker(scratch, monkeypatch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    cfg = dict(BASE, desk_owner_schedule=[{"from": "2026-10-01", "name": "Marcus Bell"},
                                          {"from": "2026-10-26", "name": "Priya Nair"}])
    use_cfg(monkeypatch, cfg)
    monkeypatch.setattr(engine, "load_config", lambda *a, **k: cfg)
    q.log_action("2026-09-15", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    for user, screen in (("Marcus Bell", "marcus"), ("Dana Ruiz", "dana")):
        at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
        at.query_params.update({"user": user, "screen": screen, "as_of": "2026-10-28"})
        at.run()
        assert not at.exception
        text = " ".join(m.value for m in at.markdown)
        assert "Returning owner: Priya Nair took the desk back from Marcus Bell on Mon 26 Oct 2026" in text, screen
        if screen == "dana":
            assert "courtesy: on Priya's click: working day 3 of 5" in text
            assert "Returning owner</span> on Priya's click" in text
