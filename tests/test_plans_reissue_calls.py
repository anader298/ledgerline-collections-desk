"""The COO's 2026-12-04 answers, end to end through B's engine and E's queue.

1. Payment plans: one-click account hold "payment plan" (Marcus or Dana), and the optional plan importer
   (instalments on time keep reminders off; a missed instalment is a review for Marcus, never a send).
2. Reissued invoices: "replaced by INV-x" stops the old one, moves its holds, restarts the clock.
3. Call routing: $5,000 or more to Dana, under $1,000 one second email (never for a held, disputed,
   top-50 or paused account), the rest with Marcus.
The plan fixture is made up (fixtures/payment_plans_example.csv); no plan sheet exists in the data room.
Run: .venv/bin/python -m pytest tool/tests/test_plans_reissue_calls.py
"""
import datetime as dt
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import core_views  # noqa: E402
import drafting  # noqa: E402
import engine  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import ticket_signals as ts  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]
EMPTY = pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})
NO_PLANS = plans.empty()
FIX = plans.FIXTURE


def log(*rows):
    return pd.DataFrame([dict(zip(COLS, r)) for r in rows], columns=COLS)


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return dict(engine.load_config(), sends_enabled=True)


def run(con, cfg, day, alog=EMPTY, pl=NO_PLANS):
    day = dt.date.fromisoformat(str(day))
    return engine.decide(day, con, cfg, signals=ts.ticket_signals(day, con, mode="rules", cfg=cfg),
                         alog=alog, plans=pl).set_index("invoice_id")


@pytest.fixture(scope="module")
def base(con, cfg):
    return run(con, cfg, AS_OF)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """The UI and the engine on a throwaway action log."""
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


def acct(dec, cust):
    return dec[dec.customer_id == cust]


# ================================================================ 1. payment plans
def test_plan_csv_is_read_and_checked(tmp_path):
    p = plans.read(FIX)
    assert list(p.columns) == plans.COLS and len(p) == 6
    bad = tmp_path / "bad.csv"
    bad.write_text("customer_id,instalment_due_date\nC1,2026-10-01\n")
    with pytest.raises(ValueError, match="missing column"):
        plans.read(bad)
    bad.write_text("customer_id,instalment_due_date,amount\nC1,2026-10-01,0\nC1,not a date,5\n")
    with pytest.raises(ValueError, match="2 bad row"):
        plans.read(bad)
    bad.write_text("customer_id,instalment_due_date,amount\nC1,2026-10-01,5\nC1,2026-10-01,6\n")
    with pytest.raises(ValueError, match="twice"):
        plans.read(bad)


def test_no_plan_file_means_no_plans_and_fixture_is_never_read_by_default(cfg):
    path = TOOL / cfg["payment_plans_file"]
    assert "fixtures" not in str(path)
    assert path.exists() or len(engine.load_plans(cfg=cfg)) == 0


def test_plan_paid_on_time_holds_the_whole_account(con, cfg, base):
    assert (acct(base, "C1407").outcome == "send").any()  # without the plan a reminder is due
    dec = run(con, cfg, AS_OF, pl=plans.read(FIX))
    a = acct(dec, "C1407")
    assert set(a.rule_id) == {"HOLD_PAYMENT_PLAN"} and set(a.outcome) == {"hold"}
    r = a.iloc[0]
    assert r.hold_owner == "Marcus Bell" and r.hold_age_days > 0 and pd.isna(r.escalate_on)
    assert "every one so far on time" in r.reason


def test_missed_instalment_is_a_review_never_a_send(con, cfg):
    pl = plans.read(FIX)
    before = acct(run(con, cfg, "2026-10-27", pl=pl), "C1346")    # due 24 Oct, 3 days' grace still running
    assert set(before.rule_id) == {"HOLD_PAYMENT_PLAN"}
    after = acct(run(con, cfg, "2026-10-28", pl=pl), "C1346")
    assert set(after.rule_id) == {"REVIEW_PLAN_MISSED"} and set(after.outcome) == {"human_review"}
    assert set(after.queue) == {"marcus"} and set(after.plan_item_key) == {"plan:C1346:2026-10-24"}
    # every day after the miss until Marcus acts: never a send (from 1 Nov the 31 Oct receipt holds it first)
    for d in ("2026-10-29", "2026-10-30", "2026-10-31"):
        a = acct(run(con, cfg, d, pl=pl), "C1346")
        assert not (a.outcome == "send").any() and set(a.rule_id) == {"REVIEW_PLAN_MISSED"}, d


