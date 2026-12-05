"""REVIEW_K fixes that live outside the engine and the queue (reviews/REVIEW_K.md, 4 Dec 2026).

M2  who may mark a dispute fixed, and an off-list promise needs Maya or the Head of Sales as approver (disputes.check_fix)
M3  at go-live (Mon 7 Dec) the backlog is a start-up batch: Priya's, clock from go-live, Dana only for top 50
M4  the re-watch window ends at Dana's sign-off: a later edit does not revert the template
M5  desk-wide automatic mode still gets the re-watch
M6  an AE cannot mark a call before its meeting, and an early mark does not count toward "proven"
M7  while Jules is out, existing customers get no sales acknowledgement
Minors: Renata's "on" (no-op refused, bar evaluated and late unmarked calls counted first), cover list by run day,
acknowledgement date rolls to a working day, partner name not blank or punctuation.

Each test failed on f3e6a6b. Scratch state only; never touches tool/state or tool/outbox. Never sends anything.
"""
import copy
import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
sys.path.insert(0, str(TOOL / "leads"))
import core_views  # noqa: E402
import disputes  # noqa: E402
import engine  # noqa: E402
import rewatch  # noqa: E402

import desk  # noqa: E402
import drafts  # noqa: E402
import marks  # noqa: E402
import partners  # noqa: E402
import rules  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
GO_LIVE = dt.date(2026, 12, 7)
COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return engine.load_config()


@pytest.fixture(scope="module")
def lcfg():
    return rules.load_config()


def log(*rows) -> pd.DataFrame:
    return pd.DataFrame(list(rows), columns=COLS) if rows else pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})


# ================================================================ M2 who may mark a dispute fixed
@pytest.fixture(scope="module")
def oct31(con, cfg):
    return disputes.from_db(AS_OF, con, None, cfg).set_index("invoice_id")


def test_m2_only_the_desk_owner_or_dana_marks_a_dispute_fixed(oct31, cfg):
    todo = oct31[(oct31.state == "to fix") & ~oct31.off_list]
    row = todo.iloc[0].to_dict()
    for who in ("Nick Ferraro", "Jules Tan", "Ana Duarte", "Someone", "Marcus Bell", "Priya", "", None):
        with pytest.raises(ValueError, match="can mark a dispute fixed"):
            disputes.check_fix(who, row, "credit note issued", AS_OF, cfg)
    assert disputes.check_fix("Priya Nair", row, "credit note issued", AS_OF, cfg) is None
    assert disputes.check_fix("  dana   ruiz ", row, "invoice stands, customer told", AS_OF, cfg) is None
    # Marcus from 1 Mar 2027 (desk_owner_schedule)
    assert disputes.check_fix("Marcus Bell", dict(row, owner="Marcus Bell"), "reissued", "2027-03-01", cfg) is None
    with pytest.raises(ValueError, match="say how"):
        disputes.check_fix("Priya Nair", row, "made it go away", AS_OF, cfg)


def test_m2_an_off_list_promise_needs_maya_or_the_head_of_sales_as_approver(oct31, cfg):
    row = oct31.loc["INV-25765"].to_dict()          # the 50%-off promise, top 50
    assert row["off_list"] and row["state"] == "to fix"
    for how in disputes.FIX_KINDS:
        for approver in (None, "", "Priya Nair", "Dana Ruiz", "Maya"):
            with pytest.raises(ValueError, match="off-list promise"):
                disputes.check_fix("Dana Ruiz", row, how, AS_OF, cfg, approver=approver)
    assert disputes.check_fix("Priya Nair", row, "credit note issued", AS_OF, cfg, "maya lindqvist") == "Maya Lindqvist"
    assert disputes.check_fix("Dana Ruiz", row, "reissued", AS_OF, cfg, " Renata  Kowalczyk") == "Renata Kowalczyk"
    with pytest.raises(ValueError, match="can mark a dispute fixed"):          # the approver is not the fixer
        disputes.check_fix("Maya Lindqvist", row, "credit note issued", AS_OF, cfg, "Maya Lindqvist")


