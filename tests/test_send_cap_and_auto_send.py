"""Review G (commit 682c67f, COO follow-ups): one test per finding, each failing on 682c67f and passing after.

1. The $25,000 cap is per email: one email per (customer, template) group, never one per invoice; the group total
   must be at or under the cap and any invoice in it that needs a person keeps the whole email on Marcus's click.
2. Day 21, day 45, second reminders and calls are never auto-sent, in either mode.
3. The auto path enforces the batch-approval gates: review flag, auto_send flag, stale or fallback contact, tone,
   holds.
4. "Back to supervised", an auto-revert or supervised mode back on cancels auto sends not yet released; the release
   rechecks graduation and drops (logged auto_cancelled, with the reason) any auto send no longer allowed.
5. The current week blocks the click (edit, skip, tone failure); more than one empty week in a row ends the run.
6. A manual click made before auto went on that day never triggers a revert.
7-10. Release button and Held "Released by" use the signed-in user; one is_dana check, enforced in set_setting;
   plans.py never defaults to "Marcus Bell"; the "over N days" label follows config plan_vp_max_days.
Scratch action log and outbox only; never touches tool/state or tool/outbox. Never sends email.
"""
import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import core_views  # noqa: E402
import engine  # noqa: E402
import graduation  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402

COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]
AS_OF = dt.date(2026, 10, 31)
GROUP = ("INV-25906", "INV-25907")          # C1504, day7 on 31 Oct: one email, $16,320 + $2,500
COURTESY = ["INV-25932", "INV-25935", "INV-25941", "INV-25943", "INV-25944", "INV-25947", "INV-25948", "INV-25953",
            "INV-25956", "INV-25958"]       # courtesy sends on 31 Oct at or under $25,000 that pass every gate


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


def _auto_on(*templates, day="2026-10-01"):
    for t in templates:
        q.log_action(day, f"graduation:{t}", "auto_on", "Dana Ruiz", None, "test")


def _queued_members(day=AS_OF, status="queued") -> set:
    """Every invoice named by a queued email (the lead and the rest of its group)."""
    p = q.pending_sends(day, status)
    groups = p.group_keys.fillna("") if "group_keys" in p.columns else []   # (no such column before review G)
    return {k.split(":")[1] for g in groups for k in g.split(",") if k} | set(p.invoice_id)


def _clicks(b) -> set:
    it = q.marcus_items(b)
    return set(it[it.kind == "send_click"].invoice_id)


def _eml(scratch, day=AS_OF) -> list:
    d = scratch / "outbox" / str(day)
    return sorted(p.name for p in d.glob("*.eml")) if d.exists() else []


# ================================================================ 1. the cap is per email
def test_group_total_over_the_cap_keeps_the_whole_email_on_a_click(scratch, monkeypatch):
    """Each invoice is under a $17,000 cap, the email total ($18,820) is not: nothing in it goes on its own."""
    _auto_on("day7")
    monkeypatch.setattr(graduation, "max_send_amount", lambda cfg=None: 17000.0)
    b = q.load(AS_OF)
    amt = b.unpaid.set_index("invoice_id").amount
    assert amt[GROUP[0]] <= 17000 and amt[GROUP[1]] <= 17000 < amt[GROUP[0]] + amt[GROUP[1]]
    q.run_auto_sends(b)
    assert not (_queued_members() & set(GROUP))
    assert set(GROUP) <= _clicks(q.load(AS_OF))
    assert "over the $17,000 cap" in q.auto_groups(q.load(AS_OF)).set_index("customer_id").loc["C1504"].why_not


def test_one_email_per_group_never_one_per_invoice(scratch):
    _auto_on("day7")
    q.run_auto_sends(q.load(AS_OF))
    p = q.pending_sends(AS_OF)
    rows = p[p.invoice_id.isin(GROUP)]
    assert len(rows) == 1 and rows.iloc[0].group_keys == f"dec:{GROUP[0]}:SEND_STAGE_7,dec:{GROUP[1]}:SEND_STAGE_7"
    qd = q.actions().query("action == 'queued_for_release'")
    assert set(GROUP) <= set(qd.invoice_id)                        # both leave Marcus's list
    assert not (set(GROUP) & _clicks(q.load(AS_OF)))
    q.release(AS_OF)
    files = _eml(scratch)
    assert f"{GROUP[0]}.eml" in files and f"{GROUP[1]}.eml" not in files     # one email
    sent = q.sent_log(AS_OF)
    assert set(GROUP) <= set(sent[sent.action == "auto_sent"].invoice_id)   # each invoice logged as sent