def test_keeping_or_ending_the_plan_after_a_miss(con, cfg, base):
    pl = plans.read(FIX)
    keep = log(("2026-10-31T09:00:00", None, "plan_miss_reviewed", "Marcus Bell", "paying Friday", "plan:C1346:2026-10-24"))
    assert set(acct(run(con, cfg, AS_OF, keep, pl), "C1346").rule_id) == {"HOLD_PAYMENT_PLAN"}
    end = log(("2026-10-31T09:00:00", None, "plan_ended", "Marcus Bell", "plan broken", "plan:C1346"))
    ended = acct(run(con, cfg, AS_OF, end, pl), "C1346")
    assert not ended.rule_id.isin(["HOLD_PAYMENT_PLAN", "REVIEW_PLAN_MISSED"]).any()
    assert list(ended.rule_id.sort_index()) == list(acct(base, "C1346").rule_id.sort_index())


def test_one_click_payment_plan_hold_round_trip(scratch):
    b = q.load(AS_OF)
    items = q.marcus_items(b)
    it = items[items.kind == "send_click"].iloc[0]
    cust = q.sql("SELECT customer_id FROM i WHERE invoice_id = ?", [it.invoice_id], i=b.inv).customer_id.iloc[0]
    with pytest.raises(ValueError, match="only"):
        q.hold_account(AS_OF, cust, "Priya Shah", q.PLAN_REASON, it.invoice_id)
    # Dana held it a week ago: the Held view shows her as owner and 7 days of age, and it is not on her 14-day list
    q.hold_account(AS_OF - dt.timedelta(days=7), cust, "dana", q.PLAN_REASON)
    h7 = q.holds(q.load(AS_OF)).set_index("invoice_id").loc[it.invoice_id]
    assert (h7.owner, int(h7.age_days), h7.reason_group) == ("dana", 7, "Payment plan")
    q.release_account(AS_OF - dt.timedelta(days=6), cust, "Dana Ruiz", "plan paid off")
    assert it.invoice_id in set(q.marcus_items(q.load(AS_OF)).invoice_id)   # reminders resume
    q.hold_account(AS_OF, cust, "Marcus Bell", q.PLAN_REASON, it.invoice_id)
    a = q.actions().iloc[-1]
    assert (a.action, a.item_key, a.note, a.user) == ("account_held", f"account:{cust}", "payment plan", "Marcus Bell")
    b2 = q.load(AS_OF)
    d = b2.decisions[b2.decisions.invoice_id.isin(b2.inv[b2.inv.customer_id == cust].invoice_id)]
    assert set(d.rule_id) == {"HOLD_PAYMENT_PLAN"}
    assert not set(q.marcus_items(b2).invoice_id) & set(d.invoice_id)  # every reminder to the account stopped
    h = q.holds(b2).set_index("invoice_id").loc[it.invoice_id]
    assert (h.reason_group, h.owner, int(h.age_days)) == ("Payment plan", "Marcus Bell", 0)
    assert "payment plan" in h.reason
    assert not len(q.dana_old_holds(q.holds(b2)).query("rule_id == 'HOLD_PAYMENT_PLAN'"))


def test_missed_instalment_is_one_marcus_item_per_account(scratch, monkeypatch):
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.read(FIX))
    b = q.load(AS_OF)
    items = q.marcus_items(b)
    pm = items[items.kind == "plan_missed"]
    assert list(pm.item_key) == ["plan:C1346:2026-10-24"]
    assert not (items[items.kind != "plan_missed"].customer_name == pm.customer_name.iloc[0]).any()
    with pytest.raises(ValueError):
        q.review_plan_miss(AS_OF, pm.item_key.iloc[0], "Marcus Bell", True, " ")
    q.review_plan_miss(AS_OF, pm.item_key.iloc[0], "Marcus Bell", True, "Spoke to them, paying Friday")
    b2 = q.load(AS_OF)
    assert "plan:C1346:2026-10-24" not in set(q.marcus_items(b2).item_key)
    assert set(b2.decisions[b2.decisions.invoice_id.isin(["INV-25867", "INV-26000"])].rule_id) == {"HOLD_PAYMENT_PLAN"}


