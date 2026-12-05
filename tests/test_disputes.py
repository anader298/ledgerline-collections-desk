"""Disputes to fix (Maya, 4 Dec 2026, MAYA_LOG 08:47 to 08:51; part3/sql d01 to d09).

A billing ticket (one that names an unpaid invoice) solved while the invoice is unchanged goes to the desk owner the
next working morning on a 14-day clock; past day 14, and from day one for a top-50 account, to Dana as well. Off-list
promises go to Maya and Renata. The 31 Oct replay is checked against the analysis, read from the data room with
DuckDB. Uses a scratch action log; never touches tool/state or tool/outbox. Never sends anything.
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
import desk_calendar  # noqa: E402
import disputes  # noqa: E402
import drafting  # noqa: E402
import engine  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
DATAROOM = TOOL.parent / "dataroom.duckdb"
COLS = ["ts", "invoice_id", "action", "user", "note", "item_key"]


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return engine.load_config()


@pytest.fixture(scope="module")
def replay(con, cfg):
    return disputes.replay(AS_OF, con, cfg)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


def log(*rows) -> pd.DataFrame:
    return pd.DataFrame(list(rows), columns=COLS) if rows else pd.DataFrame({c: pd.Series(dtype=str) for c in COLS})


# ---------------------------------------------------------------- made-up cases
def inv(*rows) -> pd.DataFrame:
    """(invoice_id, customer_id, amount, is_top50[, unpaid])"""
    out = []
    for r in rows:
        iid, cid, amt, top = r[:4]
        out.append(dict(invoice_id=iid, customer_id=cid, customer_name=f"Customer {cid}", amount=float(amt),
                        is_top50=top, is_overdue=True, days_past_due=20, account_manager="Someone",
                        is_unpaid_ledger=r[4] if len(r) > 4 else True))
    return pd.DataFrame(out)


def tix(*rows) -> pd.DataFrame:
    """(ticket_id, customer_id, created_at, resolved_at, body[, category])"""
    out = []
    for r in rows:
        tid, cid, c, res, body = r[:5]
        out.append(dict(ticket_id=tid, customer_id=cid, created_at=pd.Timestamp(c),
                        resolved_at=pd.Timestamp(res) if res else pd.NaT, subject="Invoice question", body=body,
                        assignee="Ana Duarte", category=r[5] if len(r) > 5 else "Billing"))
    return pd.DataFrame(out)


def run(day, i, t, pay=None, alog=None, cfg=None):
    return disputes.queue(day, i, t, pay, alog, cfg or {"morning_cutoff_hour": 8, "desk_owner": "Priya Nair",
                                                       "desk_owner_schedule": [{"from": "2027-03-01",
                                                                                "name": "Marcus Bell"}],
                                                       "desk_holidays": ["2026-12-25", "2027-01-01"]}
                          ).set_index("invoice_id")


SEATS = "INV-10001 bills us for 24 users. We have 17. Reissue it."


# ================================================================ the 31 Oct replay
def test_export_view_reproduces_the_analysis(replay):
    e = replay["export"]
    assert (int(e["n_disputed"]), e["disputed_amount"]) == (14, 309000.0)
    assert (int(e["n_solved_unchanged"]), e["solved_unchanged_amount"]) == (11, 233760.0)
    assert e["median_days_since_ticket"] == 37 and e["median_days_to_solve"] == 1
    assert e["top50_amount"] == 199392.0


@pytest.mark.skipif(not DATAROOM.exists(), reason="dataroom.duckdb is not next to tool/")
def test_export_view_matches_d01_and_d06_run_on_the_data_room(replay):
    d = duckdb.connect(str(DATAROOM), read_only=True)
    try:
        d01 = d.execute((TOOL.parent / "part3/sql/d01_disputes.sql").read_text()).df()
        d06 = d.execute("""SELECT count(*) n, sum(amount) a FROM finance.overdue_now od
                           WHERE EXISTS (SELECT 1 FROM support.tickets t WHERE t.customer_id = od.customer_id
                             AND regexp_matches(t.subject || ' ' || t.body, od.invoice_id) AND t.status = 'solved')""").df()
    finally:
        d.close()
    ex = replay["export_rows"]
    assert set(ex.invoice_id) == set(d01.invoice_id) and ex.amount.sum() == d01.amount.sum()
    assert set(ex[ex.solved_unchanged].invoice_id) == set(d01[d01.ticket_status == "solved"].invoice_id)
    assert (int(d06.n.iloc[0]), float(d06.a.iloc[0])) == (11, 233760.0)


def test_morning_run_sees_one_fewer_and_says_why(replay):
    """The 08:00 run on 31 Oct cannot see T881039 (opened 09:04 that day, solved 2 Nov). It joins on Tue 3 Nov."""
    m = replay["morning"]
    assert (int(m["n_disputed"]), m["disputed_amount"]) == (13, 267432.0)
    assert (int(m["n_solved_unchanged"]), m["solved_unchanged_amount"]) == (10, 192192.0)
    assert (int(m["n_to_fix"]), int(m["n_with_support"])) == (10, 3)
    d = replay["diff"]
    assert list(d.invoice_id) == ["INV-25834"] and d.amount.iloc[0] == 41568.0
    assert pd.Timestamp(d.handoff_on.iloc[0]).date() == dt.date(2026, 11, 3)


def test_morning_of_3_nov_has_all_eleven_on_the_queue(con, cfg):
    s = disputes.summary(disputes.from_db("2026-11-03", con, None, cfg), "2026-11-03")
    assert (int(s["n_disputed"]), s["disputed_amount"]) == (14, 309000.0)
    assert (int(s["n_to_fix"]), s["to_fix_amount"]) == (11, 233760.0)


@pytest.mark.skipif(not DATAROOM.exists(), reason="dataroom.duckdb is not next to tool/")
def test_likely_cause_matches_d09(replay):
    """Keywords on the ticket text give the same split as the hand coding in d09: 7 product changes, 5 promises,
    2 customer details, with the same dollars."""
    d = duckdb.connect(str(DATAROOM), read_only=True)
    try:
        sql = (TOOL.parent / "part3/sql/d09_causes.sql").read_text().split(";")
        for stmt in sql[:2]:
            d.execute(stmt)
        hand = d.execute("""SELECT invoice_id, CASE cause WHEN 'promise not recorded' THEN 'promise'
                              WHEN 'product change not billed' THEN 'product change' ELSE 'customer detail' END AS cause
                            FROM cause""").df()
        sums = d.execute(sql[2]).df()
    finally:
        d.close()
    ex = replay["export_rows"].set_index("invoice_id")
    assert dict(zip(hand.invoice_id, hand.cause)) == ex.cause.to_dict()
    got = ex.groupby("cause").amount.agg(["count", "sum"])
    for r in sums.itertuples():
        key = {"promise not recorded": "promise", "product change not billed": "product change"}.get(r.cause, "customer detail")
        assert got.loc[key, "count"] == r.n and round(got.loc[key, "sum"]) == r.dollars


def test_billing_ticket_is_by_invoice_named_not_zendesk_category(replay):
    """3 of the 11 solved disputes are filed How-to or with no category; they still count."""
    ex = replay["export_rows"].set_index("invoice_id")
    for iid in ("INV-25712", "INV-25539", "INV-25834"):
        assert ex.loc[iid, "solved_unchanged"], iid


def test_off_list_promises_are_the_two_from_the_analysis(replay, cfg):
    ex = replay["export_rows"]
    off = ex[ex.off_list].set_index("invoice_id")
    assert sorted(off.index) == ["INV-25765", "INV-25811"]
    assert "50% discount" in off.loc["INV-25765", "off_list_why"]
    assert "multi-year" in off.loc["INV-25811", "off_list_why"]
    # a waived fee is a promise, but on the list
    assert ex.set_index("invoice_id").loc["INV-25730", "cause"] == "promise"
    assert not ex.set_index("invoice_id").loc["INV-25730", "off_list"]
    assert disputes.people(cfg) == {"vp_finance": "Dana Ruiz", "coo": "Maya Lindqvist", "head_of_sales": "Renata Kowalczyk"}


def test_off_list_threshold_is_the_price_list_10_percent():
    i = inv(("INV-10001", "C1", 1000, False), ("INV-10002", "C2", 1000, False), ("INV-10003", "C3", 1000, False))
    t = tix(("T1", "C1", "2026-10-01 10:00", "2026-10-01 12:00", "Your account manager offered 10% off. INV-10001"),
            ("T2", "C2", "2026-10-01 10:00", "2026-10-01 12:00", "Sales promised a 12% discount on INV-10002"),
            ("T3", "C3", "2026-10-01 10:00", "2026-10-01 12:00", "INV-10003 has 20% VAT, we are reverse charge"))
    r = run(AS_OF, i, t)
    assert not r.loc["INV-10001", "off_list"] and r.loc["INV-10002", "off_list"]
    assert r.loc["INV-10003", "cause"] == "customer detail" and not r.loc["INV-10003", "off_list"]


# ================================================================ routing and the clock
def test_handoff_next_working_morning_and_day_one():
    i = inv(("INV-10001", "C1", 1000, False))
    t = tix(("T1", "C1", "2026-10-29 10:00", "2026-10-30 15:00", SEATS))       # solved Friday
    fri = run("2026-10-30", i, t)                                                # before the cut-off nothing
    assert not len(fri) or fri.loc["INV-10001", "state"] != "to fix"
    sat = run("2026-10-31", i, t).loc["INV-10001"]
    assert sat.state == "arrives Mon 02 Nov" and pd.isna(sat.clock_day) and sat.solved_unchanged
    mon = run("2026-11-02", i, t).loc["INV-10001"]
    assert mon.state == "to fix" and mon.clock_day == 1 and mon.owner == "Priya Nair"
    assert mon.cause == "product change"


def test_handoff_skips_a_desk_holiday():
    i = inv(("INV-10001", "C1", 1000, False))
    t = tix(("T1", "C1", "2026-12-23 10:00", "2026-12-24 11:00", SEATS))       # solved Thu 24 Dec; 25 Dec closed
    r = run("2026-12-28", i, t).loc["INV-10001"]
    assert pd.Timestamp(r.handoff_on).date() == dt.date(2026, 12, 28) and r.clock_day == 1


def test_past_day_14_goes_to_dana_and_owner_follows_the_schedule():
    i = inv(("INV-10001", "C1", 1000, False))
    t = tix(("T1", "C1", "2027-02-10 10:00", "2027-02-11 11:00", SEATS))       # handed over Fri 12 Feb
    d14 = run("2027-02-25", i, t).loc["INV-10001"]
    d15 = run("2027-02-26", i, t).loc["INV-10001"]
    assert (d14.clock_day, bool(d14.past_clock)) == (14, False)
    assert (d15.clock_day, bool(d15.past_clock)) == (15, True)
    assert d15.owner == "Priya Nair" and run("2027-03-01", i, t).loc["INV-10001", "owner"] == "Marcus Bell"


def test_top50_goes_to_dana_from_day_one():
    i = inv(("INV-10001", "C1", 50000, True))
    t = tix(("T1", "C1", "2026-10-28 10:00", "2026-10-29 11:00", SEATS))
    r = run("2026-10-30", i, t).loc["INV-10001"]
    assert r.clock_day == 1 and r.dana_from_day_one and not r.past_clock


def test_top50_invoice_past_day_14_is_with_dana_once(replay):
    """Riverside Partners INV-25787 ($60,576, top 50), handed over 14 Oct: day 18 on 31 Oct. Both reasons hold; it is
    one item for Dana, counted once."""
    r = replay["morning_rows"].set_index("invoice_id").loc["INV-25787"]
    assert r.is_top50 and r.dana_from_day_one and r.past_clock and r.clock_day == 18
    m = replay["morning"]
    assert int(m["n_to_dana"]) == 10 and int(m["n_top50"]) == 3 and int(m["n_past_clock"]) == 10


# ================================================================ unchanged means unchanged
def test_a_fix_a_reissue_or_a_payment_takes_it_off():
    i = inv(("INV-10001", "C1", 1000, False), ("INV-10002", "C2", 1000, False), ("INV-10003", "C3", 1000, False),
            ("INV-10004", "C4", 1000, False), ("INV-10005", "C5", 1000, False, False))
    t = tix(*[(f"T{k}", f"C{k}", "2026-10-01 10:00", "2026-10-01 12:00", f"INV-1000{k} seats wrong") for k in range(1, 6)])
    al = log(("2026-10-20T10:00:00", "INV-10001", disputes.FIX_ACTION, "Priya Nair", "credit note issued: CN-1",
              "dispute:INV-10001"),
             ("2026-10-21T10:00:00", "INV-10002", "invoice_replaced", "Marcus Bell", "replaced by INV-19999",
              "replace:INV-10002:INV-19999"))
    pay = pd.DataFrame({"invoice_id": ["INV-10003"], "applied_date": [pd.Timestamp("2026-10-22")]})
    r = run(AS_OF, i, t, pay, al)
    assert r.loc["INV-10001", "state"] == "fixed" and "credit note" in r.loc["INV-10001", "changed_by"]
    assert r.loc["INV-10002", "state"] == "fixed" and "INV-19999" in r.loc["INV-10002", "changed_by"]
    assert r.loc["INV-10003", "state"] == "fixed" and "payment on 22 Oct" in r.loc["INV-10003", "changed_by"]
    assert r.loc["INV-10004", "state"] == "to fix"
    assert "INV-10005" not in r.index                                    # paid in the ledger: not a dispute any more
    # a fix logged after as_of is not seen yet
    assert run("2026-10-19", i, t, pay, al).loc["INV-10001", "state"] == "to fix"


# ================================================================ a ticket solved twice
def test_two_solved_tickets_on_one_invoice_are_one_item_on_the_first_clock():
    i = inv(("INV-10001", "C1", 1000, False))
    t = tix(("T1", "C1", "2026-10-01 10:00", "2026-10-01 12:00", SEATS),
            ("T2", "C1", "2026-10-15 10:00", "2026-10-16 12:00", "Still wrong: INV-10001 has 24 users."))
    r = run(AS_OF, i, t)
    assert len(r) == 1
    x = r.loc["INV-10001"]
    assert x.ticket_ids == "T1, T2" and x.solved_ticket == "T1" and x.n_tickets == 2
    assert pd.Timestamp(x.handoff_on).date() == dt.date(2026, 10, 2) and x.clock_day == 30   # not restarted by T2


def test_the_same_ticket_solved_twice_in_the_export_counts_once():
    i = inv(("INV-10001", "C1", 1000, False))
    t = tix(("T1", "C1", "2026-10-01 10:00", "2026-10-01 12:00", SEATS),
            ("T1", "C1", "2026-10-01 10:00", "2026-10-09 12:00", SEATS))           # reopened and solved again
    x = run(AS_OF, i, t).loc["INV-10001"]
    assert x.n_tickets == 1 and pd.Timestamp(x.solved_on).date() == dt.date(2026, 10, 1)


def test_a_second_ticket_still_open_sends_it_back_to_support():
    i = inv(("INV-10001", "C1", 1000, False))
    t = tix(("T1", "C1", "2026-10-01 10:00", "2026-10-01 12:00", SEATS),
            ("T2", "C1", "2026-10-20 10:00", None, "INV-10001 is still wrong"))
    x = run(AS_OF, i, t).loc["INV-10001"]
    assert x.state == "with Support" and pd.isna(x.clock_day) and not x.solved_unchanged


# ================================================================ the queue actions
def test_fix_dispute_logs_and_takes_it_off(scratch):
    dq = q.dispute_queue(AS_OF)
    assert int(q.dispute_summary(dq, AS_OF)["n_to_fix"]) == 10
    with pytest.raises(ValueError):
        q.fix_dispute(AS_OF, "INV-25712", "made it go away", "Priya Nair")
    with pytest.raises(ValueError):
        q.fix_dispute(AS_OF, "INV-25730", "reissued", "Priya Nair")          # still open with Support
    with pytest.raises(ValueError, match="can mark a dispute fixed"):
        q.fix_dispute(AS_OF, "INV-25712", "reissued", "Marcus Bell")         # REVIEW_K M2: Priya runs the desk until March
    q.fix_dispute(AS_OF, "INV-25712", "reissued", "Priya Nair", "INV-26999 for 17 seats")
    a = q.actions().iloc[-1]
    assert (a.action, a.user, a.item_key) == ("dispute_fixed", "Priya Nair", "dispute:INV-25712")
    dq = q.dispute_queue(AS_OF).set_index("invoice_id")
    assert dq.loc["INV-25712", "state"] == "fixed" and "17 seats" in dq.loc["INV-25712", "changed_by"]
    with pytest.raises(ValueError):
        q.fix_dispute(AS_OF, "INV-25712", "reissued", "Priya Nair")          # already off


def test_signer_and_desk_owner_read_the_same_schedule(cfg):
    for d in ("2026-12-07", "2027-02-28", "2027-03-01", "2027-09-01"):
        assert drafting.signer(d, cfg) == desk_calendar.owner_on(d, cfg) == q.desk_owner(d)
    assert desk_calendar.owner_on("2027-03-01", cfg) == "Marcus Bell"


# ================================================================ the screen
def _app(user, monkeypatch=None):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = user
    at.query_params["screen"] = "disputes"
    at.run()
    assert not at.exception
    return at, " ".join(m.value for m in at.markdown)


def test_disputes_tab_for_dana_shows_every_item(scratch):
    at, text = _app("Dana Ruiz")
    assert "10 disputes to fix" in text and "Riverside Partners" in text
    assert "off-list promise: Maya Lindqvist and Renata Kowalczyk" in text
    assert "top 50: with Dana from day one" in text and "(limit 14): with Dana too" in text
    assert "INV-25834" in text and "reaches the queue 03 Nov" in text
    assert len([b for b in at.button if b.key and b.key.startswith("dsp:")]) == 10


def test_disputes_tab_for_marcus_hides_top50(scratch):
    at, text = _app("Marcus Bell")
    assert "7 disputes to fix" in text and "Riverside Partners" not in text
    assert "3 top 50 items" in text and "Desk owner this morning: Priya Nair" in text
