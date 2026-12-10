"""COO follow-ups (4 Dec 2026), with Maya's two additions.

1. Courtesy thank-you: a payment that crossed a courtesy note (pre-due) gets a plain thank-you for paying, no "please
   ignore our reminder" line (template payment_crossed_courtesy). After an overdue reminder the note keeps "crossed
   with your payment". Both pass the tone guard.
2. Backup user: Ravi Quill (FP&A Analyst) works Marcus's queue, same view rules (no top 50), with a "covering for
   Marcus" banner. Anyone can use the off switch; Dana owns it. Every action logs who did it.
3. Graduation tracker (collections/graduation.py): per template (courtesy, day7, failed_card), weeks in a row of
   clean approvals, at least 30 clean sends (Maya), payers or disputers chased and tone failures (0 required). Dana's
   click turns on auto for that template only; a later wrong chase reverts it. A reminder over $25,000 always waits
   for Marcus's click (Maya). Auto sends still go through the 17:00 release.
Uses a scratch action log and outbox; never touches tool/state or tool/outbox. Never sends email.
"""
import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import core_views  # noqa: E402
import crossed  # noqa: E402
import engine  # noqa: E402
import graduation  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import ticket_signals as ts  # noqa: E402

COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]
AS_OF = dt.date(2026, 10, 31)


def log(*rows) -> pd.DataFrame:
    return pd.DataFrame(list(rows), columns=COLS) if rows else pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return dict(engine.load_config(), sends_enabled=True)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


# ================================================================ 1. courtesy thank-you
COURTESY_INV, COURTESY_PAY = "INV-25587", "PAY-65437"   # due 10 Aug; wire received 1 Aug, applied 4 Aug
OVERDUE_INV, OVERDUE_PAY = "INV-25508", "PAY-65470"     # due 21 Jul; ACH received 9 Aug, applied 10 Aug


def _sent(day, inv, rule):
    return (f"{day}T17:00:00", inv, "sent_on_click", "Marcus Bell", "", f"dec:{inv}:{rule}")


def test_payment_crossing_a_courtesy_note_gets_the_courtesy_template(con, cfg):
    c = crossed.candidates(dt.date(2026, 8, 5), con, log(_sent("2026-07-31", COURTESY_INV, "SEND_COURTESY")),
                           None, cfg).set_index("invoice_id")
    assert c.loc[COURTESY_INV, "reminder_kind"] == "courtesy"
    assert c.loc[COURTESY_INV, "template_id"] == crossed.COURTESY_TEMPLATE_ID == "payment_crossed_courtesy"
    # pre-due counts as a courtesy note even when the log names another rule (sent 31 Jul, due 10 Aug)
    c = crossed.candidates(dt.date(2026, 8, 5), con, log(_sent("2026-07-31", COURTESY_INV, "SEND_STAGE_7")),
                           None, cfg).set_index("invoice_id")
    assert c.loc[COURTESY_INV, "reminder_kind"] == "courtesy"


def test_payment_crossing_an_overdue_reminder_keeps_the_crossed_template(con, cfg):
    c = crossed.candidates(dt.date(2026, 8, 11), con, log(_sent("2026-08-08", OVERDUE_INV, "SEND_STAGE_7")),
                           None, cfg).set_index("invoice_id")
    assert c.loc[OVERDUE_INV, "payment_id"] == OVERDUE_PAY
    assert c.loc[OVERDUE_INV, "reminder_kind"] == "overdue" and c.loc[OVERDUE_INV, "template_id"] == "payment_crossed"


def test_courtesy_thank_you_has_no_ignore_line_and_passes_the_tone_guard(con):
    u = core_views.invoice_state(dt.date(2026, 8, 5), con)
    s, body, ok, flags = crossed.draft({"reminder_date": "2026-07-31", "received_date": "2026-08-01",
                                        "reminder_kind": "courtesy"}, u[u.invoice_id == COURTESY_INV])
    assert ok, flags
    assert "Thank you for paying" in body and "Thank you" in s
    for gone in ("ignore", "crossed", "reminder", "Sorry"):
        assert gone not in body, gone
    assert "\u2014" not in body and "\u2013" not in body and "past due" not in body


