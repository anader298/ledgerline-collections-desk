"""An approved "Read, then send" item goes at the release (review B, M1, 4 Dec 2026).

Rule REVIEW_NO_VALID_CONTACT asks Marcus to confirm the recipient and approve. His Send queues the email with
action "approved" (or "edited_and_approved"); at 17:00 the decision is still REVIEW_NO_VALID_CONTACT, so the release
lets it go because a person approved it. The paid checks and every other hold still drop it.
Run: .venv/bin/python -m pytest tests/test_review_send_release.py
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

AS_OF = dt.date(2026, 10, 31)
INV = "INV-25890"   # Oyelaran Strategy: billing contact has left, shown to Marcus as "Read, then send"


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


def _approve(action="approved"):
    b = q.load(AS_OF)
    items = q.marcus_items(b)
    it = items[(items.kind == "review") & (items.invoice_id == INV)].iloc[0]
    assert it.item_key == f"dec:{INV}:REVIEW_NO_VALID_CONTACT"
    dr = b.drafts[b.drafts.invoice_id == INV].iloc[0]
    q.queue_send(AS_OF, INV, it.item_key, action, "Marcus Bell", dr.to_name, dr.to_email, dr.subject, dr.body)


def _check(person_approved):
    pend = pd.DataFrame({"invoice_id": [INV], "person_approved": [person_approved]})
    return engine.release_check(AS_OF, pend, ticket_mode="rules", plans=plans.empty()).set_index("invoice_id").loc[INV]


@pytest.mark.parametrize("action", ["approved", "edited_and_approved"])
def test_approved_review_item_is_released_and_written(scratch, action):
    _approve(action)
    assert q.release(AS_OF) == {"released": 1, "dropped": 0, "waiting": 0}
    assert [p.name for p in (scratch / "outbox" / str(AS_OF)).glob("*.eml")] == [f"{INV}.eml"]
    assert list(q.sent_log(AS_OF).invoice_id) == [INV]


def test_approved_review_item_paid_before_release_is_dropped(scratch, monkeypatch):
    real = core_views.invoice_state

    def paid(as_of, con=None, *a, **k):     # the invoice is marked paid in the ledger during the day
        df = real(as_of, con, *a, **k)
        return df.assign(is_unpaid_ledger=df["is_unpaid_ledger"] & (df["invoice_id"] != INV))
    monkeypatch.setattr(core_views, "invoice_state", paid)
    r = _check(True)
    assert not r.released and r.drop_kind == "paid" and r.drop_reason.startswith("paid before send")


def test_approved_review_item_with_a_dispute_before_release_is_held(monkeypatch):
    real = engine.decide

    def disputed(*a, **k):                  # a dispute ticket lands before 17:00
        d = real(*a, **k)
        m = d["invoice_id"] == INV
        d.loc[m, ["outcome", "rule_id", "evidence_ids"]] = ["hold", "HOLD_DISPUTE", "T-TEST"]
        return d
    monkeypatch.setattr(engine, "decide", disputed)
    r = _check(True)
    assert not r.released and r.drop_kind == "held" and r.drop_reason.startswith("held before send: HOLD_DISPUTE")


def test_review_item_without_person_approval_is_not_released():
    r = _check(False)
    assert not r.released and r.drop_reason == "held before send: REVIEW_NO_VALID_CONTACT"
    r = engine.release_check(AS_OF, [INV], ticket_mode="rules", plans=plans.empty()).set_index("invoice_id").loc[INV]
    assert not r.released                   # callers that pass no flag (the replay) keep the old behaviour


HEAD = TOOL / "build" / "out" / "eval_headline.parquet"


@pytest.mark.skipif(not HEAD.exists(), reason="run make eval first")
def test_replay_headline_is_unchanged():
    h = pd.read_parquet(HEAD).set_index("policy").loc["tool_rules"]
    assert (h.sends_total, h.chased_payer, h.chased_disputer) == (341, 0, 0)