def test_import_copies_to_state_and_logs(scratch):
    dest = scratch / "payment_plans.csv"
    s = plans.import_csv(FIX, "Marcus Bell", dest)
    assert dest.exists() and list(s.customer_id) == ["C1346", "C1407"]
    assert q.actions().iloc[-1].action == "plans_imported"
    bad = scratch / "bad.csv"
    bad.write_text("customer_id,instalment_due_date,amount\nC9999999,2026-10-01,5\n")
    with pytest.raises(ValueError, match="unknown customer"):
        plans.import_csv(bad, "Marcus Bell", scratch / "x.csv")


# ================================================================ 2. reissued invoices
def _disputed_pair(base):
    ad = base[base.rule_id == "HOLD_ACCOUNT_DISPUTE"].iloc[0]
    old = ad.linked_dispute.split(" ")[0].split(",")[0]
    return old, ad.name


def test_replaced_invoice_stops_and_the_corrected_one_runs_its_own_schedule(con, cfg, base):
    """REVIEW_K M1 (lead's decision, Maya 08:47 "reminders restart on the corrected invoice"): after a reissue the
    dispute hold stays on the OLD invoice only; the corrected invoice is neither held for the old dispute nor paused
    at account level by it, and gets the decision it would have with no dispute."""
    old, new = _disputed_pair(base)
    assert base.loc[old, "rule_id"] == "HOLD_DISPUTE" and base.loc[new, "rule_id"] == "HOLD_ACCOUNT_DISPUTE"
    rp = log(("2026-10-31T09:00:00", old, "invoice_replaced", "Marcus Bell", "seats corrected", f"replace:{old}:{new}"))
    dec = run(con, cfg, AS_OF, rp)
    assert (dec.loc[old, "outcome"], dec.loc[old, "rule_id"]) == ("no_action", "NO_ACTION_REPLACED")
    assert new in dec.loc[old, "reason"]
    assert dec.loc[new, "rule_id"] not in ("HOLD_DISPUTE", "HOLD_ACCOUNT_DISPUTE")
    assert dec.loc[new, "replaces"] == old


def _send_pair(base):
    """Two unpaid invoices of one customer outside the top 50, the first one due a reminder."""
    m = duckdb.connect()
    m.register("d", base.reset_index())
    return m.execute("""SELECT a.invoice_id, b.invoice_id FROM d a JOIN d b ON a.customer_id = b.customer_id
                        AND a.invoice_id <> b.invoice_id
                        WHERE a.rule_id LIKE 'SEND_STAGE%' AND NOT a.is_top50 AND b.outcome IN ('send', 'no_action')
                        ORDER BY 1, 2 LIMIT 1""").fetchall()[0]


def test_person_hold_moves_and_clock_restarts(con, cfg, base):
    old, new = _send_pair(base)
    held = ("2026-10-20T09:00:00", old, "review_held", "Marcus Bell", "corrected PO coming", f"dec:{old}:X")
    sent = ("2026-10-10T09:00:00", old, "approved", "Marcus Bell", "", f"dec:{old}:SEND_STAGE_7")
    rp = ("2026-10-31T09:00:00", old, "invoice_replaced", "Marcus Bell", "", f"replace:{old}:{new}")
    dec = run(con, cfg, AS_OF, log(held, rp))
    assert dec.loc[old, "rule_id"] == "NO_ACTION_REPLACED" and dec.loc[new, "rule_id"] == "HOLD_BY_PERSON"
    assert "corrected PO coming" in dec.loc[new, "reason"]
    # the clock: sends on the old invoice do not count for the new one, which runs from its own due date
    with_send = run(con, cfg, AS_OF, log(sent))
    assert with_send.loc[old, "rule_id"].startswith(("REVIEW_CALL", "SEND_SECOND"))   # 14 days after a send: a call
    moved = run(con, cfg, AS_OF, log(sent, rp))
    assert moved.loc[old, "rule_id"] == "NO_ACTION_REPLACED"
    assert moved.loc[new, "rule_id"] == base.loc[new, "rule_id"] and moved.loc[new, "stage"] == base.loc[new, "stage"]


