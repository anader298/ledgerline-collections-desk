"""Workstream E: queue data behaviour (action log persistence, off switch, replay).
Uses a temporary action log and outbox; never touches tool/state or tool/outbox."""
import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collections"))
import engine  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402


@pytest.fixture(autouse=True)
def _scratch(tmp_path, monkeypatch):
    """Every test gets its own action log, outbox and plans, restored afterwards. The old _isolate set the module
    globals by hand and never restored them, and left the engine on the real tool/state/actions.db and the real
    plans, so results depended on test order and on whatever the app had written to tool/state."""
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())


def _isolate(tmp):
    """Kept for the call sites; the autouse fixture above does the isolation."""


def test_confirm_match_clears_item_and_persists(tmp_path):
    _isolate(tmp_path)
    b = q.load("2026-10-31")
    items = q.marcus_items(b)
    rc = items[items.kind == "receipt"]
    assert len(rc), "PAY-65805 should need a pick on 31 Oct"
    key = rc.item_key.iloc[0]
    q.log_action(b.as_of, key, "match_confirmed", "test", "INV-25852")
    again = q.marcus_items(q.load("2026-10-31"))  # fresh load = restart
    assert key not in set(again.item_key)


def test_top50_never_in_marcus_lane(tmp_path):
    _isolate(tmp_path)
    b = q.load("2026-10-31")
    m = q.marcus_items(b)
    top = set(b.unpaid[b.unpaid.is_top50.fillna(False)].invoice_id)
    assert not (set(m.invoice_id.dropna()) & top)


def test_off_switch_blocks_sends(tmp_path):
    _isolate(tmp_path)
    q.set_setting("sending_paused", True, "test", "2026-10-31")
    try:
        q.write_eml("2026-10-31", "INV-X", "a", "a@x.example", "s", "b")
        raise AssertionError("send went out while paused")
    except RuntimeError:
        pass
    assert not (tmp_path / "outbox").exists()


def test_supervised_default_means_no_auto_sends(tmp_path):
    _isolate(tmp_path)
    assert q.setting("supervised")
    assert q.run_auto_sends(q.load("2026-10-31")) == 0


def test_replay_uses_only_earlier_data(tmp_path):
    _isolate(tmp_path)
    b = q.load("2026-09-15")
    assert b.as_of == dt.date(2026, 9, 15)
    assert q.sql("SELECT count(*) AS n FROM u WHERE issue_date > DATE '2026-09-15'", u=b.unpaid).n.iloc[0] == 0
    assert len(b.decisions)


def test_held_dispute_inv_25787(tmp_path):
    _isolate(tmp_path)
    h = q.holds(q.load("2026-10-31"))
    r = h[h.invoice_id == "INV-25787"]
    assert len(r) and r.reason_group.iloc[0] == "Dispute" and r.age_days.iloc[0] >= 0


# ---- Review E fixes (2026-12-04)
def _duck(query, **frames):
    return q.sql(query, **frames)


def test_dana_strip_ties_to_lead_numbers(tmp_path):
    """Overdue list 54 / 633,245; disputed 14 / 309,000 (overdue_now joined to ticket text);
    after matching = before less the auto-band matched invoices."""
    root = Path(__file__).resolve().parents[2]
    if not (root / "dataroom.duckdb").exists():
        pytest.skip("dataroom.duckdb is not next to tool/")
    _isolate(tmp_path)
    import duckdb
    ro = duckdb.connect(str(root / "dataroom.duckdb"), read_only=True)
    lead = ro.execute("""SELECT count(*) n, sum(amount) amt FROM finance.overdue_now""").fetchone()
    disp = ro.execute("""SELECT count(DISTINCT od.invoice_id) n, sum(DISTINCT od.amount) amt
        FROM finance.overdue_now od JOIN support.tickets t ON t.customer_id = od.customer_id
        WHERE regexp_matches(t.subject || ' ' || t.body, od.invoice_id)""").fetchone()
    inv = ro.execute("""SELECT DISTINCT od.invoice_id, od.amount FROM finance.overdue_now od
        JOIN support.tickets t ON t.customer_id = od.customer_id
        WHERE regexp_matches(t.subject || ' ' || t.body, od.invoice_id)""").df()
    exp_disp = _duck("SELECT sum(amount) AS a FROM inv", inv=inv).a.iloc[0]
    m = q.maya_metrics(q.load("2026-10-31"))
    assert (m["n_before_matching"], m["overdue_before_matching"]) == lead
    assert m["n_disputed"] == disp[0] and m["disputed"] == exp_disp
    tie = q.sql("SELECT ? - ? - ? AS x", [m["overdue_before_matching"], m["matched_amount"],
                                           m["overdue_after_matching"]]).x.iloc[0]
    assert tie == 0