# ================================================================ M3 the start-up batch at go-live
def test_m3_backlog_at_go_live_is_priyas_on_a_fresh_clock_and_only_top50_goes_to_dana(con, cfg):
    g = disputes.from_db(GO_LIVE, con, None, cfg, tickets_through="export")
    t = g[g.state == "to fix"]
    assert len(t) == 11 and t.backlog.all()
    assert (t.clock_day == 1).all() and not t.past_clock.any() and not t.over_clock.any()
    assert set(t.owner) == {"Priya Nair"}
    assert (pd.to_datetime(t.handoff_on).dt.date == GO_LIVE).all()
    assert (pd.to_datetime(t.first_handoff_on).dt.date < GO_LIVE).all()
    s = disputes.summary(g, GO_LIVE)
    assert int(s["n_to_dana"]) == int(s["n_top50"]) == int(t.is_top50.sum()) and int(s["n_past_clock"]) == 0
    assert int(s["n_backlog"]) == 11
    # day 15 of the batch: past its clock on Priya's list, still not sent to Dana for it
    late = disputes.from_db("2026-12-21", con, None, cfg, tickets_through="export")
    late = late[late.state == "to fix"]
    assert (late.clock_day == 15).all() and late.over_clock.all() and not late.past_clock.any()
    # after March the batch stays Priya's; the desk is Marcus's
    mar = disputes.from_db("2027-03-01", con, None, cfg, tickets_through="export")
    assert set(mar[mar.state == "to fix"].owner) == {"Priya Nair"}


def test_m3_the_31_oct_replay_is_unchanged(con, cfg):
    s = disputes.replay(AS_OF, con, cfg)["morning"]
    assert int(s["n_to_dana"]) == 10 and int(s["n_past_clock"]) == 10 and int(s["n_backlog"]) == 0


def test_m3_a_dispute_handed_over_after_go_live_runs_on_the_normal_clock():
    inv = pd.DataFrame([dict(invoice_id="INV-10001", customer_id="C1", customer_name="C1", amount=1000.0,
                             is_top50=False, is_overdue=True, days_past_due=20, account_manager="X",
                             is_unpaid_ledger=True)])
    tix = pd.DataFrame([dict(ticket_id="T1", customer_id="C1", created_at=pd.Timestamp("2026-12-07 10:00"),
                             resolved_at=pd.Timestamp("2026-12-07 15:00"), subject="Invoice",
                             body="INV-10001 bills 24 users, we have 17", assignee="Ana Duarte", category="Billing")])
    cfg = {"desk_owner": "Priya Nair", "desk_holidays": ["2026-12-25"]}
    d14 = disputes.queue("2026-12-21", inv, tix, cfg=cfg).iloc[0]
    d15 = disputes.queue("2026-12-22", inv, tix, cfg=cfg).iloc[0]
    assert not d14.backlog and pd.Timestamp(d14.handoff_on).date() == dt.date(2026, 12, 8)
    assert (d14.clock_day, bool(d14.past_clock)) == (14, False) and (d15.clock_day, bool(d15.past_clock)) == (15, True)


# ================================================================ M4, M5 re-watch
def _rw_cfg():
    return dict(engine.load_config(), desk_owner_schedule=[{"from": "2027-03-01", "name": "Marcus Bell"},
                                                           {"from": "2027-06-07", "name": "Priya Nair"}])


def auto_on(day, tpl="courtesy"):
    return (f"{day}T09:00:00", None, "auto_on", "Dana Ruiz", "t", f"graduation:{tpl}")


def send(day, inv, action="sent_on_click", rule="SEND_COURTESY", user="Priya Nair"):
    return (f"{day}T10:00:00", inv, action, user, "", f"dec:{inv}:{rule}")


def signoff(day, tpl="courtesy", start="2027-06-07"):
    return (f"{day}T09:00:00", None, rewatch.SIGNOFF, "Dana Ruiz", "", f"{rewatch.KEY}{tpl}:{start}")


def test_m4_an_edit_after_danas_sign_off_does_not_revert_the_template():
    cfg = _rw_cfg()
    rows = (auto_on("2027-04-01"), send("2027-06-08", "INV-A1"), signoff("2027-06-14"),
            send("2027-07-20", "INV-A9", action="edited_and_approved"))
    w = rewatch.windows("2027-07-21", log(*rows), cfg).set_index("template_id").loc["courtesy"]
    assert w.state == "done" and not w.on_click and w.edits == 0
    assert not len(rewatch.reverts_due("2027-07-21", log(*rows), cfg))
    assert rewatch.banner("2027-07-21", log(*rows), cfg) is None
    # an edit inside the window still keeps it on the click with a fresh count
    rows_in = (auto_on("2027-04-01"), send("2027-06-08", "INV-A1", action="edited_and_approved"))
    assert rewatch.windows("2027-06-09", log(*rows_in), cfg).set_index("template_id").loc["courtesy", "state"] == "edited"
    assert list(rewatch.reverts_due("2027-06-09", log(*rows_in), cfg).template_id) == ["courtesy"]