def test_one_invoice_needing_a_person_keeps_the_whole_email(scratch):
    _auto_on("day7")
    b = q.load(AS_OF)
    b.drafts.loc[b.drafts.invoice_id == GROUP[1], ["review_required", "auto_send"]] = [True, False]
    b.drafts.loc[b.drafts.invoice_id == GROUP[1], "review_reason"] = "contact is not active"
    q.run_auto_sends(b)
    assert not (_queued_members() & set(GROUP))
    assert set(GROUP) <= _clicks(b)


def test_cap_counts_the_group_in_desk_wide_automatic_mode(scratch, monkeypatch):
    monkeypatch.setattr(graduation, "max_send_amount", lambda cfg=None: 17000.0)
    q.set_setting("supervised", False, "Dana Ruiz", AS_OF)
    b = q.load(AS_OF)
    q.run_auto_sends(b)
    assert not (_queued_members() & set(GROUP))
    assert set(GROUP) <= _clicks(q.load(AS_OF))


def test_grouped_email_is_dropped_whole_if_one_invoice_is_paid_by_the_release(scratch, monkeypatch):
    _auto_on("day7")
    q.run_auto_sends(q.load(AS_OF))
    real = engine.release_check

    def paid_25907(as_of, pending, *a, **k):
        r = real(as_of, pending, *a, **k)
        m = r.invoice_id == GROUP[1]
        r.loc[m, "released"], r.loc[m, "drop_kind"], r.loc[m, "drop_reason"] = False, "paid", "paid before send: PAY-T"
        return r
    monkeypatch.setattr(engine, "release_check", paid_25907)
    q.release(AS_OF)
    assert f"{GROUP[0]}.eml" not in _eml(scratch)
    a = q.actions().set_index(["invoice_id", "action"])
    assert ("INV-25907", "dropped_at_release") in a.index
    assert ("INV-25906", "auto_cancelled") in a.index                # not paid: back on Marcus's list
    assert GROUP[0] in _clicks(q.load(AS_OF))


# ================================================================ 2. never-eligible templates
DAY21_DAY = dt.date(2026, 10, 15)
DAY21 = ("INV-25760", "INV-25688")          # day 21 sends on 15 Oct, under the cap, tone passed, no review flag


def test_day21_is_never_auto_sent_in_desk_wide_automatic_mode(scratch):
    q.set_setting("supervised", False, "Dana Ruiz", DAY21_DAY)
    b = q.load(DAY21_DAY)
    s = q.send_rows(b).set_index("invoice_id")
    assert set(s.loc[list(DAY21), "template_id"]) == {"day21"} and s.loc[list(DAY21), "tone_pass"].all()
    q.run_auto_sends(b)
    p = q.pending_sends(DAY21_DAY)
    rules = {r for r, _ in graduation.RULE_TEMPLATE}
    tpl = dict(graduation.RULE_TEMPLATE)
    sent = {tpl[k.split(":")[2]] for k in p.item_key if k.startswith("dec:") and k.split(":")[2] in rules}
    assert len(p) and sent <= {"courtesy", "day7", "failed_card"}, sent
    assert not (_queued_members(DAY21_DAY) & set(DAY21))
    assert set(DAY21) <= _clicks(q.load(DAY21_DAY))
    assert q.auto_allowed(DAY21_DAY) == ["courtesy", "day7", "failed_card"]


def test_an_auto_on_row_for_day21_is_ignored(scratch):
    _auto_on("day21", "day45", "second_reminder")      # written straight to the log, not through approve_auto
    q.run_auto_sends(q.load(DAY21_DAY))
    assert not len(q.pending_sends(DAY21_DAY))
    assert q.auto_allowed(DAY21_DAY) == []


def test_never_list_wins_over_config(scratch):
    assert graduation.eligible_templates({"graduation_templates": ["courtesy", "day21", "day45"]}) == ["courtesy"]