def test_overdue_crossed_note_keeps_its_wording_and_passes_the_tone_guard(con):
    u = core_views.invoice_state(dt.date(2026, 8, 11), con)
    s, body, ok, flags = crossed.draft({"reminder_date": "2026-08-08", "received_date": "2026-08-09",
                                        "reminder_kind": "overdue"}, u[u.invoice_id == OVERDUE_INV])
    assert ok, flags
    assert "crossed with your payment, so please ignore it" in body and "\u2014" not in body


def test_both_crossed_templates_have_no_dashes():
    for tid in crossed.TEMPLATES.values():
        tpl = (TOOL / "templates" / f"{tid}.md").read_text()
        assert "\u2014" not in tpl and "\u2013" not in tpl, tid


def test_courtesy_thank_you_through_the_queue_and_release(scratch):
    q.log_action("2026-07-31", f"dec:{COURTESY_INV}:SEND_COURTESY", "sent_on_click", "Marcus Bell", COURTESY_INV)
    day = dt.date(2026, 8, 5)
    b = q.load(day)
    row = q.crossed_rows(b).set_index("item_key").loc[f"crossed:{COURTESY_INV}"]
    assert row.reminder_kind == "courtesy" and row.template_id == "payment_crossed_courtesy"
    q.queue_crossed(day, {**row.to_dict(), "item_key": f"crossed:{COURTESY_INV}"}, "sent_on_click", "Ravi Quill")
    assert not (scratch / "outbox").exists()
    assert q.release(day)["released"] == 1
    eml = (scratch / "outbox" / str(day) / f"{COURTESY_INV}.eml").read_text()
    assert "Thank you for paying" in eml and "ignore" not in eml


# ================================================================ 2. backup user
def test_ravi_is_on_the_user_switch_and_covers_for_marcus():
    assert q.known_users() == ["Marcus Bell", "Ravi Quill", "Dana Ruiz"]
    bk = q.backup_of("ravi quill")
    assert bk == {"name": "Ravi Quill", "role": "FP&A Analyst", "covers": "Marcus Bell"}
    assert q.acting_as("Ravi Quill") == "Marcus Bell" and q.acting_as("Dana Ruiz") == "Dana Ruiz"
    banner = q.covering_banner("Ravi Quill")
    assert "covering for Marcus" in banner and "FP&A Analyst" in banner and "no top 50" in banner
    assert q.covering_banner("Marcus Bell") is None and q.covering_banner("Dana Ruiz") is None


def test_ravi_gets_marcus_view_rules_no_top_50(scratch):
    b = q.load(AS_OF)
    assert not q.sees_top50("Ravi Quill", b.unpaid) and not q.sees_top50("Marcus Bell", b.unpaid)
    assert q.sees_top50("Dana Ruiz", b.unpaid)
    top = set(b.unpaid[b.unpaid.is_top50.fillna(False)].invoice_id)
    assert not (set(q.marcus_items(b).invoice_id.dropna()) & top)


def test_ravi_has_marcus_rights_but_not_danas(scratch):
    assert q.may_hold_account("Ravi Quill") and q.may_hold_account("Marcus Bell")
    q.hold_account(AS_OF, "C1407", "Ravi Quill")
    with pytest.raises(ValueError):
        q.approve_plan(AS_OF, "C1407", "Ravi Quill")
    with pytest.raises(ValueError):
        q.stop_auto(AS_OF, "courtesy", "Ravi Quill")