def test_marcus_never_sees_top50_anywhere(tmp_path):
    _isolate(tmp_path)
    b = q.load("2026-10-31")
    y = q.load("2026-10-30")
    ch = q.changes(b, y)
    assert "is_top50" in ch.columns and "is_top50" in q.holds(b).columns
    top = set(b.unpaid[b.unpaid.is_top50.fillna(False)].invoice_id)
    assert not (set(q.batch_groups(b, q.marcus_items(b)).invoice_id) & top)


def test_first_run_batch_one_click_per_template(tmp_path):
    _isolate(tmp_path)
    b = q.load("2026-10-31")
    items = q.marcus_items(b)
    g = q.batch_groups(b, items)
    n_send = int((b.decisions.outcome == "send").sum())  # 34 since the account-level dispute hold (was 35)
    assert q.is_first_run(b.as_of) and len(g) == n_send
    # ORDER BY: without it DuckDB returns the groups in any order under load, and iloc[0] below picked day7 or
    # failed_card at random, where two invoices of one customer share one email (12 approvals, 11 emails). That was
    # the order-dependent failure. courtesy (first by name) has one invoice per customer.
    per = _duck("SELECT template_id, count(*) n FROM g GROUP BY 1 ORDER BY template_id", g=g)
    # day21: INV-25834, whose dispute ticket T881039 arrives at 09:04 on 31 Oct, after the 08:00 cut-off
    assert set(per.template_id) == {"courtesy", "failed_card", "day7", "day21"}
    tid = per.template_id.iloc[0]
    n = q.batch_send(b, items, tid, "Marcus Bell")
    assert n == int(per[per.template_id == tid].n.iloc[0])
    # the click queues the group for the 17:00 release; nothing is sent yet
    assert not len(q.sent_log(b.as_of)) and not (tmp_path / "outbox" / "2026-10-31").exists()
    assert len(q.pending_sends(b.as_of, "queued")) == n
    assert len(q.batch_groups(b, q.marcus_items(b))) == n_send - n  # cleared, other groups untouched
    r = q.release(b.as_of)
    assert r["released"] + r["dropped"] == n
    log = q.sent_log(b.as_of)
    assert len(log) == r["released"] and set(log.action) <= {"batch_approved"}
    assert len(list((tmp_path / "outbox" / "2026-10-31").glob("*.eml"))) == r["released"]
    assert q.supervised_stats(b.as_of)["batched"] == r["released"]


def test_batch_refused_while_paused(tmp_path):
    _isolate(tmp_path)
    b = q.load("2026-10-31")
    items = q.marcus_items(b)
    q.set_setting("sending_paused", True, "test", "2026-10-31")
    try:
        q.batch_send(b, items, "day7", "Marcus Bell")
        raise AssertionError("batch went out while paused")
    except RuntimeError:
        pass
    assert not (tmp_path / "outbox" / "2026-10-31").exists()
    assert not len(q.sent_log(b.as_of))


def test_first_run_ends_after_a_day_of_sends(tmp_path):
    _isolate(tmp_path)
    q.log_action("2026-10-30", "dec:INV-X:R", "sent_on_click", "Marcus Bell", "INV-X")
    assert not q.is_first_run("2026-10-31")
