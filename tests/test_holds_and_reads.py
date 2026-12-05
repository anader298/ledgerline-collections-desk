"""Review B open item and the COO's 2026-12-04 decisions, end to end through B's engine and E's queue.

1. Marcus holds or dismisses a review item with a reason; the engine respects it, so it does not come back.
2. A dispute pauses the whole account while it is open (HOLD_ACCOUNT_DISPUTE).
3. A vague ticket pauses the whole account until Marcus marks it read (HOLD_TICKET_UNREAD).
Run: .venv/bin/python -m pytest tool/tests/test_holds_and_reads.py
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
import engine  # noqa: E402
import queue_data as q  # noqa: E402
import ticket_signals as ts  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]
EMPTY = pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})
WEEKLY = [dt.date(2026, 7, 1) + dt.timedelta(days=7 * k) for k in range(18)] + [AS_OF]


def log(*rows):
    return pd.DataFrame([dict(zip(COLS, r)) for r in rows], columns=COLS)


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return dict(engine.load_config(), sends_enabled=True, rules_unclassified_review=True)


def run(con, cfg, day, alog=EMPTY):
    day = dt.date.fromisoformat(str(day))
    return engine.decide(day, con, cfg, signals=ts.ticket_signals(day, con, mode="rules", cfg=cfg),
                         alog=alog).set_index("invoice_id")


def sql(df, query):
    m = duckdb.connect()
    m.register("d", df.reset_index())
    return m.execute(query).fetchall()


@pytest.fixture(scope="module")
def base(con, cfg):
    return run(con, cfg, AS_OF)


@pytest.fixture(scope="module")
def weekly(con, cfg):
    return {d: run(con, cfg, d) for d in WEEKLY}


# ---------------------------------------------------------------- 1. hold / dismiss with a reason
def _first_send(base, stage=None):
    s = base[(base.outcome == "send") & ~base.is_top50.astype(bool)]
    return s[s.stage == stage].index[0] if stage else s.index[0]


def test_hold_with_reason_becomes_a_person_hold(con, cfg, base):
    inv = _first_send(base, "d7")
    held = run(con, cfg, AS_OF, log(("2026-10-31T09:00:00", inv, "review_held", "Marcus Bell",
                                     "Customer asked for a corrected PO first", f"dec:{inv}:SEND_STAGE_7")))
    r = held.loc[inv]
    assert (r.outcome, r.rule_id) == ("hold", "HOLD_BY_PERSON")
    assert "Customer asked for a corrected PO first" in r.reason and "Marcus Bell" in r.reason
    assert r.hold_owner == "Marcus Bell" and r.hold_age_days == 0 and r.escalate_on == AS_OF + dt.timedelta(days=14)


def test_person_hold_lasts_until_released_and_goes_to_dana_at_14_days(con, cfg, base):
    inv = _first_send(base, "d7")
    h = ("2026-10-10T09:00:00", inv, "review_held", "Marcus Bell", "waiting on PO", f"dec:{inv}:SEND_STAGE_7")
    later = run(con, cfg, AS_OF, log(h)).loc[inv]
    assert later.rule_id == "HOLD_BY_PERSON" and later.queue == "dana"  # held 21 days: on Dana's list
    rel = run(con, cfg, AS_OF, log(h, ("2026-10-30T09:00:00", inv, "hold_released", "Marcus Bell", "PO arrived",
                                       f"dec:{inv}:HOLD_BY_PERSON"))).loc[inv]
    assert rel.rule_id != "HOLD_BY_PERSON"


def test_release_and_hold_same_morning_follow_click_order(con, cfg, base):
    inv = _first_send(base, "d7")
    a = ("2026-10-31T09:00:00", inv, "review_held", "Marcus Bell", "x", "k")
    b = ("2026-10-31T09:05:00", inv, "hold_released", "Marcus Bell", "y", "k")
    assert run(con, cfg, AS_OF, log(a, b)).loc[inv, "rule_id"] != "HOLD_BY_PERSON"
    assert run(con, cfg, AS_OF, log(b, (a[0].replace("09:00", "09:10"),) + a[1:])).loc[inv, "rule_id"] == "HOLD_BY_PERSON"


def test_dismiss_clears_the_stage_and_the_next_stage_brings_it_back(con, cfg, base):
    rv = base[(base.rule_id == "REVIEW_NO_VALID_CONTACT")]
    assert len(rv), "a stale-contact review exists on 31 Oct"
    inv, stage = rv.index[0], rv.stage.iloc[0]
    dis = log(("2026-10-31T09:00:00", inv, "review_dismissed", "Marcus Bell", "Contact confirmed by phone",
               f"dec:{inv}:REVIEW_NO_VALID_CONTACT"))
    r = run(con, cfg, AS_OF, dis).loc[inv]
    assert (r.outcome, r.rule_id) == ("no_action", "NO_ACTION_DISMISSED") and "Contact confirmed by phone" in r.reason
    nxt = run(con, cfg, AS_OF + dt.timedelta(days=1), dis).loc[inv]
    assert nxt.rule_id == "NO_ACTION_DISMISSED"  # does not come back the next morning
    # the next stage is a new decision: a person sees it again
    due = pd.Timestamp(base.loc[inv, "days_past_due"])  # noqa: F841 (kept for readability)
    nxt_stage = {"courtesy": 7, "d7": 21, "d21": 45}.get(stage)
    if nxt_stage is not None:
        day = AS_OF + dt.timedelta(days=nxt_stage - int(base.loc[inv, "days_past_due"]))
        assert run(con, cfg, day, dis).loc[inv, "rule_id"] == "REVIEW_NO_VALID_CONTACT"


def test_dismissing_a_call_handles_the_call_only(con, cfg, base):
    inv = _first_send(base, "d7")
    sent = ("2026-10-10T09:00:00", inv, "approved", "Marcus Bell", "", f"send:{inv}")
    rule = run(con, cfg, AS_OF, log(sent)).loc[inv, "rule_id"]
    assert rule in ("REVIEW_CALL_PAYMENT_PLAN", "REVIEW_CALL_DANA"), rule  # COO routing: Dana takes $5,000 or more
    dis = ("2026-10-31T09:00:00", inv, "review_dismissed", "Marcus Bell", "Customer emailed a payment date",
           f"dec:{inv}:{rule}")
    r = run(con, cfg, AS_OF, log(sent, dis)).loc[inv]
    # the call is handled; the reminder stage is not dismissed with it (a stage still owed goes out)
    assert r.rule_id not in ("REVIEW_CALL_PAYMENT_PLAN", "REVIEW_CALL_DANA", "NO_ACTION_DISMISSED"), r.rule_id


def test_old_log_without_item_key_still_works(con, cfg, base):
    inv = _first_send(base, "d7")
    old = pd.DataFrame([{"ts": "2026-10-31T09:00:00", "invoice_id": inv, "action": "approved", "user": "M", "note": ""}])
    assert engine.decide(AS_OF, con, cfg, signals=ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg),
                         alog=old).set_index("invoice_id").loc[inv, "rule_id"] == "NO_ACTION_WAITING"


def test_ui_hold_and_dismiss_need_a_reason_and_reach_the_engine(tmp_path, monkeypatch):
    q.STATE, q.ACTIONS_DB, q.OUTBOX = tmp_path, tmp_path / "actions.db", tmp_path / "outbox"
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    b = q.load("2026-10-31")
    items = q.marcus_items(b)
    rv = items[items.kind == "review"].iloc[0]
    with pytest.raises(ValueError):
        q.hold_or_dismiss(b.as_of, rv.item_key, rv.invoice_id, "review_held", "Marcus Bell", "  ")
    with pytest.raises(ValueError):
        q.hold_or_dismiss(b.as_of, rv.item_key, rv.invoice_id, "skipped", "Marcus Bell", "why")
    q.hold_or_dismiss(b.as_of, rv.item_key, rv.invoice_id, "review_held", "Marcus Bell", "Asked for a corrected PO")
    a = q.actions()
    assert list(a[["action", "note", "invoice_id"]].iloc[-1]) == ["review_held", "Asked for a corrected PO", rv.invoice_id]
    b2 = q.load("2026-11-01")  # next morning: the engine reads the log, the item does not come back
    d = b2.decisions.set_index("invoice_id").loc[rv.invoice_id]
    assert d.rule_id == "HOLD_BY_PERSON"
    assert rv.item_key not in set(q.marcus_items(b2).item_key)
    h = q.holds(b2)
    assert h.set_index("invoice_id").loc[rv.invoice_id, "reason_group"] == "Held by a person"


# ---------------------------------------------------------------- 2. a dispute pauses the whole account
def test_account_dispute_holds_every_other_invoice(base):
    ad = base[base.rule_id == "HOLD_ACCOUNT_DISPUTE"]
    assert len(ad) >= 2
    for inv, r in ad.iterrows():
        assert r.outcome == "hold" and r.hold_owner == "Marcus Bell or Ana Duarte"
        linked = r.linked_dispute.split(" ")[0].split(",")
        assert all(base.loc[x, "rule_id"] == "HOLD_DISPUTE" for x in linked), (inv, linked)
        assert base.loc[linked[0], "customer_id"] == r.customer_id
        assert r.hold_since is not None


def test_no_invoice_sent_while_its_account_has_an_open_dispute(weekly):
    for d, dec in weekly.items():
        bad = sql(dec, """SELECT x.invoice_id FROM d x JOIN d y ON x.customer_id = y.customer_id
                          WHERE y.rule_id = 'HOLD_DISPUTE' AND x.outcome IN ('send', 'human_review')""")
        assert bad == [], (d, bad)


def test_account_dispute_ends_when_the_dispute_is_released(con, cfg, base):
    inv, r = next(base[base.rule_id == "HOLD_ACCOUNT_DISPUTE"].iterrows())
    disputed = r.linked_dispute.split(" ")[0].split(",")
    rel = log(*[("2026-10-31T09:00:00", x, "hold_released", "Ana Duarte", "corrected and reissued", f"dec:{x}:HOLD_DISPUTE")
                for x in disputed])
    after = run(con, cfg, AS_OF, rel)
    assert after.loc[inv, "rule_id"] != "HOLD_ACCOUNT_DISPUTE"


def test_held_view_shows_the_linked_dispute(tmp_path, monkeypatch):
    q.STATE, q.ACTIONS_DB, q.OUTBOX = tmp_path, tmp_path / "actions.db", tmp_path / "outbox"
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    h = q.holds(q.load("2026-10-31"))
    ad = h[h.rule_id == "HOLD_ACCOUNT_DISPUTE"]
    assert len(ad) and ad.linked_dispute.str.contains("INV-").all()
    assert set(ad.reason_group) == {"Account paused: dispute"}
    m = q.maya_metrics(q.load("2026-10-31"))  # account holds are not disputed dollars
    assert (m["n_disputed"], m["disputed"]) == (14, 309000)


# ---------------------------------------------------------------- 3. a vague ticket pauses the account until read
def test_vague_ticket_pauses_every_invoice_of_the_account(base):
    un = base[base.rule_id == "HOLD_TICKET_UNREAD"]
    assert len(un)
    for cust in set(un.customer_id):
        acct = base[base.customer_id == cust]
        assert not (acct.outcome.isin(["send", "human_review"])).any(), cust


def test_marking_the_ticket_read_resumes_the_account(con, cfg, base):
    inv, r = next(base[base.rule_id == "HOLD_TICKET_UNREAD"].iterrows())
    reads = log(*[("2026-10-31T09:00:00", None, "ticket_read", "Marcus Bell", None, f"ticket:{t}")
                  for t in r.unread_tickets.split(",")])
    after = run(con, cfg, AS_OF, reads)
    assert not (after[after.customer_id == r.customer_id].rule_id == "HOLD_TICKET_UNREAD").any()


def test_no_send_to_an_account_with_an_unread_vague_ticket(weekly, con, cfg):
    for d, dec in weekly.items():
        sig = ts.ticket_signals(d, con, mode="rules", cfg=cfg)
        m = duckdb.connect()
        m.register("d", dec.reset_index())
        m.register("s", sig)
        bad = m.execute("""SELECT d.invoice_id FROM d JOIN s ON s.customer_id = d.customer_id
            WHERE d.outcome = 'send' AND CAST(s.created_at AS TIMESTAMP) < CAST($d AS DATE) + INTERVAL 8 HOUR
              AND CAST(s.created_at AS DATE) >= $d - 45
              AND ((s.signal IN ('dispute','escalation','payment_claim') AND s.confidence >= $lo AND s.confidence < $hi)
                   OR s.signal = 'unclassified')""",
                        dict(d=d, lo=cfg["review_min_confidence"], hi=cfg["hold_min_confidence"])).fetchall()
        assert bad == [], (d, bad)


def test_ui_ticket_read_item_round_trip(tmp_path, monkeypatch):
    q.STATE, q.ACTIONS_DB, q.OUTBOX = tmp_path, tmp_path / "actions.db", tmp_path / "outbox"
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    b = q.load("2026-10-31")
    items = q.marcus_items(b)
    tr = items[items.kind == "ticket_read"]
    assert len(tr), "Studio Marsh's T881021 should be waiting to be read"
    it = tr.iloc[0]
    q.mark_ticket_read(b.as_of, it.item_key.split(":", 1)[1], "Marcus Bell", it.invoice_id)
    b2 = q.load("2026-10-31")
    assert it.item_key not in set(q.marcus_items(b2).item_key)
    tid = it.item_key.split(":", 1)[1]
    still = b2.decisions[b2.decisions.rule_id == "HOLD_TICKET_UNREAD"].unread_tickets.fillna("")
    assert not still.str.contains(tid).any()


def test_ui_never_double_counts_kingsway(tmp_path, monkeypatch):
    # one $5,100 receipt (PAY-65805) could pay two Kingsway invoices: it is one pending receipt, never netted twice
    q.STATE, q.ACTIONS_DB, q.OUTBOX = tmp_path, tmp_path / "actions.db", tmp_path / "outbox"
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    m = q.maya_metrics(q.load("2026-10-31"))
    assert (m["n_matched"], m["matched_amount"]) == (4, 73248)
    assert (m["n_pending_receipts"], m["pending_receipts_amount"]) == (1, 5100)
    assert (m["n_overdue"], m["overdue_after_matching"]) == (50, 559997)