def test_m4_without_a_sign_off_step_the_window_ends_at_its_end_date():
    cfg = dict(_rw_cfg(), rewatch_needs_dana_signoff=False)
    rows = (auto_on("2027-04-01"), send("2027-06-08", "INV-A1"), send("2027-07-20", "INV-A9", action="edited_and_approved"))
    assert rewatch.windows("2027-07-21", log(*rows), cfg).set_index("template_id").loc["courtesy", "state"] == "done"


def test_m5_desk_wide_automatic_mode_still_gets_the_re_watch():
    cfg = _rw_cfg()
    elig = ["courtesy", "day7", "failed_card"]
    assert rewatch.on_click("2027-06-07", log(), cfg) == []                       # supervised: nothing graduated
    assert rewatch.on_click("2027-06-07", log(), cfg, desk_wide=True) == elig
    rows = (send("2027-06-08", "INV-A1"),)
    w = rewatch.windows("2027-06-15", log(*rows), cfg, desk_wide=True).set_index("template_id")
    assert w.loc["courtesy", "state"] == "waiting for Dana" and w.loc["day7", "state"] == "watching"
    assert rewatch.on_click("2027-06-15", log(*rows), cfg, desk_wide=True) == elig
    done = rewatch.windows("2027-06-15", log(*rows, signoff("2027-06-15")), cfg, desk_wide=True).set_index("template_id")
    assert done.loc["courtesy", "state"] == "done" and not done.loc["courtesy", "on_click"]
    # edited in desk-wide mode: stays on the click until Dana signs it off; nothing to auto-revert
    ed = (send("2027-06-08", "INV-A1", action="edited_and_approved"),)
    we = rewatch.windows("2027-06-15", log(*ed), cfg, desk_wide=True).set_index("template_id").loc["courtesy"]
    assert we.state == "waiting for Dana" and we.on_click and "edited" in we.status
    assert not len(rewatch.reverts_due("2027-06-15", log(*ed), cfg, desk_wide=True))
    assert "Returning owner" in rewatch.banner("2027-06-08", log(), cfg, desk_wide=True)


# ================================================================ M6 marks only after the meeting
def test_m6_a_mark_before_the_meeting_is_refused_and_does_not_count(tmp_path, lcfg):
    m = marks.connect(tmp_path / "m.db")
    for i in range(20):
        marks.book(m, f"P{i}", f"LP{i}", "Nick Ferraro", "2026-12-14 09:00", "2026-12-21 10:00")
        with pytest.raises(ValueError, match="after it has happened"):
            marks.mark(m, lcfg, f"P{i}", "fit", "Nick Ferraro", "2026-12-14 09:01")
    assert marks.proven(m, lcfg, "2026-12-14 09:05") == {"proven": False, "marked": 0, "needed": 20}
    # an early mark already in the table (written before this fix) is not a judgement of the call
    m.executemany("INSERT INTO marks VALUES (?,?,?,?,?)",
                  [(f"P{i}", "fit", None, "Nick Ferraro", "2026-12-14 09:01:00") for i in range(20)])
    m.commit()
    assert not marks.proven(m, lcfg, "2026-12-14 09:05")["proven"]
    for i in range(20):
        marks.mark(m, lcfg, f"P{i}", "fit", "Nick Ferraro", "2026-12-21 11:00")
    assert marks.proven(m, lcfg, "2026-12-21 12:00")["proven"]
    m.close()


# ================================================================ M7 and the Jules-out minors
@pytest.fixture(scope="module")
def jules_out(lcfg, tmp_path_factory):
    tmp = tmp_path_factory.mktemp("k4")
    co = copy.deepcopy(lcfg)
    co["jules"]["jules_out"] = True
    co["jules"]["jules_out_until"] = "2026-12-26"                 # a Saturday
    co["cover_ae"] = {"2026-12-21": "Nick Ferraro", "2026-10-26": "Leila Haddad"}
    df, paths, st = desk.run_day("2026-10-30", write=True, marks_db=tmp / "m.db", outbox=tmp / "out", cfg=co,
                                 at="2026-12-21 09:00")
    return df, paths, st, tmp / "out" / "2026-10-30"


def test_m7_existing_customers_get_no_acknowledgement_while_jules_is_out(jules_out, lcfg):
    df, paths, _, out = jules_out
    am = df[df.lane == "route_to_account_manager"]
    assert len(am) and not any((out / f"ack_{x}.md").exists() for x in am.lead_id)
    assert all((out / f"am_{x}.md").exists() for x in am.lead_id)            # the handoff note stays
    held = df[df.lane.isin(["hold_for_jules", "link"]) & df.source_form.isin(lcfg["gate"]["inbound_forms"])]
    assert len(held) and all((out / f"ack_{x}.md").exists() for x in held.lead_id)