# ================================================================ 3. the batch-approval gates
def test_auto_path_enforces_review_contact_and_hold_gates(scratch):
    _auto_on("courtesy")
    b = q.load(AS_OF)
    dr, u = b.drafts, b.unpaid
    dr.loc[dr.invoice_id == "INV-25941", ["review_required"]] = True
    dr.loc[dr.invoice_id == "INV-25941", "review_reason"] = "invoice named in a support ticket"
    dr.loc[dr.invoice_id == "INV-25935", "auto_send"] = False
    u.loc[u.invoice_id == "INV-25948", "contact_is_stale"] = True
    u.loc[u.invoice_id == "INV-25953", "contact_is_fallback"] = True
    dr.loc[dr.invoice_id == "INV-25956", "tone_pass"] = False
    # another invoice of INV-25944's customer is on hold today
    fake = u[u.invoice_id == "INV-25944"].assign(invoice_id="INV-TG-HOLD")
    b.unpaid = pd.concat([u, fake], ignore_index=True)
    hold = b.decisions[b.decisions.invoice_id == "INV-25944"].assign(invoice_id="INV-TG-HOLD", outcome="hold",
                                                                     rule_id="HOLD_DISPUTE")
    b.decisions = pd.concat([b.decisions, hold], ignore_index=True)
    blocked = {"INV-25941", "INV-25935", "INV-25948", "INV-25953", "INV-25956", "INV-25944"}
    q.run_auto_sends(b)
    queued = _queued_members()
    assert queued and not (queued & blocked)
    assert queued == set(COURTESY) - blocked
    assert blocked - {"INV-25956"} <= _clicks(b)          # the tone failure is a tone_fail item instead
    why = q.auto_groups(b).set_index("invoice_id").why_not
    assert why.loc[sorted(blocked)].notna().all()


# ================================================================ 4. switching back cancels the queue
def test_back_to_supervised_cancels_that_templates_queued_auto_sends(scratch):
    _auto_on("courtesy", "day7")
    q.run_auto_sends(q.load(AS_OF))
    assert set(COURTESY) <= _queued_members()
    q.stop_auto(AS_OF, "courtesy", "Dana Ruiz")
    assert not (_queued_members() & set(COURTESY))
    assert set(GROUP) <= _queued_members()                          # day7 is untouched
    c = q.actions().query("action == 'auto_cancelled'")
    assert set(c.invoice_id) == set(COURTESY) and c.note.str.contains("courtesy back to supervised").all()
    assert set(COURTESY) <= _clicks(q.load(AS_OF))                  # each waits for a click again
    q.release(AS_OF)
    assert not ({f"{i}.eml" for i in COURTESY} & set(_eml(scratch)))


def test_release_rechecks_graduation_and_drops_with_a_reason(scratch):
    _auto_on("courtesy")
    q.run_auto_sends(q.load(AS_OF))
    q.log_action(AS_OF, "graduation:courtesy", "auto_off", "Dana Ruiz", None, "written straight to the log")
    r = q.release(AS_OF)
    assert r["released"] == 0 and r["dropped"] == len(COURTESY) and not _eml(scratch)
    c = q.actions().query("action == 'auto_cancelled'")
    assert set(c.invoice_id) == set(COURTESY)
    assert c.note.str.startswith("not sent: courtesy is no longer on auto-send").all()
    assert (q.pending_sends(AS_OF).set_index("invoice_id").loc[COURTESY, "status"] == "dropped").all()


def test_release_rechecks_the_cap(scratch, monkeypatch):
    _auto_on("courtesy")
    q.run_auto_sends(q.load(AS_OF))
    monkeypatch.setattr(graduation, "max_send_amount", lambda cfg=None: 10000.0)
    q.release(AS_OF)
    c = q.actions().query("action == 'auto_cancelled'")
    amt = q.load(AS_OF).unpaid.set_index("invoice_id").amount
    assert set(c.invoice_id) == {i for i in COURTESY if amt[i] > 10000}
    assert c.note.str.contains("over the \\$10,000 auto-send cap").all()


def test_supervised_back_on_cancels_desk_wide_auto_sends(scratch):
    q.set_setting("supervised", False, "Dana Ruiz", AS_OF)
    q.run_auto_sends(q.load(AS_OF))
    n = len(q.pending_sends(AS_OF, "queued").query("item_key.str.startswith('dec:')", engine="python"))
    assert n > 0
    q.set_setting("supervised", True, "Dana Ruiz", AS_OF)
    assert not len(q.pending_sends(AS_OF, "queued").query("item_key.str.startswith('dec:')", engine="python"))