def test_every_action_logs_who_did_it(scratch):
    with pytest.raises(ValueError):
        q.log_action(AS_OF, "x", "done", "")
    with pytest.raises(ValueError):
        q.log_action(AS_OF, "x", "done", None)
    q.log_action(AS_OF, "dec:INV-1:SEND_STAGE_7", "skipped", "Ravi Quill", "INV-1")
    q.log_action(AS_OF, "dec:INV-2:SEND_STAGE_7", "skipped", "Marcus Bell", "INV-2")
    q.set_setting("sending_paused", True, "Ravi Quill", AS_OF)        # anyone can use the off switch
    a = q.actions().set_index("item_key")
    assert a.loc["dec:INV-1:SEND_STAGE_7", "user"] == "Ravi Quill"
    assert a.loc["dec:INV-1:SEND_STAGE_7", "covering_for"] == "Marcus Bell"
    assert pd.isna(a.loc["dec:INV-2:SEND_STAGE_7", "covering_for"])
    assert a.loc["setting:sending_paused", "user"] == "Ravi Quill" and q.setting("sending_paused")


def test_off_switch_owner_is_dana():
    assert q.switch_owner() == "Dana Ruiz"


def test_app_shows_the_covering_banner_and_switch_owner(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Ravi Quill"
    at.run()
    assert not at.exception
    assert any(m.value == "**Ravi Quill**" for m in at.sidebar.markdown)   # v2: signed in, no name dropdown
    text = " ".join(m.value for m in at.markdown)
    assert "Ravi Quill (FP&A Analyst) is covering for Marcus" in text
    assert any("Owner: Dana Ruiz" in c.value for c in at.sidebar.caption)
    assert at.sidebar.toggle(key="tg_sending_on").label == "Sending on" and not at.sidebar.toggle(key="tg_sending_on").disabled     # anyone can use the off switch
    assert at.sidebar.toggle(key="tg_supervised").disabled                                               # supervised mode is Dana's
    # a click by Ravi is logged as Ravi
    send = [btn for btn in at.button if btn.key and btn.key.startswith("dec:") and btn.key.endswith("go")
            and btn.label == "Send"]
    at = send[0].click().run()
    assert not at.exception
    a = q.actions()
    qd = a[a.action == "queued_for_release"]
    assert list(qd.user) == ["Ravi Quill"] and list(qd.covering_for) == ["Marcus Bell"]


# ================================================================ 3. graduation tracker
MONDAYS = [dt.date(2026, 8, 3), dt.date(2026, 8, 10), dt.date(2026, 8, 17), dt.date(2026, 8, 24)]
CHECK_DAY = dt.date(2026, 9, 1)   # Tuesday: the four August weeks are complete


def _week(monday, n, rule="SEND_COURTESY", action="sent_on_click", tag="A"):
    """n sends to made-up invoices (no receipt, no ticket): clean by construction."""
    return [(f"{monday + dt.timedelta(days=i % 5)}T10:00:00", f"INV-T{tag}{monday:%m%d}{i:02d}", action, "Marcus Bell",
             "", f"dec:INV-T{tag}{monday:%m%d}{i:02d}:{rule}") for i in range(n)]


def _track(con, cfg, rows, day=CHECK_DAY, cands=None, signals=None):
    return graduation.tracker(day, con, log(*rows), cands, signals, cfg).set_index("template_id")


def test_four_clean_weeks_and_30_sends_make_a_template_eligible(con, cfg):
    rows = sum((_week(m, 8) for m in MONDAYS), [])
    t = _track(con, cfg, rows)
    c = t.loc["courtesy"]
    assert (c.weeks_in_row, c.clean_sends, c.min_clean_sends, c.chased, c.tone_failures) == (4, 32, 30, 0, 0)
    assert c.status == "eligible: approve auto-send" and c.can_approve
    assert t.loc["day7", "weeks_in_row"] == 0 and not t.loc["day7", "can_approve"]   # per template


def test_four_clean_weeks_below_30_sends_are_not_enough(con, cfg):
    t = _track(con, cfg, sum((_week(m, 7) for m in MONDAYS), []))
    c = t.loc["courtesy"]
    assert c.weeks_in_row == 4 and c.clean_sends == 28 and not c.can_approve
    assert c.status == "supervised: 4 of 4 weeks, 28 of 30 clean sends"


def test_floor_comes_from_config(con, cfg):
    t = graduation.tracker(CHECK_DAY, con, log(*sum((_week(m, 7) for m in MONDAYS), [])), None, None,
                           dict(cfg, graduation_min_clean_sends=20)).set_index("template_id")
    assert t.loc["courtesy", "can_approve"] and t.loc["courtesy", "min_clean_sends"] == 20
    assert graduation.min_clean_sends(engine.load_config()) == 30


def test_three_weeks_are_not_enough_and_the_current_week_does_not_count(con, cfg):
    rows = sum((_week(m, 12) for m in MONDAYS[:3]), []) + _week(dt.date(2026, 8, 31), 12)
    c = _track(con, cfg, rows).loc["courtesy"]
    assert c.weeks_in_row == 3 and c.clean_sends == 36 and not c.can_approve
    assert c.status.startswith("supervised: 3 of 4 weeks")


def test_an_edit_or_a_skip_breaks_the_run(con, cfg):
    edit = [("2026-08-11T10:00:00", "INV-E1", "edited_and_approved", "Marcus Bell", "", "dec:INV-E1:SEND_COURTESY")]
    c = _track(con, cfg, sum((_week(m, 20) for m in MONDAYS), []) + edit).loc["courtesy"]
    assert c.weeks_in_row == 2 and str(c.since_week)[:10] == "2026-08-17" and not c.can_approve
    skip = [("2026-08-25T10:00:00", "INV-S1", "skipped", "Marcus Bell", "", "dec:INV-S1:SEND_COURTESY")]
    assert _track(con, cfg, sum((_week(m, 20) for m in MONDAYS), []) + skip).loc["courtesy", "weeks_in_row"] == 0
    # the edit counts even if the click was only queued (logged as queued_for_release with the kind first)
    q_edit = [("2026-08-26T10:00:00", "INV-E2", "queued_for_release", "Marcus Bell",
               "edited_and_approved, to a@x.example, queued for 17:00 release", "dec:INV-E2:SEND_COURTESY")]
    assert _track(con, cfg, sum((_week(m, 20) for m in MONDAYS), []) + q_edit).loc["courtesy", "weeks_in_row"] == 0


def test_a_week_with_no_send_neither_counts_nor_breaks(con, cfg):
    rows = sum((_week(m, 8) for m in (MONDAYS[0], MONDAYS[1], MONDAYS[3])), []) + _week(dt.date(2026, 7, 27), 8)
    assert _track(con, cfg, rows).loc["courtesy", "weeks_in_row"] == 4


def test_a_payer_chased_in_the_window_blocks_graduation(con, cfg):
    # INV-25583: courtesy note sent 4 Aug, PAY-65447 received 4 Aug (applied 6 Aug): a payer chase
    chase = [("2026-08-04T17:00:00", "INV-25583", "sent_on_click", "Marcus Bell", "", "dec:INV-25583:SEND_COURTESY")]
    c = _track(con, cfg, sum((_week(m, 8) for m in MONDAYS), []) + chase).loc["courtesy"]
    assert c.weeks_in_row == 4 and c.chased == 1 and "INV-25583 (payer" in c.chased_cases and not c.can_approve
    assert "chased" in c.status


def test_a_disputer_chased_is_found_by_the_ticket_read(con, cfg):
    # T880432 disputes INV-25539, created 19 Aug 09:34: a send that day (released at 17:00) chased a disputer
    sig = ts.ticket_signals(CHECK_DAY, con, mode="rules", cfg=cfg)
    w = graduation.wrong_chases(CHECK_DAY, con, log(_sent("2026-08-19", "INV-25539", "SEND_STAGE_7")), None, sig, cfg)
    assert list(zip(w.invoice_id, w.chase, w.template_id)) == [("INV-25539", "disputer", "day7")]
    assert "T880432" in w.evidence.iloc[0]
    before = graduation.wrong_chases(CHECK_DAY, con, log(_sent("2026-08-18", "INV-25539", "SEND_STAGE_7")), None, sig, cfg)
    assert not len(before)


def test_a_tone_failure_in_the_window_blocks_graduation(con, cfg):
    tf = [("2026-08-12T08:00:00", "INV-X", "tone_failed", "system (tone guard)", "T1 threat", "tone:INV-X:courtesy")]
    c = _track(con, cfg, sum((_week(m, 8) for m in MONDAYS), []) + tf).loc["courtesy"]
    assert c.tone_failures == 1 and not c.can_approve and "tone" in c.status


def test_day21_day45_and_calls_are_never_eligible(con, cfg):
    rows = sum((_week(m, 10, rule) for m in MONDAYS for rule in ("SEND_STAGE_21", "SEND_STAGE_45")), [])
    t = _track(con, cfg, rows)
    for tid in ("day21", "day45", "second_reminder", "calls"):
        assert t.loc[tid, "status"] == "never eligible" and not t.loc[tid, "can_approve"], tid
    assert list(t.index[:3]) == ["courtesy", "day7", "failed_card"]


def _graduate(scratch_day=CHECK_DAY, rule="SEND_COURTESY"):
    for r in sum((_week(m, 8, rule) for m in MONDAYS), []):
        q.log_action(r[0][:10], r[5], r[2], r[3], r[1])


def test_dana_approves_auto_for_that_template_only(scratch):
    _graduate()
    b = q.load(CHECK_DAY)
    for who in ("Marcus Bell", "Ravi Quill"):
        with pytest.raises(ValueError):
            q.approve_auto(b, "courtesy", who)
    with pytest.raises(ValueError):
        q.approve_auto(b, "day7", "Dana Ruiz")        # not eligible yet
    with pytest.raises(ValueError):
        q.approve_auto(b, "day21", "Dana Ruiz")       # never eligible
    q.approve_auto(b, "courtesy", "Dana Ruiz")
    assert q.auto_templates(CHECK_DAY) == ["courtesy"]
    a = q.actions().query("action == 'auto_on'").iloc[0]
    assert a.user == "Dana Ruiz" and a.item_key == "graduation:courtesy" and "32 clean sends" in a.note
    t = q.graduation_tracker(q.load(CHECK_DAY)).set_index("template_id")
    assert t.loc["courtesy", "auto_on"] and t.loc["courtesy", "status"].startswith("auto-send on since")
    assert q.setting("supervised")                     # the desk stays supervised


def test_graduated_template_is_queued_for_the_release_and_others_wait(scratch):
    q.log_action("2026-10-01", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    b = q.load(AS_OF)
    want = q.send_rows(b)
    n = q.run_auto_sends(b)
    p = q.pending_sends(AS_OF, "queued")
    cour = want[(want.template_id == "courtesy") & want.tone_pass.astype(bool) & (want.amount <= 25000)]
    assert n == len(cour) > 0 and set(p.invoice_id) == set(cour.invoice_id)
    assert set(p.action) == {"auto_sent"} and set(p.user) == {"system (auto-send, courtesy graduated)"}
    assert not (scratch / "outbox").exists()                      # nothing sent before the 17:00 release
    left = q.marcus_items(q.load(AS_OF))
    clicks = left[left.kind == "send_click"]
    assert not (set(clicks.invoice_id) & set(cour.invoice_id))     # off Marcus's clicks
    assert set(want[want.template_id != "courtesy"].invoice_id) <= set(left.invoice_id)   # day7 etc. still wait
    r = q.release(AS_OF)                                           # the release rechecks them like any send
    assert r["released"] + r["dropped"] == n


def test_reminder_over_25000_always_waits_for_a_click(scratch, monkeypatch):
    """Review G: the cap is on the email (the customer group total), not on each invoice."""
    assert graduation.max_send_amount(engine.load_config()) == 25000
    q.log_action("2026-10-01", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    q.log_action("2026-10-01", "graduation:day7", "auto_on", "Dana Ruiz", None, "test")
    b = q.load(AS_OF)
    g0 = q.auto_groups(b)
    ok = g0[g0.why_not.isna()]
    # set the cap between the smallest and largest of today's auto-eligible email totals so both sides are exercised
    cap = float(sorted(ok.total)[len(ok) // 2])
    monkeypatch.setattr(graduation, "max_send_amount", lambda cfg=None: cap)
    g = q.auto_groups(b)

    def members(df):
        return {k.split(":")[1] for keys in df.group_keys for k in keys.split(",")}
    over = members(g[(g.total > cap) & g.why_not.fillna("").str.contains("cap")])
    q.run_auto_sends(b)
    p = q.pending_sends(AS_OF)
    queued = members(p)
    assert over and queued == members(g[g.why_not.isna()]) and not (queued & over)
    assert (sql_tot := g.set_index("invoice_id").loc[list(p.invoice_id), "total"]).le(cap).all(), sql_tot
    clicks = q.marcus_items(q.load(AS_OF))
    assert over <= set(clicks[clicks.kind == "send_click"].invoice_id)     # still on Marcus's click
    # the same cap holds in the desk-wide automatic mode
    q.set_setting("supervised", False, "Dana Ruiz", AS_OF)
    q.run_auto_sends(q.load(AS_OF))
    assert not (members(q.pending_sends(AS_OF)) & over)
    clicks = q.marcus_items(q.load(AS_OF))
    assert over <= set(clicks[clicks.kind == "send_click"].invoice_id)


def test_wrong_chase_reverts_the_template_to_supervised(scratch, cfg):
    q.log_action("2026-08-03", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    q.log_action("2026-08-03", "graduation:day7", "auto_on", "Dana Ruiz", None, "test")
    # 4 Aug: auto sends a courtesy note to INV-25583, whose payment PAY-65447 was received that day
    q.log_action("2026-08-04", "dec:INV-25583:SEND_COURTESY", "auto_sent", "system (auto-send, courtesy graduated)",
                 "INV-25583")
    assert q.auto_templates("2026-08-04") == ["courtesy", "day7"]
    b = q.load("2026-08-07")                                   # the ledger applied PAY-65447 on 6 Aug
    due = q.check_auto_reverts(b)
    assert list(due.template_id) == ["courtesy"]
    rv = q.actions().query("action == 'auto_reverted'")
    assert len(rv) == 1 and rv.iloc[0].user == graduation.REVERT_USER and rv.iloc[0].invoice_id == "INV-25583"
    assert "wrong chase: INV-25583" in rv.iloc[0].note and "payer" in rv.iloc[0].note
    assert q.auto_templates("2026-08-07") == ["day7"]          # only that template reverts
    assert not len(q.check_auto_reverts(q.load("2026-08-07")))  # logged once
    banner = q.recent_reverts("2026-08-07")
    assert list(banner.template_id) == ["courtesy"]
    t = q.graduation_tracker(q.load("2026-08-07")).set_index("template_id")
    assert not t.loc["courtesy", "auto_on"] and t.loc["courtesy", "weeks_in_row"] == 0   # the run restarts


def test_revert_banner_shows_in_the_app(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    q.log_action("2026-10-20", "graduation:courtesy", "auto_on", "Dana Ruiz", None, "test")
    q.log_action("2026-10-30", "graduation:courtesy", "auto_reverted", graduation.REVERT_USER, "INV-1",
                 "wrong chase: INV-1 sent 29 Oct to a payer (paid by PAY-1); back to supervised")
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = "Dana Ruiz"
    at.query_params["screen"] = "dana"
    at.run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "Auto-send for courtesy reverted to supervised" in text
    assert "Graduation to auto-send" in text and "never eligible" in text and "of 30 clean sends" in text


def test_ai_off_and_no_email_by_default():
    assert q.AI_MODE == "off" or q.AI_MODE == __import__("os").environ.get("COLLECTIONS_AI")
    src = (TOOL / "collections" / "graduation.py").read_text()
    for banned in ("smtplib", "write_eml", "anthropic", "\u2014"):
        assert banned not in src, banned
