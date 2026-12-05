"""REVIEW_K fixes in the engine, the queue and the app (reviews/REVIEW_K.md, 4 Dec 2026).

M1  a dispute marked fixed releases the reminder pause on the next run; after a reissue the corrected invoice runs its
    own reminder schedule (the engine reads dispute_fixed; disputes stay on the old invoice)
M2  queue_data.fix_dispute: only the desk owner, the item's owner or Dana; an off-list promise needs Maya or the Head
    of Sales recorded as approver; the Disputes screen disables Fixed for everyone else
M5  desk-wide automatic mode: the returning owner's re-watch puts every eligible template back on her click

Each test failed on f3e6a6b. Scratch action log; never touches tool/state or tool/outbox. Never sends anything.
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


def run(con, cfg, day, alog=EMPTY):
    day = dt.date.fromisoformat(str(day))
    return engine.decide(day, con, cfg, signals=ts.ticket_signals(day, con, mode="rules", cfg=cfg),
                         alog=alog, plans=plans.empty()).set_index("invoice_id")


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


# ================================================================ M1 reminders restart
@pytest.mark.parametrize("how", ["credit note issued", "invoice stands, customer told"])
def test_m1_a_fixed_dispute_releases_the_pause_on_the_next_run(con, cfg, how):
    inv = "INV-25787"                                       # Riverside Partners, $60,576, solved and unchanged
    base = run(con, cfg, AS_OF)
    assert base.loc[inv, "rule_id"] == "HOLD_DISPUTE"
    fixed = log(("2026-10-31T09:30:00", inv, "dispute_fixed", "Priya Nair", how, f"dispute:{inv}"))
    after = run(con, cfg, "2026-11-02", fixed)
    assert after.loc[inv, "rule_id"] not in ("HOLD_DISPUTE", "HOLD_ACCOUNT_DISPUTE")
    # the customer's other invoices are no longer paused at account level by this dispute
    linked = after[after.rule_id == "HOLD_ACCOUNT_DISPUTE"].linked_dispute.fillna("")
    assert not linked.str.contains(inv).any()


def test_m1_a_new_dispute_after_the_fix_holds_it_again(con, cfg):
    """The release is dated: a dispute ticket created after the fix day holds the invoice again (fails safe)."""
    inv = "INV-25787"
    early = log(("2026-10-01T09:30:00", inv, "dispute_fixed", "Priya Nair", "credit note issued", f"dispute:{inv}"))
    assert run(con, cfg, AS_OF, early).loc[inv, "rule_id"] == "HOLD_DISPUTE"   # its ticket came after 1 Oct


def test_m1_after_a_reissue_the_corrected_invoice_gets_a_stage_decision(con, cfg):
    base = run(con, cfg, AS_OF)
    ad = base[base.rule_id == "HOLD_ACCOUNT_DISPUTE"].iloc[0]
    old, new = ad.linked_dispute.split(" ")[0].split(",")[0], ad.name
    rp = log(("2026-10-31T09:00:00", old, "invoice_replaced", "Priya Nair", "seats corrected", f"replace:{old}:{new}"),
             ("2026-10-31T09:01:00", old, "dispute_fixed", "Priya Nair", "reissued: replaced by " + new, f"dispute:{old}"))
    dec = run(con, cfg, AS_OF, rp)
    assert dec.loc[old, "rule_id"] == "NO_ACTION_REPLACED"
    assert dec.loc[new, "rule_id"] not in ("HOLD_DISPUTE", "HOLD_ACCOUNT_DISPUTE")


# ================================================================ M2 who may mark it fixed (server and screen)
def test_m2_fix_dispute_is_checked_on_the_server(scratch):
    dq = q.dispute_queue(AS_OF).set_index("invoice_id")
    todo = dq[(dq.state == "to fix") & ~dq.off_list].index
    for who in ("Nick Ferraro", "Jules Tan", "Ana Duarte", "Someone", "Marcus Bell", "Ravi Quill"):
        with pytest.raises(ValueError, match="can mark a dispute fixed"):
            q.fix_dispute(AS_OF, todo[0], "credit note issued", who)
    assert not len(q.actions())
    q.fix_dispute(AS_OF, todo[0], "credit note issued", "Priya Nair")
    q.fix_dispute(AS_OF, todo[1], "invoice stands, customer told", "Dana Ruiz")
    with pytest.raises(ValueError, match="off-list promise"):
        q.fix_dispute(AS_OF, "INV-25765", "credit note issued", "Dana Ruiz")
    q.fix_dispute(AS_OF, "INV-25765", "credit note issued", "Dana Ruiz", "CN-1", approver="Maya Lindqvist")
    a = q.actions().iloc[-1]
    assert a.user == "Dana Ruiz" and "approved by Maya Lindqvist" in a.note and "CN-1" in a.note


def test_m2_the_disputes_screen_disables_fixed_for_everyone_else(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    for user, enabled in (("Jules Tan", False), ("Nick Ferraro", False), ("Priya Nair", True)):
        at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
        at.query_params["user"] = user
        at.query_params["screen"] = "disputes"
        at.run()
        assert not at.exception
        btns = [b for b in at.button if b.key and b.key.startswith("dsp:")]
        assert btns and all(b.disabled != enabled for b in btns), user
    assert not len(q.actions())


# ================================================================ M5 desk-wide automatic mode
def test_m5_desk_wide_mode_puts_every_template_on_the_returning_owners_click(scratch, monkeypatch):
    cfg = dict(engine.load_config(), desk_owner_schedule=[{"from": "2027-03-01", "name": "Marcus Bell"},
                                                          {"from": "2027-06-07", "name": "Priya Nair"}])
    monkeypatch.setattr(q, "_cfg", lambda: cfg)
    assert q.auto_allowed("2027-06-07", supervised=False) == []
    assert q.rewatch_on_click("2027-06-07", desk_wide=True) == ["courtesy", "day7", "failed_card"]
    assert "courtesy" in q.auto_allowed("2027-06-04", supervised=False)        # before her return, as before