def test_minor_ack_date_rolls_to_the_next_working_day(jules_out):
    _, paths, _, out = jules_out
    ack = next(p for p in paths if p.name.startswith("ack_")).read_text()
    assert "reply on Monday 28 December 2026" in ack and "Saturday" not in ack
    assert drafts.ack_reply({"first_name": "Pat"}, "2026-12-28").count("Monday 28 December 2026") == 1


def test_minor_cover_list_is_keyed_to_the_run_day(jules_out):
    _, paths, _, out = jules_out
    names = [p.name for p in paths if p.name.startswith("cover_")]
    assert names == ["cover_Nick_Ferraro.md"]                     # run on 21 Dec, not the lead's week of 26 Oct
    assert "2026-12-28 as the reply date" in (out / names[0]).read_text()


# ================================================================ minors: Renata's "on"
def test_minor_on_while_links_are_on_is_refused_and_does_not_reset_the_window(tmp_path, lcfg):
    m = marks.connect(tmp_path / "k5.db")
    for i in range(20):
        marks.book(m, f"W{i}", f"LW{i}", "Nick Ferraro", f"2026-11-0{2 + i % 5} 09:00", f"2026-11-{10 + i:02d} 10:00")
    for i in range(18):
        marks.mark(m, lcfg, f"W{i}", "fit", "Nick Ferraro", f"2026-11-{10 + i:02d} 11:00")
    for i in (18, 19):
        marks.mark(m, lcfg, f"W{i}", "not_fit", "Nick Ferraro", f"2026-11-{10 + i:02d} 11:00", "competitor")
    assert marks.state(m, lcfg, "2026-11-30 12:00")["links_on"]
    with pytest.raises(ValueError, match="already on"):
        marks.owner_on(m, lcfg, "Renata Kowalczyk", "2026-11-30 12:05", "fresh start")
    assert marks.since_on(m) is None
    marks.book(m, "W20", "LW20", "Nick Ferraro", "2026-11-30 13:00", "2026-12-01 10:00")
    marks.mark(m, lcfg, "W20", "not_fit", "Nick Ferraro", "2026-12-01 11:00", "competitor")
    assert not marks.state(m, lcfg, "2026-12-01 12:00")["links_on"]          # 3 of the last 20: tripped
    m.close()


def test_minor_on_is_refused_until_late_unmarked_calls_are_marked(tmp_path, lcfg):
    m = marks.connect(tmp_path / "k6.db")
    marks.book(m, "V0", "LV0", "Nick Ferraro", "2026-11-02 09:00", "2026-11-02 10:00")
    marks.mark(m, lcfg, "V0", "not_fit", "Nick Ferraro", "2026-11-02 11:00", "vendor")
    for i in range(3):
        marks.book(m, f"U{i}", f"LU{i}", "Leila Haddad", "2026-11-04 09:00", f"2026-11-06 1{i}:00")   # Friday
    with pytest.raises(ValueError, match="3 call\\(s\\) past the marking deadline"):
        marks.owner_on(m, lcfg, "Renata Kowalczyk", "2026-11-09 09:00", "vendor reviewed")
    for i in range(3):
        marks.mark(m, lcfg, f"U{i}", "fit", "Leila Haddad", "2026-11-09 08:30")
    marks.owner_on(m, lcfg, "Renata Kowalczyk", "2026-11-09 09:00", "vendor reviewed; Friday calls marked")
    assert marks.state(m, lcfg, "2026-11-09 09:01")["links_on"]
    m.close()


# ================================================================ minor: partner field
def test_minor_partner_name_cannot_be_blank_or_punctuation(tmp_path, lcfg):
    m = marks.connect(tmp_path / "p.db")
    for bad in ("", "  ", "-", " - ", "...", "--", "?!", "Not Recorded"):
        with pytest.raises(ValueError, match="required"):
            partners.record(m, lcfg, "LPR", bad, "Jules Tan", "2026-12-14 09:00", source_form="partner_referral")
    partners.record(m, lcfg, "LPR", "Acme Partners", "Jules Tan", "2026-12-14 09:00", source_form="partner_referral")
    assert partners.partner_of(m, "LPR") == "Acme Partners"
    m.close()


def test_minor_template_paths_follow_data_room():
    for f in ("tests/tone_cases.py", "eval/run_eval.py"):
        s = (TOOL / f).read_text()
        assert 'os.environ.get("DATA_ROOM")' in s, f
