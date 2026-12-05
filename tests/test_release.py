"""Send-time recheck (4 Dec 2026). The 08:00 run builds the queue; nothing is sent until the release (config
release_hour, 17:00), after the day's bank and Stripe receipts. At release every pending send is re-checked against
receipts dated that day (including an unapplied receipt from the same payer for the exact amount) and tickets created
before 17:00; a covered send is dropped and logged "paid before send". A supervised click only queues the send.
Run: .venv/bin/python -m pytest tool/tests/test_release.py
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

COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]
EMPTY = pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})
NO_PLANS = plans.empty()
AS_OF = dt.date(2026, 10, 31)

# The 11 payers the honest 08:00 replay chased (AI off): each receipt is dated the send day.
SAME_DAY_PAYERS = [("INV-25583", "2026-08-04"), ("INV-25598", "2026-08-07"), ("INV-25600", "2026-08-08"),
                   ("INV-25627", "2026-08-13"), ("INV-25642", "2026-08-18"), ("INV-25734", "2026-09-09"),
                   ("INV-25779", "2026-09-19"), ("INV-25795", "2026-09-26"), ("INV-25804", "2026-09-27"),
                   ("INV-25688", "2026-10-18"), ("INV-25901", "2026-10-18")]


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return dict(engine.load_config(), sends_enabled=True)


def morning(con, cfg, day):
    sig = ts.ticket_signals(day, con, mode="rules", cfg=cfg)
    return engine.decide(day, con, cfg, signals=sig, alog=EMPTY, plans=NO_PLANS).set_index("invoice_id"), sig


def check(con, cfg, day, invs, sig=None, **kw):
    return engine.release_check(day, invs, con, dict(cfg, **kw), signals=sig, alog=EMPTY, ticket_mode="rules",
                                plans=NO_PLANS).set_index("invoice_id")


def test_release_hour_is_configurable_and_later_than_the_morning(cfg):
    assert engine.cutoff_hour(cfg, "morning") == 8 and engine.cutoff_hour(cfg, "release") == cfg["release_hour"] == 17
    assert engine.cutoff_hour(dict(cfg, release_hour=18), "release") == 18
    with pytest.raises(ValueError):
        engine.cutoff_hour(cfg, "noon")


@pytest.mark.parametrize("inv,day", SAME_DAY_PAYERS)
def test_same_day_payer_is_queued_at_0800_and_dropped_at_release(con, cfg, inv, day):
    d = dt.date.fromisoformat(day)
    dec, sig = morning(con, cfg, d)
    assert dec.loc[inv, "outcome"] == "send"            # the 08:00 run cannot see the receipt
    r = check(con, cfg, d, [inv], sig).loc[inv]
    assert not r.released and r.drop_kind == "paid"
    assert r.drop_reason.startswith("paid before send: PAY-")


def test_same_payer_exact_amount_drops_even_without_a_matcher_link(con, cfg, monkeypatch):
    """The matcher is switched off: the release still drops INV-25583 on the same-payer exact-amount check."""
    none = (pd.DataFrame(columns=["payment_id", "invoice_id", "band", "customer_id", "received_date"]),
            pd.DataFrame(columns=["customer_id", "payment_ids"]), "test")
    monkeypatch.setattr(engine, "payment_evidence", lambda *a, **k: none)
    r = check(con, cfg, dt.date(2026, 8, 4), ["INV-25583"]).loc["INV-25583"]
    assert not r.released and r.drop_kind == "paid"
    assert "from the same payer for the exact amount" in r.drop_reason and "PAY-65447" in r.evidence_ids


def test_unpaid_sends_are_released(con, cfg):
    dec, sig = morning(con, cfg, AS_OF)
    sends = [i for i in dec[dec.outcome == "send"].index if i not in ("INV-25867", "INV-25834")]
    r = check(con, cfg, AS_OF, sends, sig)
    assert len(r) == len(sends) and r.released.all() and r.drop_reason.isna().all()


def test_release_sees_receipts_dated_today(con, cfg):
    """PAY-65808 (Yardley & Duarte) is received on 31 Oct: queued at 08:00, dropped at 17:00 as paid."""
    dec, sig = morning(con, cfg, AS_OF)
    assert dec.loc["INV-25867", "outcome"] == "send"
    r = check(con, cfg, AS_OF, ["INV-25867"], sig).loc["INV-25867"]
    assert not r.released and r.drop_kind == "paid" and "PAY-65808" in r.drop_reason


def test_release_sees_tickets_before_the_release_hour_only(con, cfg):
    """T881039 disputes INV-25834 at 09:04 on 31 Oct: after the 08:00 run, before 17:00. A release at 09:00 would
    not see it; at 10:00 or 17:00 it holds the send."""
    dec, sig = morning(con, cfg, AS_OF)
    assert dec.loc["INV-25834", "outcome"] == "send"
    at17 = check(con, cfg, AS_OF, ["INV-25834"], sig).loc["INV-25834"]
    assert not at17.released and at17.drop_kind == "held" and at17.drop_reason.startswith("held before send: HOLD_DISPUTE")
    assert not check(con, cfg, AS_OF, ["INV-25834"], sig, release_hour=10).loc["INV-25834"].released
    assert check(con, cfg, AS_OF, ["INV-25834"], sig, release_hour=9).loc["INV-25834"].released


def test_empty_queue_is_a_no_op(con, cfg):
    assert not len(engine.release_check(AS_OF, [], con, cfg))


# ---------------------------------------------------------------- the queue UI
@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


def _click(b, items, inv):
    it = items[(items.kind == "send_click") & (items.invoice_id == inv)].iloc[0]
    dr = b.drafts[b.drafts.invoice_id == inv].iloc[0]
    q.queue_send(b.as_of, inv, it.item_key, "sent_on_click", "Marcus Bell", dr.to_name, dr.to_email, dr.subject, dr.body)
    return it.item_key


def test_click_queues_for_release_and_release_drops_the_payer(scratch):
    b = q.load(AS_OF)
    items = q.marcus_items(b)
    paid = "INV-25867"                                     # PAY-65808 lands on 31 Oct
    other = items[(items.kind == "send_click") & ~items.invoice_id.isin([paid, "INV-25834"])].invoice_id.iloc[0]
    k_paid, k_other = _click(b, items, paid), _click(b, items, other)
    # nothing sent at the click: no .eml, no send in the log, both waiting, both off Marcus's to-do list
    assert not (scratch / "outbox").exists() and not len(q.sent_log(AS_OF))
    pend = q.pending_sends(AS_OF, "queued")
    assert set(pend.invoice_id) == {paid, other}
    a = q.actions()
    assert set(a.action) == {"queued_for_release"} and a.note.str.contains("queued for 17:00 release").all()
    left = set(q.marcus_items(q.load(AS_OF)).item_key)
    assert k_paid not in left and k_other not in left
    # the engine does not count a queued send as sent
    assert engine.decide(AS_OF, ticket_mode="rules", plans=plans.empty()).set_index("invoice_id").loc[other, "outcome"] == "send"

    r = q.release(AS_OF)
    assert r == {"released": 1, "dropped": 1, "waiting": 0}
    assert [p.name for p in (scratch / "outbox" / str(AS_OF)).glob("*.eml")] == [f"{other}.eml"]
    log = q.sent_log(AS_OF)
    assert list(log.invoice_id) == [other] and list(log.action) == ["sent_on_click"]
    drop = q.actions().query("action == 'dropped_at_release'").iloc[0]
    assert drop.invoice_id == paid and drop.note.startswith("paid before send: PAY-65808")
    st = q.pending_sends(AS_OF).set_index("invoice_id").status
    assert (st[paid], st[other]) == ("dropped", "sent")
    # a second release does nothing; the released send now counts as sent for the engine
    assert q.release(AS_OF) == {"released": 0, "dropped": 0, "waiting": 0}
    after = engine.decide(AS_OF, ticket_mode="rules", plans=plans.empty()).set_index("invoice_id")
    assert after.loc[other, "rule_id"] == "NO_ACTION_WAITING"   # stage sent: not owed again
    assert after.loc[paid, "outcome"] == "send"                 # never sent: the 08:00 view still owes it


def test_release_waits_while_sending_is_off(scratch):
    b = q.load(AS_OF)
    items = q.marcus_items(b)
    inv = items[items.kind == "send_click"].invoice_id.iloc[0]
    _click(b, items, inv)
    q.set_setting("sending_paused", True, "test", AS_OF)
    assert q.release(AS_OF) == {"released": 0, "dropped": 0, "waiting": 1}
    assert not (scratch / "outbox").exists() and len(q.pending_sends(AS_OF, "queued")) == 1
    with pytest.raises(RuntimeError):
        _click(b, items, items[items.kind == "send_click"].invoice_id.iloc[1])


def test_queue_refuses_an_unknown_action(scratch):
    with pytest.raises(ValueError):
        q.queue_send(AS_OF, "INV-X", "k", "shouted", "Marcus Bell", "a", "a@x.example", "s", "b")


# ---------------------------------------------------------------- the replay (after make eval)
HEAD = TOOL / "build" / "out" / "eval_headline.parquet"


@pytest.mark.skipif(not HEAD.exists(), reason="run make eval first")
def test_replay_chases_no_payer_and_no_disputer():
    h = pd.read_parquet(HEAD).set_index("policy")
    for pol in ("tool_rules", "tool_ai"):
        assert h.loc[pol, "chased_payer"] == 0 and h.loc[pol, "chased_disputer"] == 0, pol
        assert h.loc[pol, "dropped_paid_before_send"] >= len(SAME_DAY_PAYERS), pol


# ---------------------------------------------------------------- no UI path writes before the release
def _outbox_files(root):
    return sorted(p.name for p in (root / "outbox").rglob("*.eml")) if (root / "outbox").exists() else []


def test_no_ui_path_writes_to_the_outbox_before_the_release(scratch):
    """Evidence for "0 payers chased": every way a reminder can be approved (a per-item Send click in the app,
    a first-run batch approve, auto mode) only queues it. Nothing reaches the outbox until q.release runs."""
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415

    # 1. per-item Send click, through the real Streamlit screen
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300).run()
    assert not at.exception
    send = [btn for btn in at.button if btn.key and btn.key.startswith("dec:") and btn.key.endswith("go")
            and btn.label == "Send"]
    assert send, "no per-item Send button on Marcus's screen"
    at = send[0].click().run()
    assert not at.exception
    assert _outbox_files(scratch) == [], "a Send click wrote to the outbox"
    assert len(q.pending_sends(AS_OF, "queued")) == 1
    assert set(q.actions().action) == {"queued_for_release"}
    assert any("Queued for 17:00 release" in m.value for m in at.markdown)

    # 2. first-run batch approve
    b = q.load(AS_OF)
    items = q.marcus_items(b)
    g = q.batch_groups(b, items)
    n = q.batch_send(b, items, g.template_id.iloc[0], "Marcus Bell")
    assert n > 0 and _outbox_files(scratch) == [], "a batch approve wrote to the outbox"

    # 3. auto mode (supervised off): today's sends are queued, not written
    q.set_setting("supervised", False, "Dana Ruiz", AS_OF)
    n_auto = q.run_auto_sends(q.load(AS_OF))
    assert n_auto > 0 and _outbox_files(scratch) == [], "auto mode wrote to the outbox"
    assert q.run_auto_sends(q.load(AS_OF)) == 0      # queued once per day

    queued = q.pending_sends(AS_OF, "queued")
    assert len(queued) == 1 + n + n_auto
    assert not len(q.sent_log(AS_OF))                 # no send logged before the release
    # only the release writes, and only what it re-checked and kept
    r = q.release(AS_OF)
    assert r["released"] + r["dropped"] == len(queued)
    assert len(_outbox_files(scratch)) == r["released"]


def test_only_the_release_calls_write_eml():
    """Static guard: the one call to write_eml in the UI code is inside queue_data.release."""
    import ast  # noqa: PLC0415
    calls = []
    for path in (TOOL / "app.py", TOOL / "collections" / "queue_data.py"):
        tree = ast.parse(path.read_text())
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef):
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) == "write_eml":
                        calls.append((path.name, fn.name))
        top = [n for n in tree.body if not isinstance(n, (ast.FunctionDef, ast.ClassDef))]
        assert not any(isinstance(c, ast.Call) and getattr(c.func, "attr", getattr(c.func, "id", None)) == "write_eml"
                       for n in top for c in ast.walk(n)), path.name
    assert sorted(set(calls)) == [("queue_data.py", "release")], calls