def test_ui_mark_replaced_checks_and_logs(scratch):
    b = q.load(AS_OF)
    old, new = _send_pair(b.decisions.merge(b.unpaid[["invoice_id", "customer_id", "is_top50"]], on="invoice_id")
                          .set_index("invoice_id"))
    other = q.sql("SELECT invoice_id FROM i WHERE customer_id <> (SELECT customer_id FROM i WHERE invoice_id = ?) LIMIT 1",
                  [old], i=b.inv).invoice_id.iloc[0]
    for bad_new, msg in ((old, "itself"), ("INV-99999", "not in the ledger"), (other, "different customer")):
        with pytest.raises(ValueError, match=msg):
            q.mark_replaced(b, old, bad_new, "Marcus Bell")
    q.mark_replaced(b, old, new, "Marcus Bell", "seats corrected")
    a = q.actions().iloc[-1]
    assert (a.action, a.invoice_id, a.item_key) == ("invoice_replaced", old, f"replace:{old}:{new}")
    b2 = q.load(AS_OF)
    assert old not in set(q.marcus_items(b2).invoice_id)
    assert b2.decisions.set_index("invoice_id").loc[old, "rule_id"] == "NO_ACTION_REPLACED"


# ================================================================ 3. call routing
@pytest.fixture(scope="module")
def calls(con, cfg, base):
    """Every invoice due a stage reminder today, as if that reminder had gone out on 10 Oct (call now due)."""
    ids = list(base[base.rule_id.str.startswith("SEND_STAGE")].index)
    alog = log(*[("2026-10-10T09:00:00", i, "approved", "Marcus Bell", "", f"dec:{i}:SEND_STAGE_7") for i in ids])
    return ids, alog, run(con, cfg, AS_OF, alog)


def test_calls_route_by_amount(calls, cfg):
    ids, _, dec = calls
    d = dec.loc[ids]
    hi, lo = cfg["call_to_dana_min_amount"], cfg["call_to_email_below_amount"]
    assert (hi, lo) == (5000, 1000)
    big, mid, small = d[d.amount >= hi], d[(d.amount >= lo) & (d.amount < hi)], d[d.amount < lo]
    assert len(big) and len(mid) and len(small)
    assert set(big.rule_id) == {"REVIEW_CALL_DANA"} and set(big.queue) == {"dana"} and set(big.owner) == {"Dana Ruiz"}
    assert set(mid.rule_id) == {"REVIEW_CALL_PAYMENT_PLAN"} and set(mid.queue) == {"marcus"}
    assert set(small.rule_id) == {"SEND_SECOND_REMINDER"} and set(small.stage) == {"second_reminder"}


def test_no_second_email_for_held_disputed_top50_or_paused(con, cfg, calls):
    ids, alog, dec = calls
    small = dec.loc[ids][dec.loc[ids].amount < cfg["call_to_email_below_amount"]]
    inv = small.index[0]
    cust = small.loc[inv, "customer_id"]
    sib = dec[(dec.customer_id == cust) & (dec.index != inv)].index[0]
    # another invoice of the account held by a person: the small call stays with Marcus
    held = pd.concat([alog, log(("2026-10-30T09:00:00", sib, "review_held", "Marcus Bell", "waiting", f"dec:{sib}:X"))])
    assert run(con, cfg, AS_OF, held).loc[inv, "rule_id"] == "REVIEW_CALL_PAYMENT_PLAN"
    # the account on a plan hold: nothing at all
    paused = pd.concat([alog, log(("2026-10-30T09:00:00", None, "account_held", "Dana Ruiz", "payment plan", f"account:{cust}"))])
    assert run(con, cfg, AS_OF, paused).loc[inv, "rule_id"] == "HOLD_PAYMENT_PLAN"
    # the rule's own guard, over every row of the routing facts
    f = engine.build_facts(AS_OF, con, cfg, ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg),
                           *engine.payment_evidence(AS_OF, con)[:2], alog)
    assert f.execute("""SELECT count(*) FROM f WHERE second_email_due AND (is_top50 OR customer_held OR dispute
                        OR account_dispute OR unclear OR plan_hold OR person_hold)""").fetchall() == [(0,)]