def test_auto_revert_cancels_an_unreleased_queue(scratch):
    _auto_on("courtesy", day="2026-08-03")
    q.log_action("2026-08-04", "dec:INV-25583:SEND_COURTESY", "auto_sent", "system (auto-send, courtesy graduated)",
                 "INV-25583")
    q.run_auto_sends(q.load("2026-08-06"))                       # queued on 6 Aug, never released
    queued = q.pending_sends("2026-08-06", "queued")
    assert len(queued)
    due = q.check_auto_reverts(q.load("2026-08-07"))
    assert list(due.template_id) == ["courtesy"]
    assert not len(q.pending_sends("2026-08-06", "queued"))
    c = q.actions().query("action == 'auto_cancelled'")
    assert set(queued.invoice_id) <= set(c.invoice_id) and (c.user == graduation.REVERT_USER).all()


# ================================================================ 5. current week and empty weeks
MONDAYS = [dt.date(2026, 8, 3), dt.date(2026, 8, 10), dt.date(2026, 8, 17), dt.date(2026, 8, 24)]
CHECK_DAY = dt.date(2026, 9, 2)   # Wednesday; the four August weeks are complete, this week started 31 Aug


def _week(monday, n, rule="SEND_COURTESY", tag="G"):
    return [(f"{monday + dt.timedelta(days=i % 5)}T10:00:00", f"INV-T{tag}{monday:%m%d}{i:02d}", "sent_on_click",
             "Marcus Bell", "", f"dec:INV-T{tag}{monday:%m%d}{i:02d}:{rule}") for i in range(n)]


def _track(con, cfg, rows, day=CHECK_DAY):
    return graduation.tracker(day, con, log(*rows), None, None, cfg).set_index("template_id").loc["courtesy"]


def test_clean_run_is_eligible_as_a_control(con, cfg):
    assert _track(con, cfg, sum((_week(m, 8) for m in MONDAYS), [])).can_approve


@pytest.mark.parametrize("row", [
    ("2026-09-01T10:00:00", "INV-GE", "edited_and_approved", "Marcus Bell", "", "dec:INV-GE:SEND_COURTESY"),
    ("2026-09-02T09:00:00", "INV-GS", "skipped", "Marcus Bell", "", "dec:INV-GS:SEND_COURTESY"),
    ("2026-09-01T08:00:00", "INV-GT", "tone_failed", "system (tone guard)", "T1", "tone:INV-GT:courtesy"),
], ids=["edit", "skip", "tone"])
def test_a_problem_this_week_blocks_the_click(con, cfg, row):
    c = _track(con, cfg, sum((_week(m, 8) for m in MONDAYS), []) + [row])
    assert c.weeks_in_row == 4 and not c.can_approve and c.status.startswith("supervised")


def test_a_chase_this_week_blocks_the_click(con, cfg):
    # INV-25583: a courtesy note on 4 Aug chased a payer (PAY-65447 received that day); checked on 6 Aug, when the
    # four clean weeks before were July's
    july = [dt.date(2026, 7, 6), dt.date(2026, 7, 13), dt.date(2026, 7, 20), dt.date(2026, 7, 27)]
    chase = [("2026-08-04T17:00:00", "INV-25583", "sent_on_click", "Marcus Bell", "", "dec:INV-25583:SEND_COURTESY")]
    c = _track(con, cfg, sum((_week(m, 8) for m in july), []) + chase, day=dt.date(2026, 8, 6))
    assert c.weeks_in_row == 4 and c.chased == 1 and not c.can_approve


def test_two_empty_weeks_end_the_run(con, cfg):
    # sends in 6 and 13 Jul, nothing on 20 and 27 Jul, then 3, 10 and 24 Aug (17 Aug alone is one quiet week)
    weeks = [dt.date(2026, 7, 6), dt.date(2026, 7, 13), dt.date(2026, 8, 3), dt.date(2026, 8, 10), dt.date(2026, 8, 24)]
    c = _track(con, cfg, sum((_week(m, 8) for m in weeks), []))
    assert c.weeks_in_row == 3 and str(c.since_week)[:10] == "2026-08-03" and not c.can_approve


def test_a_run_that_stopped_weeks_ago_does_not_count(con, cfg):
    july = [dt.date(2026, 7, 6), dt.date(2026, 7, 13), dt.date(2026, 7, 20), dt.date(2026, 7, 27)]
    c = _track(con, cfg, sum((_week(m, 8) for m in july), []))     # nothing in August
    assert c.weeks_in_row == 0 and not c.can_approve


def test_one_quiet_week_still_neither_counts_nor_breaks(con, cfg):
    weeks = [dt.date(2026, 7, 27), dt.date(2026, 8, 3), dt.date(2026, 8, 10), dt.date(2026, 8, 24)]
    assert _track(con, cfg, sum((_week(m, 8) for m in weeks), [])).weeks_in_row == 4


