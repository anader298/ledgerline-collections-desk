"""Review findings of 4 Dec 2026, and the COO's two asks of the same day.

1. Unread vague tickets never expire (tests in test_engine.py: T880010, Holloway).
2. A memo number naming another customer's invoice no longer hides the payer: the payer-name customer's open
   invoices are candidates and the payer is blocked while the receipt is unmatched.
3. Payment plans longer than 90 days are flagged "over 90 days: needs CFO approval (currently the CEO)" and listed for Dana.
4. The second email gets the stale-contact check (REVIEW_NO_VALID_CONTACT), like every other email.
5. Crossed-payment note: a receipt matched to an invoice that got a reminder in the 3 days before the payment
   gets a "thank you, our reminder crossed with your payment" note, queued for the 17:00 release.
Run: .venv/bin/python -m pytest tool/tests/test_vague_tickets_and_memo_payer.py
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
import crossed  # noqa: E402
import engine  # noqa: E402
import matching  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import ticket_signals as ts  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]
EMPTY = pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})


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


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


# ================================================================ 2. memo names another customer's invoice
def _two_customers(con):
    """Two customers with open invoices on AS_OF, the first with exactly one, plus their names (DuckDB picks)."""
    inv = matching.open_invoices(AS_OF, con)
    m = duckdb.connect()
    m.register("i", inv)
    a, b = m.execute("""SELECT customer_id FROM i GROUP BY 1 HAVING count(*) BETWEEN 1 AND 3
                        ORDER BY customer_id LIMIT 2""").fetchall()
    return inv, a[0], b[0]


def test_memo_for_another_customer_keeps_the_payer_blocked(con):
    inv, payer, other = _two_customers(con)
    custs = matching.customers(con)
    payer_name = custs.set_index("customer_id").at[payer, "customer_name"]
    target = inv[inv.customer_id == other].iloc[0]
    rec = pd.DataFrame([{"payment_id": "PAY-T1", "received_date": AS_OF, "as_of": AS_OF,
                         "amount": round(float(target.amount) + 7.0, 2), "method": "ach",
                         "payer_name": payer_name, "memo": f"payment {target.invoice_id[4:]}"}])
    c = matching.match_receipts(rec, inv, custs)
    assert set(c.band) == {"suggest"}                          # never auto
    assert c[c["rank"] == 1].invoice_id.iloc[0] == target.invoice_id
    own = set(inv[inv.customer_id == payer].invoice_id)
    assert own <= set(c.invoice_id), "the payer's own open invoices must be candidates"
    blocks = matching.customer_blocks(AS_OF, cands=c)
    assert {payer, other} <= set(blocks.customer_id)
    # and the engine: no reminder to the payer while that receipt is unmatched
    m = duckdb.connect()
    m.register("c", c)
    assert m.execute("SELECT bool_and(block_customer_reminders) FROM c WHERE customer_id = ?", [payer]).fetchone()[0]


def test_memo_for_payers_own_invoice_still_auto(con):
    inv, payer, _ = _two_customers(con)
    custs = matching.customers(con)
    t = inv[inv.customer_id == payer].iloc[0]
    rec = pd.DataFrame([{"payment_id": "PAY-T2", "received_date": AS_OF, "as_of": AS_OF, "amount": float(t.amount),
                         "method": t.payment_method, "payer_name": custs.set_index("customer_id").at[payer, "customer_name"],
                         "memo": f"INV-{t.invoice_id[4:]}"}])
    c = matching.match_receipts(rec, inv, custs)
    assert set(c.band) == {"auto"} and c[c["rank"] == 1].invoice_id.iloc[0] == t.invoice_id


# ================================================================ 3. long payment plans
def _plan_csv(tmp_path, rows, agreed=False):
    p = tmp_path / "plan.csv"
    head = "customer_id,instalment_due_date,amount" + (",agreed_on" if agreed else "")
    p.write_text(head + "\n" + "\n".join(",".join(map(str, r)) for r in rows) + "\n")
    return p


def test_plan_over_90_days_needs_vp_finance_approval(tmp_path):
    short = plans.read(_plan_csv(tmp_path, [("C1407", "2026-10-01", 500), ("C1407", "2026-12-30", 500)]))  # 90 days
    long_ = plans.read(_plan_csv(tmp_path, [("C1407", "2026-10-01", 500), ("C1407", "2026-12-31", 500)]))  # 91 days
    s, l_ = plans.summary(short).iloc[0], plans.summary(long_).iloc[0]
    assert s.length_days == 90 and not s.needs_vp_approval and pd.isna(s.approval_note)
    assert l_.length_days == 91 and l_.needs_vp_approval and "over 90 days: needs CFO approval (currently the CEO)" in l_.approval_note
    assert "CFO" in l_.approval_note
    # longer than policy allows counted from the day it was agreed, when the file says so
    agreed = plans.read(_plan_csv(tmp_path, [("C1407", "2026-10-01", 500, "2026-09-01"),
                                             ("C1407", "2026-11-15", 500, "2026-09-01")], agreed=True))
    a = plans.summary(agreed).iloc[0]
    assert a.span_days == 45 and a.length_days == 75 and not a.needs_vp_approval
    agreed2 = plans.read(_plan_csv(tmp_path, [("C1407", "2026-10-01", 500, "2026-08-01"),
                                              ("C1407", "2026-11-15", 500, "2026-08-01")], agreed=True))
    assert bool(plans.summary(agreed2).iloc[0].needs_vp_approval)


def test_long_plan_listed_for_dana_until_she_approves(tmp_path):
    pl = plans.read(_plan_csv(tmp_path, [("C1407", "2026-10-01", 500), ("C1407", "2027-03-01", 500),
                                         ("C1346", "2026-10-10", 564), ("C1346", "2026-11-24", 564)]))
    ap = plans.approvals(pl)
    assert list(ap.customer_id) == ["C1407"] and list(ap.item_key) == ["planapproval:C1407"]
    assert plans.approvals(pl, ["planapproval:C1407"]).empty


def test_dana_screen_lists_long_plans(scratch, monkeypatch, tmp_path):
    f = _plan_csv(tmp_path, [("C1407", "2026-10-01", 500), ("C1407", "2027-03-01", 500)])
    monkeypatch.setattr(plans, "load", lambda path=None: plans.read(f))
    assert list(q.dana_plan_approvals(AS_OF).customer_id) == ["C1407"]
    with pytest.raises(ValueError):
        q.approve_plan(AS_OF, "C1407", "Marcus Bell")
    q.approve_plan(AS_OF, "C1407", "Dana Ruiz", "CFO signed")
    assert q.dana_plan_approvals(AS_OF).empty


def test_long_plan_hold_reason_says_needs_approval(con, cfg, tmp_path):
    pl = plans.read(_plan_csv(tmp_path, [("C1407", "2026-10-01", 658), ("C1407", "2026-10-15", 658),
                                         ("C1407", "2027-02-15", 658)]))
    sig = ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg)
    d = engine.decide(AS_OF, con, cfg, signals=sig, alog=EMPTY, plans=pl)
    a = d[d.customer_id == "C1407"]
    assert set(a.rule_id) == {"HOLD_PAYMENT_PLAN"}                 # still held: the flag never lets a reminder out
    assert a.plan_needs_vp_approval.all() and a.reason.str.contains("needs CFO approval", regex=False).all()
    ok = log(("2026-10-20T09:00:00", None, "plan_approved", "Dana Ruiz", "CFO signed", "planapproval:C1407"))
    b = engine.decide(AS_OF, con, cfg, signals=sig, alog=ok, plans=pl)
    b = b[b.customer_id == "C1407"]
    assert not b.plan_needs_vp_approval.any() and not b.reason.str.contains("needs VP Finance").any()


# ================================================================ 4. second email and a stale contact
def test_second_email_with_stale_contact_goes_to_review(con, cfg):
    sig = ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg)
    cands, blocks, _ = engine.payment_evidence(AS_OF, con)
    m = engine.build_facts(AS_OF, con, cfg, sig, cands, blocks, EMPTY)
    inv = m.execute("""SELECT invoice_id FROM f WHERE NOT would_send AND NOT customer_held AND NOT coalesce(is_top50, FALSE)
                       AND payment_method <> 'card' AND stage IS NULL AND contact_email IS NOT NULL
                       ORDER BY 1 LIMIT 2""").fetchall()
    a, b = inv[0][0], inv[1][0]
    # two invoices made due a second email: one with a stale contact, one with a missing contact
    m.execute("""UPDATE f SET second_email_due = TRUE, call_due = TRUE, amount = 500, is_top50 = FALSE,
                 contact_is_stale = (invoice_id = ?), contact_email = CASE WHEN invoice_id = ? THEN NULL ELSE contact_email END
                 WHERE invoice_id IN (?, ?)""", [a, b, a, b])
    rules = engine.load_rules()
    win = engine.evaluate(m, rules, cfg).set_index("invoice_id")
    assert win.loc[a, "rule_id"] == "REVIEW_NO_VALID_CONTACT", win.loc[a, "rules_matched"]
    assert win.loc[b, "rule_id"] == "REVIEW_NO_VALID_CONTACT", win.loc[b, "rules_matched"]
    # a good contact still gets the second email
    m.execute("UPDATE f SET contact_is_stale = FALSE, contact_email = 'x@example.com' WHERE invoice_id IN (?, ?)", [a, b])
    win = engine.evaluate(m, rules, cfg).set_index("invoice_id")
    assert set(win.loc[[a, b], "rule_id"]) == {"SEND_SECOND_REMINDER"}
    # stale-contact review off in config: the second email goes again (the setting governs both)
    off = dict(cfg, review_when_stale_contact=False)
    m.execute("UPDATE f SET contact_is_stale = TRUE WHERE invoice_id = ?", [a])
    assert engine.evaluate(m, rules, off).set_index("invoice_id").loc[a, "rule_id"] == "SEND_SECOND_REMINDER"


def test_no_second_email_to_a_stale_contact_in_real_facts(con, cfg):
    """Over the facts of every fortnight Aug to Oct, with reminders logged 15 days earlier so calls fall due."""
    for d in [dt.date(2026, 8, 1) + dt.timedelta(days=14 * k) for k in range(7)]:
        sig = ts.ticket_signals(d, con, mode="rules", cfg=cfg)
        b0 = engine.decide(d, con, cfg, signals=sig, alog=EMPTY, plans=plans.empty())
        ids = list(b0[b0.rule_id.str.startswith("SEND_STAGE")].invoice_id)
        alog = log(*[(f"{d - dt.timedelta(days=15)}T09:00:00", i, "approved", "M", "", f"dec:{i}:S") for i in ids])
        dec = engine.decide(d, con, cfg, signals=sig, alog=alog, plans=plans.empty())
        u = core_views.invoice_state(d, con)
        m = duckdb.connect()
        m.register("d", dec[["invoice_id", "rule_id"]])
        m.register("u", u)
        bad = m.execute("""SELECT d.invoice_id FROM d JOIN u USING (invoice_id) WHERE d.rule_id = 'SEND_SECOND_REMINDER'
                           AND (u.contact_is_stale OR u.contact_email IS NULL)""").fetchall()
        assert bad == [], (d, bad)


# ================================================================ 5. crossed-payment note
INV, PAY, RECEIVED = "INV-25587", "PAY-65437", dt.date(2026, 8, 1)   # wire received 1 Aug, applied 4 Aug
DAY = dt.date(2026, 8, 5)


def _sent(day, inv=INV, action="sent_on_click"):
    return (f"{day}T17:00:00", inv, action, "Marcus Bell", "", f"dec:{inv}:SEND_STAGE_7")


def test_crossed_note_when_reminder_went_in_the_3_days_before_payment(con, cfg):
    for sent, owed in ((RECEIVED - dt.timedelta(days=2), True), (RECEIVED - dt.timedelta(days=3), True),
                       (RECEIVED, True), (RECEIVED - dt.timedelta(days=4), False)):
        c = crossed.candidates(DAY, con, log(_sent(sent)), None, cfg)
        assert (INV in set(c.invoice_id)) == owed, sent
    c = crossed.candidates(DAY, con, log(_sent(RECEIVED - dt.timedelta(days=1))), None, cfg).set_index("invoice_id")
    assert c.loc[INV, "payment_id"] == PAY and str(c.loc[INV, "reminder_date"])[:10] == "2026-07-31"
    assert c.loc[INV, "item_key"] == f"crossed:{INV}"


def test_crossed_note_waits_for_the_match_and_goes_once(con, cfg):
    sent = log(_sent(RECEIVED - dt.timedelta(days=1)))
    # 3 Aug: received but not applied in the ledger and not confirmed: nothing yet (no auto match passed in)
    assert INV not in set(crossed.candidates(dt.date(2026, 8, 3), con, sent, None, cfg).invoice_id)
    # Marcus confirms the match on 3 Aug: the note is owed that day
    conf = pd.concat([sent, log(("2026-08-03T09:00:00", INV, "match_confirmed", "Marcus Bell", "", f"rcpt:{PAY}"))])
    assert INV in set(crossed.candidates(dt.date(2026, 8, 3), con, conf, None, cfg).invoice_id)
    # queued once: not owed again
    done = pd.concat([sent, log(("2026-08-05T10:00:00", INV, "queued_for_release", "Marcus Bell", "", f"crossed:{INV}"))])
    assert INV not in set(crossed.candidates(DAY, con, done, None, cfg).invoice_id)
    # more than 7 days after the payment: not offered any more
    assert INV not in set(crossed.candidates(dt.date(2026, 8, 12), con, sent, None, cfg).invoice_id)


def test_crossed_note_is_softened_and_passes_the_tone_guard(con):
    u = core_views.invoice_state(DAY, con)
    s, body, ok, flags = crossed.draft({"reminder_date": "2026-07-31", "received_date": "2026-08-01"},
                                       u[u.invoice_id == INV])
    assert ok, flags
    assert "crossed with your payment, so please ignore it" in body and "Thank you" in s
    assert "\u2014" not in body and "past due" not in body


def test_crossed_note_one_click_then_17_00_release(scratch, cfg):
    q.log_action(str(RECEIVED - dt.timedelta(days=1)), f"dec:{INV}:SEND_STAGE_7", "sent_on_click", "Marcus Bell", INV)
    b = q.load(DAY)
    items = q.marcus_items(b)
    it = items[items.kind == "crossed_note"]
    assert list(it.item_key) == [f"crossed:{INV}"] and float(it.minutes.iloc[0]) == q.MINUTES["send_click"]
    row = q.crossed_rows(b).set_index("item_key").loc[f"crossed:{INV}"]
    q.queue_crossed(DAY, {**row.to_dict(), "item_key": f"crossed:{INV}"}, "sent_on_click", "Marcus Bell")
    assert not (scratch / "outbox").exists()                     # queued, not sent
    assert f"crossed:{INV}" not in set(q.marcus_items(q.load(DAY)).item_key)
    res = q.release(DAY)
    assert res["released"] == 1 and res["dropped"] == 0
    eml = (scratch / "outbox" / str(DAY) / f"{INV}.eml").read_text()
    # reminded 31 Jul, due 10 Aug: the payment crossed a courtesy note, so a plain thank-you (COO follow-up)
    assert "X-Collections-Desk: crossed_note" in eml and "Thank you for paying" in eml and "ignore" not in eml
    a = q.actions()
    assert (a.action == crossed.NOTE_SENT).sum() == 1
    # the engine never reads the note as a reminder
    assert crossed.NOTE_SENT not in engine.SEND_ACTIONS


def test_crossed_note_auto_mode_queues_it(scratch):
    q.log_action(str(RECEIVED - dt.timedelta(days=1)), f"dec:{INV}:SEND_STAGE_7", "sent_on_click", "Marcus Bell", INV)
    q.set_setting("supervised", False, "Dana Ruiz", DAY)
    b = q.load(DAY)
    q.run_auto_sends(b)
    p = q.pending_sends(DAY)
    assert f"crossed:{INV}" in set(p.item_key) and set(p[p.item_key == f"crossed:{INV}"].action) == {"auto_sent"}


def test_crossed_note_waits_when_sending_is_paused(scratch):
    q.log_action(str(RECEIVED - dt.timedelta(days=1)), f"dec:{INV}:SEND_STAGE_7", "sent_on_click", "Marcus Bell", INV)
    b = q.load(DAY)
    row = q.crossed_rows(b).iloc[0].to_dict()
    q.queue_crossed(DAY, row, "sent_on_click", "Marcus Bell")
    q.set_setting("sending_paused", True, "Dana Ruiz", DAY)
    assert q.release(DAY) == {"released": 0, "dropped": 0, "waiting": 1}
    assert not (scratch / "outbox").exists()
