"""Final review R4 code fixes (PROJECT/3_PRESSURE_TEST/final_review/FIX_LIST.md section A).

A1  a dispute ticket created later the same day a dispute was marked fixed still holds (timestamps, not dates)
A2  an approved send survives a paused release, and a late approval before a desk holiday waits for a working day
A3  an action log that exists but cannot be read raises; it never comes back empty
A4  llm.status() is off while Dana's AI switch is off

Scratch state only; never touches tool/state or tool/outbox. Never sends anything, never calls an API.
"""
import datetime as dt
import sqlite3
import sys
import types
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import core_views  # noqa: E402
import engine  # noqa: E402
import llm  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import ticket_signals as ts  # noqa: E402

AS_OF = dt.date(2026, 10, 31)


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


# ------------------------------------------------------------------ A1
@pytest.mark.parametrize("ticket_ts", ["2026-10-26 15:00", "2026-10-27 07:00"])
def test_dispute_ticket_after_fix_same_day_holds(con, ticket_ts):
    cfg = engine.load_config()
    sig = ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg)
    n = sig[sig.ticket_id == "T880957"].iloc[[0]].copy()
    n["ticket_id"], n["created_at"], n["confidence"] = "T_NEW", pd.Timestamp(ticket_ts), 0.9
    n["evidence_quote"] = "We still will not pay INV-25811 until it is reissued."
    alog = pd.DataFrame([{"ts": "2026-10-26T09:00:00", "invoice_id": "INV-25811", "action": "dispute_fixed",
                          "user": "Priya Nair", "note": "credit note", "item_key": "dispute:INV-25811"}])
    base = engine.decide(AS_OF, con, cfg=cfg, signals=sig, alog=alog, plans=pd.DataFrame(columns=engine.PLAN_COLS))
    new = engine.decide(AS_OF, con, cfg=cfg, signals=pd.concat([sig, n], ignore_index=True), alog=alog,
                        plans=pd.DataFrame(columns=engine.PLAN_COLS))
    b, r = base.set_index("invoice_id").loc["INV-25811"], new.set_index("invoice_id").loc["INV-25811"]
    assert "DISPUTE" not in str(b.rule_id)          # the fix released the old dispute
    assert "DISPUTE" in str(r.rule_id), (r.outcome, r.rule_id)   # the later ticket holds again, same day or next


# ------------------------------------------------------------------ A2
def _queue(day, key="dec:INV-25834:SEND_STAGE_21"):
    return q.queue_send(day, "INV-25834", key, "sent_on_click", "Marcus Bell", "Pat", "pat@example.com",
                        "Reminder", "Hello")


def test_paused_release_send_goes_next_day(scratch):
    D, D1 = "2026-10-30", "2026-11-02"
    _queue(D)
    q.set_setting("sending_paused", True, "Dana Ruiz", D)
    assert q.release(D)["released"] == 0
    q.set_setting("sending_paused", False, "Dana Ruiz", D1)
    assert "INV-25834" in [r["invoice_id"] for r in q.open_sends(D1)]
    assert "INV-25834" in set(q.pending_sends(D1, "queued").invoice_id)   # the D1 release picks it up


def test_late_approval_skips_desk_holiday(scratch, monkeypatch):
    cfg = dict(q._cfg(), desk_holidays=["2026-12-25"])
    monkeypatch.setattr(q, "_cfg", lambda: cfg)
    assert q.next_working_day("2026-12-24") == dt.date(2026, 12, 28)
    assert q.next_working_day("2026-10-30") == dt.date(2026, 11, 2)


# ------------------------------------------------------------------ A3
def test_locked_action_log_fails_closed(scratch):
    db = scratch / "actions.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE action_log (ts TEXT, as_of TEXT, item_key TEXT, invoice_id TEXT, action TEXT, "
              "user TEXT, note TEXT)")
    c.execute("INSERT INTO action_log VALUES ('2026-10-30T10:00:00','2026-10-30','review:INV-25708','INV-25708',"
              "'review_held','Marcus Bell','customer says paid by phone')")
    c.commit()
    c.close()
    assert len(engine.action_log(AS_OF, db)) == 1
    db.write_bytes(b"not a sqlite database at all, just junk bytes" * 100)
    with pytest.raises(Exception):
        engine.action_log(AS_OF, db)


# ------------------------------------------------------------------ A4
def test_llm_status_needs_dana_switch(monkeypatch):
    monkeypatch.setattr(llm, "legal_cleared", lambda: True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("LLM_PROVIDER_DPA_CONFIRMED", "1")
    monkeypatch.setitem(sys.modules, "anthropic", types.ModuleType("anthropic"))
    monkeypatch.setattr(q, "ai_mode", lambda: "off")
    assert llm.status()[0] is False
    monkeypatch.setattr(q, "ai_mode", lambda: "shadow")
    assert llm.status() == (True, "enabled")