def test_rules_doc_states_the_empty_week_rule():
    doc = (TOOL / "docs" / "rules.md").read_text()
    assert "two or more empty weeks in a row" in doc and "graduation_max_empty_weeks" in doc


# ================================================================ 6. a click before auto went on
def _payer_send(approved_at, action="sent_on_click"):
    """INV-25583's courtesy note on 4 Aug (PAY-65447 received that day): a payer chase."""
    return [(approved_at, "INV-25583", "queued_for_release", "Marcus Bell",
             f"{action}, to a@x.example, queued for 17:00 release", "dec:INV-25583:SEND_COURTESY"),
            ("2026-08-04T17:00:00", "INV-25583", action, "Marcus Bell", "", "dec:INV-25583:SEND_COURTESY")]


def test_a_click_before_auto_went_on_that_day_does_not_revert(con, cfg):
    on = [("2026-08-04T14:00:00", None, "auto_on", "Dana Ruiz", "", "graduation:courtesy")]
    due = graduation.reverts_due(dt.date(2026, 8, 7), con, log(*(on + _payer_send("2026-08-04T09:00:00"))), None, None, cfg)
    assert not len(due)


def test_an_auto_send_after_auto_went_on_that_day_still_reverts(con, cfg):
    on = [("2026-08-04T14:00:00", None, "auto_on", "Dana Ruiz", "", "graduation:courtesy")]
    due = graduation.reverts_due(dt.date(2026, 8, 7), con,
                                 log(*(on + _payer_send("2026-08-04T15:00:00", "auto_sent"))), None, None, cfg)
    assert list(due.template_id) == ["courtesy"]


# ================================================================ 7. the release button and Held use the signed-in user
def test_release_button_drop_records_ravi_covering_for_marcus(scratch):
    b = q.load(AS_OF)
    paid = "INV-25867"                                     # PAY-65808 lands on 31 Oct
    it = q.marcus_items(b).query("invoice_id == @paid").iloc[0]
    dr = b.drafts[b.drafts.invoice_id == paid].iloc[0]
    q.queue_send(AS_OF, paid, it.item_key, "sent_on_click", "Ravi Quill", dr.to_name, dr.to_email, dr.subject, dr.body)
    q.release(AS_OF, "Ravi Quill", via="release button")
    d = q.actions().query("action == 'dropped_at_release'").iloc[0]
    assert d.user == "Ravi Quill" and d.covering_for == "Marcus Bell" and d.note.endswith("(release button)")


def test_app_release_button_and_held_form_use_the_signed_in_user():
    src = (TOOL / "app.py").read_text()
    assert 'q.release(as_of, user, via="release button")' in src
    assert 'text_input("Released by", value=user, disabled=True' in src and "who = user" in src


# ================================================================ 8. one Dana check, enforced server-side
def test_is_dana_is_an_identity_check():
    assert q.is_dana("Dana Ruiz") and q.is_dana("dana") and q.is_dana(" DANA RUIZ ")
    for who in ("Danaher Smith", "Dana Smith", "Ravi Quill", "Marcus Bell", "", None):
        assert not q.is_dana(who), who


def test_dana_only_actions_refuse_a_lookalike_name(scratch):
    with pytest.raises(ValueError):
        q.approve_plan(AS_OF, "C1407", "Danaher Smith")
    with pytest.raises(ValueError):
        q.stop_auto(AS_OF, "courtesy", "Danaher Smith")
    for who in ("Marcus Bell", "Ravi Quill", "Danaher Smith"):
        with pytest.raises(ValueError):
            q.set_setting("supervised", False, who, AS_OF)
    assert q.setting("supervised")
    q.set_setting("supervised", False, "Dana Ruiz", AS_OF)
    assert not q.setting("supervised")
    b = q.load(AS_OF)
    assert not q.sees_top50("Danaher Smith", b.unpaid) and q.sees_top50("Dana Ruiz", b.unpaid)


def test_no_substring_dana_checks_left():
    for path in (TOOL / "app.py", TOOL / "collections" / "queue_data.py"):
        src = path.read_text()
        assert 'startswith("dana")' not in src and '"dana" in' not in src and '"dana" not in' not in src, path.name