def test_no_second_email_over_the_replay_to_a_disputed_or_top50_account(con, cfg):
    for d in [dt.date(2026, 8, 1) + dt.timedelta(days=14 * k) for k in range(7)]:
        b0 = run(con, cfg, d)
        ids = list(b0[b0.rule_id.str.startswith("SEND_STAGE")].index)
        alog = log(*[(f"{d - dt.timedelta(days=15)}T09:00:00", i, "approved", "M", "", f"dec:{i}:S") for i in ids])
        dec = run(con, cfg, d, alog).reset_index()
        m = duckdb.connect()
        m.register("d", dec)
        bad = m.execute("""SELECT x.invoice_id FROM d x WHERE x.rule_id = 'SEND_SECOND_REMINDER' AND (x.is_top50 OR EXISTS
                           (SELECT 1 FROM d y WHERE y.customer_id = x.customer_id AND y.outcome IN ('hold', 'escalate')))""").fetchall()
        assert bad == [], (d, bad)


def test_second_email_goes_once_then_marcus_calls(con, cfg, calls):
    ids, alog, dec = calls
    inv = dec.loc[ids][dec.loc[ids].rule_id == "SEND_SECOND_REMINDER"].index[0]
    again = log(("2026-09-20T09:00:00", inv, "approved", "M", "", f"dec:{inv}:SEND_STAGE_7"),
                ("2026-10-10T09:00:00", inv, "sent_on_click", "M", "", f"dec:{inv}:SEND_SECOND_REMINDER"))
    assert run(con, cfg, AS_OF, again).loc[inv, "rule_id"] == "REVIEW_CALL_PAYMENT_PLAN"


def test_second_email_waits_when_sending_is_off(con, cfg, calls):
    ids, alog, dec = calls
    inv = dec.loc[ids][dec.loc[ids].rule_id == "SEND_SECOND_REMINDER"].index[0]
    off = dict(cfg, sends_enabled=False)
    assert run(con, off, AS_OF, alog).loc[inv, "rule_id"] == "HOLD_SENDS_PAUSED"


def test_second_email_uses_the_softened_template(con, cfg, calls):
    ids, alog, dec = calls
    small = dec.loc[ids][dec.loc[ids].rule_id == "SEND_SECOND_REMINDER"].reset_index()
    drafts, _, _ = drafting.build(AS_OF, con, decisions=small)
    assert set(drafts.template_id) == {"second_reminder"}
    assert drafts.tone_pass.all(), drafts[["invoice_id", "tone_flags"]]


def test_logged_ui_send_counts_as_a_send(con, cfg, base):
    inv = base[base.rule_id == "SEND_STAGE_7"].index[0]
    for action in ("sent_on_click", "batch_approved", "auto_sent"):
        assert run(con, cfg, AS_OF, log(("2026-10-31T09:00:00", inv, action, "M", "", f"dec:{inv}:SEND_STAGE_7"))
                   ).loc[inv, "rule_id"] == "NO_ACTION_WAITING", action


def test_dana_gets_big_calls_and_marcus_does_not(scratch, calls):
    ids, alog, dec = calls
    for r in alog.itertuples():
        q.log_action("2026-10-10", r.item_key, "approved", "Marcus Bell", r.invoice_id)
    b = q.load(AS_OF)
    big = q.dana_big_calls(b)
    assert len(big) and set(big.rule_id) == {"REVIEW_CALL_DANA"}
    assert not set(big.invoice_id) & set(q.marcus_items(b).invoice_id)
