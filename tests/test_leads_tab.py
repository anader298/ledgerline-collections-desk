"""Lead Desk (SAL-1) tab: Jules's queue, AE marks, the bar and Renata's switch, the replay box and the Backlog panel.
State goes to pytest's tmp folders (marks db, outbox); nothing is sent.
"""
import sys
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
sys.path.append(str(TOOL / "leads"))
import drafts  # noqa: E402
import engine  # noqa: E402
import lead_tab  # noqa: E402
import marks  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402

DAY = "2026-10-30"   # Friday: one link (L114575, Nick Ferraro), four AM routes, five rejects, two repeats


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    monkeypatch.setattr(marks, "DB", tmp_path / "leads_marks.db")
    monkeypatch.setattr(drafts, "OUTBOX", tmp_path / "outbox" / "leads")
    return tmp_path


def test_queue_lanes_for_one_day(scratch):
    df, st = lead_tab.queue(DAY)
    assert st["links_on"]
    got = dict(zip(*lead_tab.lanes(df).T.values))
    assert got == {"link": 1, "route_to_account_manager": 4, "reject_with_reason": 5, "repeat": 2}
    assert lead_tab.lane_rows(df, "reject_with_reason").reason.notna().all()


def test_only_jules_approves_and_the_approval_books_a_demo_call(scratch):
    df, _ = lead_tab.queue(DAY)
    lead = df[df.lane == "link"].iloc[0].to_dict()
    with pytest.raises(PermissionError):
        lead_tab.approve(lead, "Nick Ferraro", "2026-12-04 09:00")
    p = lead_tab.approve(lead, "  jules   TAN ", "2026-12-04 09:00")
    assert p.exists() and p.is_relative_to(scratch)
    assert lead_tab.lane_rows(df, "link").approved_by.iloc[0] == "Jules Tan"
    c = lead_tab.calls()
    assert list(c.call_id) == [f"C-{lead['lead_id']}"] and c.ae.iloc[0] == lead["assignee"]


def test_jules_rejection_needs_a_reason_and_is_hers(scratch):
    with pytest.raises(ValueError):
        lead_tab.reject("L1", "  ", "Jules Tan", "2026-12-04 09:00")
    with pytest.raises(PermissionError):
        lead_tab.reject("L1", "student", "Renata Kowalczyk", "2026-12-04 09:00")
    lead_tab.reject("L1", "student project", "Jules Tan", "2026-12-04 09:00")


def test_only_the_calls_ae_marks_and_zero_tolerance_trips_then_only_renata_restores(scratch):
    df, _ = lead_tab.queue(DAY)
    lead = df[df.lane == "link"].iloc[0].to_dict()
    lead_tab.approve(lead, "Jules Tan", "2026-12-04 09:00")
    cid = f"C-{lead['lead_id']}"
    for who in ("Jules Tan", "Grace Mbeki", "Nick"):
        with pytest.raises(PermissionError):
            lead_tab.mark(cid, "fit", who, "2026-12-07 11:00")
    with pytest.raises(ValueError, match="after it has happened"):       # REVIEW_K M6: the meeting is Mon 10:00
        lead_tab.mark(cid, "not_fit", lead["assignee"], "2026-12-04 10:00", "student")
    lead_tab.mark(cid, "not_fit", lead["assignee"].lower(), "2026-12-07 11:00", "student")
    b = lead_tab.bar_status("2026-12-07 11:30")
    assert not b["links_on"] and b["zero_tolerance"] == 1 and b["not_fit"] == 1 and "zero tolerance" in b["reason"]
    with pytest.raises(PermissionError):
        lead_tab.links_back_on("Jules Tan", "2026-12-07 12:00", "checked")
    with pytest.raises(ValueError):
        lead_tab.links_back_on("Renata Kowalczyk", "2026-12-07 12:00", " ")
    lead_tab.links_back_on(" renata kowalczyk", "2026-12-07 12:00", "checked the call")
    with pytest.raises(ValueError, match="already on"):                   # REVIEW_K minor 1
        lead_tab.links_back_on("Renata Kowalczyk", "2026-12-07 12:30", "again")
    b = lead_tab.bar_status("2026-12-07 13:00")
    assert b["links_on"] and list(b["log"].action) == ["off", "on"]