# ================================================================ 9. no hardcoded CLI user
def test_plans_import_never_defaults_to_marcus(scratch, monkeypatch):
    monkeypatch.setattr(plans, "DEFAULT_DEST", scratch / "payment_plans.csv")
    monkeypatch.delenv("COLLECTIONS_USER", raising=False)
    assert plans.main(["import", str(plans.FIXTURE)]) == 1
    assert not (q.actions().action == "plans_imported").any()
    monkeypatch.setenv("COLLECTIONS_USER", "Ravi Quill")
    assert plans.main(["import", str(plans.FIXTURE)]) == 0
    a = q.actions().query("action == 'plans_imported'").iloc[0]
    assert a.user == "Ravi Quill" and a.covering_for == "Marcus Bell"
    assert plans.main(["import", str(plans.FIXTURE), "--user", "Dana Ruiz"]) == 0
    assert q.actions().query("action == 'plans_imported'").user.tolist() == ["Ravi Quill", "Dana Ruiz"]


# ================================================================ 10. the label follows the threshold
def test_plan_label_follows_config_threshold():
    pl = plans.read(plans.FIXTURE)
    s = plans.summary(pl, {"plan_vp_max_days": 30})
    flagged = s[s.needs_vp_approval == True]  # noqa: E712
    assert len(flagged) and flagged.approval_note.str.startswith("over 30 days: needs CFO approval").all()
    assert plans.approval_label(90) == "over 90 days: needs CFO approval (currently the CEO)"
    assert "'; over 90 days" not in (TOOL / "collections" / "engine.py").read_text()
    assert "over 90 days" not in (TOOL / "app.py").read_text()


def test_no_dashes_in_this_file():
    assert chr(0x2014) not in Path(__file__).read_text() and chr(0x2013) not in Path(__file__).read_text()


# ================================================================ holiday weeks (Maya, 4 Dec 2026)
DEC = [dt.date(2026, 11, 30), dt.date(2026, 12, 7), dt.date(2026, 12, 14), dt.date(2026, 12, 21),
       dt.date(2026, 12, 28), dt.date(2027, 1, 4), dt.date(2027, 1, 11)]
JAN_CHECK = dt.date(2027, 1, 20)   # Wednesday; this week started 18 Jan


def test_config_names_the_two_holiday_weeks(cfg):
    assert graduation.excluded_weeks(cfg) == [dt.date(2026, 12, 21), dt.date(2026, 12, 28)]


def test_holiday_weeks_neither_count_nor_break_nor_use_up_the_empty_week(con, cfg):
    # sends 7 and 14 Dec, the two holiday weeks empty, 4 Jan empty (the one quiet week allowed), then 11 Jan
    weeks = [DEC[1], DEC[2], DEC[6]]
    c = _track(con, cfg, sum((_week(m, 12, tag="H") for m in weeks), []), day=JAN_CHECK)
    assert c.weeks_in_row == 3 and str(c.since_week)[:10] == "2026-12-07"
    assert c.holiday_weeks == "21 Dec, 28 Dec"
    # without the holiday rule the same log ends the run at 11 Jan (three empty weeks in a row)
    c = _track(con, dict(cfg, graduation_excluded_weeks=[]), sum((_week(m, 12, tag="H") for m in weeks), []),
               day=JAN_CHECK)
    assert c.weeks_in_row == 1 and pd.isna(c.holiday_weeks)


def test_sends_in_a_holiday_week_do_not_count_but_an_edit_there_still_breaks(con, cfg):
    # review I, M6: a holiday week is left out of the count only; an edit in it still resets the run
    weeks = [DEC[0], DEC[1], DEC[2], DEC[3], DEC[4], DEC[5]]
    rows = sum((_week(m, 8, tag="J") for m in weeks), [])
    clean = _track(con, cfg, rows, day=dt.date(2027, 1, 13))
    assert clean.weeks_in_row == 4 and clean.clean_sends == 32           # 30 Nov, 7 and 14 Dec, 4 Jan
    rows.append(("2026-12-22T10:00:00", "INV-HE", "edited_and_approved", "Marcus Bell", "", "dec:INV-HE:SEND_COURTESY"))
    c = _track(con, cfg, rows, day=dt.date(2027, 1, 13))
    assert c.weeks_in_row == 1 and c.clean_sends == 8                    # only 4 Jan, after the edit
    assert str(c.since_week)[:10] == "2027-01-04"


def test_the_app_shows_holiday_week_not_counted():
    src = (TOOL / "app.py").read_text()
    assert "Holiday week, not counted" in src
    assert "graduation_excluded_weeks" in (TOOL / "docs" / "rules.md").read_text()