def test_replay_box_matches_eval_headline():
    lead_tab.ensure()
    rb, _ = lead_tab.replay_box()
    assert (rb["sup_median"], rb["sup_p90"], rb["today_median"], rb["today_p90"]) == (1.0, 43.8, 16.9, 56.2)
    assert (rb["known_bad"], rb["links"], rb["unexplained"], rb["low_pct"], rb["high_pct"]) == (0, 559, 85, 0.0, 15.2)


def test_backlog_is_the_specs_199(scratch):
    b, c = lead_tab.backlog()
    got = dict(zip(c.source, c.leads))
    assert got == {"event_scan": 128, "partner_referral": 71, "total": 199} and len(b) == 199
    assert "5 opportunities" in lead_tab.BACKLOG_BAR and "Renata" in lead_tab.BACKLOG_BAR
    bp = lead_tab.backlog_by_partner(b)
    assert list(bp.referring_partner) == ["not recorded"] and int(bp.leads.iloc[0]) == got["partner_referral"]


def test_app_lead_desk_tab_renders(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    lead_tab.ensure()
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Jules Tan"
    at.query_params["screen"] = "leads"
    at.run()
    assert not at.exception
    assert "Lead Desk (SAL-1)" in at.sidebar.radio[0].options
    assert at.sidebar.selectbox[0].value == "Jules Tan"
    text = " ".join(m.value for m in at.markdown)
    assert "demo identity selector, not authentication" in at.sidebar.selectbox[0].help.lower()
    assert "Links awaiting Jules's click" in text and "Backlog: 199 partner referrals and event scans" in text
    assert "5 opportunities from these leads within six weeks, each confirmed by Renata" in text
    assert "The data is synthetic" in text and "0 to 15.2%" in text
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["First response with the desk"] == "1.0 h" and metrics["First response today"] == "16.9 h"
    assert "90th percentile: 43.8 h with the desk, 56.2 h today" in text
    assert "\u2014" not in text
    assert "Goes live Monday 14 December 2026, after Renata's session" in text and "Monday 7 December" in text
    assert "Partner referrals by referring partner" in text and "Pipeline by referring partner" in text
    assert not list((scratch / "outbox").rglob("*.md"))     # rendering alone writes no draft


def _link(at="2026-12-04 09:00"):
    df, _ = lead_tab.queue(DAY, at=at)
    return df[df.lane == "link"].iloc[0].to_dict()


def test_trip_pulls_yesterdays_unclicked_link_and_the_tab_cannot_approve_it(scratch):
    """REVIEW_J B1 through the tab (failed on the old code): the queue is judged at the click, not at the lead's day."""
    lead = _link("2026-10-31 08:00")
    m = marks.connect(marks.DB)
    marks.book(m, "K1", "L0", "Nick Ferraro", "2026-10-29 09:00", "2026-10-30 15:00")
    marks.mark(m, lead_tab.rules.load_config(), "K1", "not_fit", "Nick Ferraro", "2026-10-31 09:00", "student")
    df, st = lead_tab.queue(DAY, at="2026-10-31 09:30")
    assert not st["links_on"] and (df.lane == "link").sum() == 0
    with pytest.raises(PermissionError):
        lead_tab.approve(lead, "Jules Tan", "2026-10-31 09:31", paused=False)
    assert list(lead_tab.calls().call_id) == ["K1"] and not list((scratch / "outbox").rglob("link_*.md"))


def test_sending_off_app_wide_stops_lead_desk_approvals(scratch):
    """REVIEW_J M2: the sidebar's global switch reaches the Lead Desk (read server-side from queue_data)."""
    lead = _link()
    q.set_setting("sending_paused", True, "Marcus Bell", "2026-12-04")
    assert lead_tab.sending_paused()
    with pytest.raises(PermissionError, match="sending is off"):
        lead_tab.approve(lead, "Jules Tan", "2026-12-04 09:00")
    q.set_setting("sending_paused", False, "Marcus Bell", "2026-12-04")
    assert lead_tab.approve(lead, "Jules Tan", "2026-12-04 09:00").exists()
    with pytest.raises(PermissionError, match="already approved"):
        lead_tab.approve(lead, "Jules Tan", "2026-12-04 09:01")       # double click: refused, no second call
    assert len(lead_tab.calls()) == 1


def test_demo_approvals_marked_fit_do_not_trip_the_bar(scratch):
    """REVIEW_J M3: the meeting is booked from the click, so October leads approved in December do not pass their
    unmarked deadline before anyone could mark them."""
    n = 0
    for day in ("2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30"):
        d, _ = lead_tab.queue(day, at="2026-12-04 09:00")
        for ld in d[d.lane == "link"].to_dict("records"):
            lead_tab.approve(ld, "Jules Tan", "2026-12-04 09:00", paused=False)
            lead_tab.mark(f"C-{ld['lead_id']}", "fit", ld["assignee"], "2026-12-07 10:01")   # after the meeting
            n += 1
    b = lead_tab.bar_status("2026-12-07 10:02")
    assert n >= 4 and b["links_on"] and b["not_fit"] == 0
    assert (pd.to_datetime(lead_tab.calls().meeting_at) == pd.Timestamp("2026-12-07 10:00")).all()


def test_bad_lead_desk_config_does_not_take_down_collections(scratch, tmp_path, monkeypatch):
    """REVIEW_J M4: a loosened bar or a TOML typo in leads/config.toml stays on the Lead Desk tab."""
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    bad = tmp_path / "bad.toml"
    bad.write_text(lead_tab.rules.CONFIG.read_text().replace("max_not_fit = 2", "max_not_fit = 9") + "\n[oops\n")
    monkeypatch.setattr(lead_tab.rules, "CONFIG", bad)
    assert lead_tab.people() == []
    for screen in ("marcus", "leads"):
        at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
        at.query_params["user"] = "Marcus Bell"
        at.query_params["screen"] = screen
        at.run()
        assert not at.exception, screen
    assert any("The Lead Desk cannot start" in e.value for e in at.error)


def test_app_approve_click_and_untyped_not_fit_switch_links_off(scratch):
    """AppTest clicks: Jules approves the link, the AE marks Not fit with no type, links go off (REVIEW_J B3)."""
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    lead_tab.ensure()
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Jules Tan"
    at.query_params["screen"] = "leads"
    at.run()
    sb = at.selectbox(key="lead_day")
    at.selectbox(key="lead_day").set_value(next(o for o in sb.options if "30 Oct" in str(o))).run()
    at.button(key="ap_L114575").click().run()
    assert not at.exception and list(lead_tab.calls().call_id) == ["C-L114575"]
    ae = lead_tab.calls().ae.iloc[0]
    # REVIEW_K M6: the demo books the meeting for the next weekday, after the replay's last morning, so its buttons
    # stay disabled; an earlier call of the same AE whose meeting has happened is the one marked here
    m = marks.connect(marks.DB)
    marks.book(m, "C-PAST", "L114570", ae, "2026-10-29 09:00", "2026-10-30 10:00")
    m.close()
    at2 = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at2.query_params["user"] = ae
    at2.query_params["screen"] = "leads"
    at2.run()
    at2.selectbox(key="lead_day").set_value(next(o for o in at2.selectbox(key="lead_day").options if "30 Oct" in str(o))).run()
    assert at2.button(key="mk_not_fit_C-L114575").disabled and at2.button(key="mk_fit_C-L114575").disabled
    at2.button(key="mk_not_fit_C-PAST").click().run()
    assert not at2.exception
    text = " ".join(m.value for m in at2.markdown)
    assert "Links are **OFF**" in text and "no type" in text
